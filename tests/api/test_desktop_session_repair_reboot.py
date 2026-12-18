"""本机诊断 API 不接受冲突操作或越权保留。"""

from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.api.desktop_session import Diagnostics, _inspect


@pytest.mark.parametrize(
    "payload",
    [
        {"allowPreservePendingReboot": True},
        {"repairs": ["rdp_local_disabled"], "allowPreservePendingReboot": "true"},
        {"repairs": ["rdp_local_disabled"], "undoRepair": uuid4().hex},
        {"repairs": ["rdp_local_disabled", "rdp_local_disabled"]},
        {"repairs": ["credssp_loopback"]},
        {"undoRepair": "../foreign"},
    ],
)
def test_diagnostics_rejects_unapproved_or_conflicting_repairs(payload):
    with pytest.raises(ValidationError):
        Diagnostics.model_validate(payload)


@pytest.mark.parametrize("operation", ["check", "repair", "undo"])
@pytest.mark.asyncio
async def test_diagnostics_routes_each_operation_and_preserves_pending_state(
    tmp_path, operation
):
    calls = []
    record_id = uuid4().hex
    record = {
        "status": "pending_reboot",
        "recordId": record_id,
        "reason": "lsm_access_denied",
        "changes": ["rdp_local_disabled"],
        "createdAt": "2026-12-09T12:00:00+00:00",
        "canUndo": True,
        "undoNeedsServiceStop": True,
    }
    checks = [{"code": "rdp_listener", "ok": False, "required": True}]

    class Inspector:
        async def _open(self):
            calls.append("open")

        async def _command(self, action, expected, **payload):
            calls.append((action, expected, payload))
            if action == "check":
                return {"checks": checks, "repairs": [], "pendingReboot": record}
            if action == "repair":
                return {"pendingReboot": record}
            return {"code": "environment_undo_failed"}

        async def _shutdown(self):
            calls.append("shutdown")

    request = {
        "check": {},
        "repair": {
            "repairs": ["rdp_local_disabled"],
            "allowPreservePendingReboot": True,
        },
        "undo": {"undoRepair": record_id},
    }[operation]
    result = await _inspect(Diagnostics.model_validate(request), Inspector(), tmp_path)
    expected_call = {
        "check": ("check", "diagnostics", {}),
        "repair": (
            "repair",
            "repair_finished",
            {
                "approvedRepairs": ["rdp_local_disabled"],
                "allowPreservePendingReboot": True,
            },
        ),
        "undo": ("undo_repair", "undo_repair_finished", {"recordId": record_id}),
    }[operation]
    assert calls == ["open", expected_call, "shutdown"]
    if operation == "check":
        assert (
            result["pendingReboot"] == record
            and result["repairPlan"] == []
            and result["checks"] == checks
        )
    elif operation == "repair":
        assert result == {"pendingReboot": record}
    else:
        assert result == {"code": "environment_undo_failed"}
