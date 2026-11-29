"""神秘入口在限时指纹到期时恢复设备与源码校验。"""

import json
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.mystery import router
from app.mystery import access, gate
from app.mystery.temporary_access import issue_temporary_access_code


def test_context_and_plugin_gate_use_the_same_policy_at_midnight(
    isolated_app_paths, monkeypatch
):
    class Clock(datetime):
        current = datetime(2026, 12, 9, 15, 59, 59, tzinfo=UTC)

        @classmethod
        def now(cls, tz=None):
            return cls.current.astimezone(tz)

    monkeypatch.setattr(access, "datetime", Clock)
    monkeypatch.setattr(gate, "datetime", Clock)
    monkeypatch.setattr(access, "_context", None)
    real_context = {"deviceHash": "a" * 64, "backendHash": "b" * 64}
    monkeypatch.setattr(access, "get_device_hash", lambda: real_context["deviceHash"])
    monkeypatch.setattr(
        access, "get_backend_hash", lambda _root: real_context["backendHash"]
    )

    config_path = isolated_app_paths.config_path / gate.CONFIG_FILE_NAME
    config_path.parent.mkdir(parents=True, exist_ok=True)
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        result = client.get("/api/mystery/context")
        assert result.status_code == 200
        shared_context = result.json()["data"]
        assert shared_context != real_context
        assert not config_path.exists()
        fingerprint = f"{shared_context['deviceHash']}:{shared_context['backendHash']}"
        record = {
            "mysteryUnlockedDate": "2026-12-09",
            "mysteryUnlockedFingerprint": fingerprint,
        }
        config_path.write_text(json.dumps(record), encoding="utf-8")
        assert gate.is_unlocked()

        Clock.current = datetime(2026, 12, 9, 16, 0, tzinfo=UTC)
        result = client.get("/api/mystery/context")
        assert result.status_code == 200
        assert result.json()["data"] == real_context
        assert json.loads(config_path.read_bytes()) == record
        record["mysteryUnlockedDate"] = "2026-12-10"
        config_path.write_text(json.dumps(record), encoding="utf-8")
        assert not gate.is_unlocked()


@pytest.mark.parametrize(
    ("current", "expected_expiry"),
    [
        ("2026-12-09T23:00:00+08:00", "2026-12-09T23:30:00+08:00"),
        ("2026-12-09T23:59:59+08:00", "2026-12-10T00:00:00+08:00"),
        ("2026-12-10T00:00:00+08:00", None),
    ],
)
def test_tool_does_not_issue_a_code_valid_after_cutoff(current, expected_expiry):
    result = issue_temporary_access_code(datetime.fromisoformat(current))
    if expected_expiry is None:
        assert result is None
    else:
        assert result is not None
        code, expiry = result
        assert len(code) == 8
        assert expiry.isoformat() == expected_expiry
