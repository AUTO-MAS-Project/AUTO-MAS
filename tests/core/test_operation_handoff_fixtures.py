"""校验 T01 跨仓共享操作交接样例（docs/fixtures/operation-handoff/）的公共契约不变量。"""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from datetime import datetime
from pathlib import Path
from typing import Any

_FIXTURES_DIR = (
    Path(__file__).resolve().parents[2] / "docs" / "fixtures" / "operation-handoff"
)
_ULID_RE = re.compile(r"^[0-7][0-9A-HJKMNP-TV-Z]{25}$")
_COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")

_VALID_KINDS = {
    "first_run",
    "existing_install_repair",
    "full_upgrade",
    "same_sdk_hot_update",
    "online_plugin_batch",
}
_VALID_STAGES = {
    "preparing",
    "draining_and_preparing",
    "backing_up",
    "handoff_pending",
    "swapping",
    "verifying_boot",
    "rolling_back",
    "completed",
}
_VALID_STATUSES = {
    "in_progress",
    "waiting_handoff",
    "ready",
    "needs_repair",
    "rolled_back",
    "cancelled",
}
_VALID_EXIT_REASONS = {"normal", "restart", "update_restart"}
_VALID_BACKUP_EXECUTORS = {"python_online", "runtime_startup", "none"}
_VALID_VERIFIED_AT_STOP = {
    "pending",
    "reused",
    "rebacked_up",
    "created_quiescent",
    "not_needed",
}
_VALID_OUTCOMES = {
    "none",
    "unsolvable",
    "query_incomplete",
    "prepare_failed",
    "swap_failed",
    "startup_failed",
    "cancelled",
}
_VALID_RECOVERY_RESULTS = {
    "not_needed",
    "restored_previous",
    "retained_new_sdk_restored_data",
    "retained_current",
    "repair_required",
}


def _load_json(name: str) -> dict[str, Any]:
    return json.loads((_FIXTURES_DIR / name).read_text(encoding="utf-8"))


def _parse_utc(raw: str) -> datetime:
    assert raw.endswith("Z"), f"时间戳必须为 UTC RFC 3339: {raw}"
    return datetime.fromisoformat(raw.replace("Z", "+00:00"))


def _iter_records() -> list[tuple[str, dict[str, Any]]]:
    records: list[tuple[str, dict[str, Any]]] = [
        (name, _load_json(name))
        for name in (
            "online-batch-success.json",
            "startup-handoff-success.json",
            "unsolvable.json",
            "query-incomplete.json",
        )
    ]
    suite = _load_json("interrupted-handoff.json")
    for case_name, case_body in suite["cases"].items():
        records.append((f"interrupted-handoff.json#{case_name}", case_body["record"]))
    return records


def test_manifest_and_native_uv_lock_integrity() -> None:
    """manifest.json 逐字节锁定 6 份样例，native.uv.lock 为真实 uv 0.12.3 精简锁且与全部引用一致。"""
    manifest = _load_json("manifest.json")
    assert manifest["schemaVersion"] == 1
    assert manifest["handoffProtocol"] == 1
    assert manifest["fixtureCount"] == 6
    assert len(manifest["files"]) == 6

    for entry in manifest["files"]:
        raw = (_FIXTURES_DIR / entry["file"]).read_bytes()
        assert len(raw) == entry["sizeBytes"], entry["file"]
        assert hashlib.sha256(raw).hexdigest() == entry["sha256"], entry["file"]

    lock_bytes = (_FIXTURES_DIR / "native.uv.lock").read_bytes()
    lock_sha = hashlib.sha256(lock_bytes).hexdigest()
    parsed = tomllib.loads(lock_bytes.decode("utf-8"))
    pkgs = {pkg["name"]: pkg for pkg in parsed["package"]}
    assert {"auto-mas", "auto-mas-core", "auto-mas-maa-adapter"} <= set(pkgs)
    wheel = pkgs["auto-mas-maa-adapter"]["wheels"][0]
    assert wheel["size"] == 348043
    assert wheel["hash"].startswith("sha256:d11bb61c")

    lock_refs = 0
    for label, record in _iter_records():
        lock = record.get("lock")
        if lock is None:
            continue
        lock_refs += 1
        assert lock["preservedVerbatim"] is True, label
        assert lock["uvVersion"] == "0.12.3", label
        assert lock["sizeBytes"] == len(lock_bytes), label
        assert lock["sha256"] == lock_sha, label
    assert lock_refs >= 5


def test_records_adhere_to_ulid_enums_and_exit_code_invariants() -> None:
    """全部记录满足全局唯一 ULID、冻结枚举、40 位提交哈希与 T02/uv 退出码分离契约。"""
    records = _iter_records()
    assert len(records) == 12

    seen_ids: set[str] = set()
    for label, record in records:
        op_id = record["operationId"]
        assert _ULID_RE.fullmatch(op_id), f"{label}: invalid ULID {op_id}"
        assert op_id not in seen_ids, f"duplicate operationId {op_id}"
        seen_ids.add(op_id)

        assert record["kind"] in _VALID_KINDS, label
        assert record["stage"] in _VALID_STAGES, label
        assert record["status"] in _VALID_STATUSES, label

        if isinstance(record.get("target"), dict):
            assert _COMMIT_SHA_RE.fullmatch(record["target"]["targetSourceCommit"]), (
                label
            )
        if isinstance(record.get("baseline"), dict):
            assert _COMMIT_SHA_RE.fullmatch(record["baseline"]["sourceCommit"]), label
        if isinstance(record.get("backup"), dict):
            assert record["backup"]["executor"] in _VALID_BACKUP_EXECUTORS, label
            assert record["backup"]["verifiedAtStop"] in _VALID_VERIFIED_AT_STOP, label
        handoff = record.get("processHandoff")
        if isinstance(handoff, dict) and isinstance(handoff.get("oldBackend"), dict):
            assert handoff["oldBackend"]["exitReason"] in _VALID_EXIT_REASONS, label

        ev = record.get("failureEvidence")
        if isinstance(ev, dict):
            assert ev["outcome"] in _VALID_OUTCOMES, label
            assert ev["recoveryResult"] in _VALID_RECOVERY_RESULTS, label
            for attempt in ev.get("sourceAttempts", []):
                assert attempt["tool"] in {"t02_cli", "uv"}, label
                if attempt["tool"] == "t02_cli":
                    want_code = 0 if attempt["t02JsonStatus"] == "ok" else 1
                    assert attempt["exitCode"] == want_code, label
                elif attempt["status"] == "unsolvable":
                    assert (
                        attempt["exitCode"] == 1 and attempt["queryIncomplete"] is False
                    )


def test_walkthrough_timelines_and_failure_recovery_boundaries() -> None:
    """校验双路径备份执行者与双时点顺序、失败边界及 8 个中断辨认核心不变量。"""
    online = _load_json("online-batch-success.json")
    assert online["backup"]["executor"] == "python_online"
    assert online["backup"]["verifiedAtStop"] == "reused"
    assert _parse_utc(online["backup"]["completedAt"]) < _parse_utc(
        online["processHandoff"]["oldBackend"]["exitedAt"]
    )
    assert online["preservedPrevious"]["venvDir"]
    assert online["restoreReadOrder"] and online["walkthroughSteps"]

    startup = _load_json("startup-handoff-success.json")
    assert startup["backup"]["executor"] == "runtime_startup"
    assert startup["backup"]["verifiedAtStop"] == "created_quiescent"
    assert (
        _parse_utc(startup["processHandoff"]["oldBackend"]["exitedAt"])
        < _parse_utc(startup["processHandoff"]["owner"]["startedAt"])
        < _parse_utc(startup["backup"]["completedAt"])
    )
    assert startup["preservedPrevious"]["venvDir"]
    assert startup["preservedPrevious"]["sourceDir"]
    assert startup["restoreReadOrder"] and startup["walkthroughSteps"]

    unsolvable = _load_json("unsolvable.json")
    assert unsolvable["userDecisions"]["confirmedUninstalls"] == []
    assert unsolvable["failureEvidence"]["outcome"] == "unsolvable"
    assert unsolvable["failureEvidence"]["t02YanksStatus"] == "yanked"
    assert unsolvable["failureEvidence"]["retryable"] is False
    assert unsolvable["failureEvidence"]["persistAsActiveNeedsRepair"] is False

    qi = _load_json("query-incomplete.json")
    assert qi["failureEvidence"]["outcome"] == "query_incomplete"
    assert qi["failureEvidence"]["evidencePath"] is None
    assert qi["failureEvidence"]["persistAsActiveNeedsRepair"] is True
    revoked = qi["failureEvidence"]["revokedPackages"]
    assert any(p["retainedFromPriorSnapshot"] for p in revoked)
    assert any(not p["retainedFromPriorSnapshot"] for p in revoked)
    expected_excluded: dict[str, set[str]] = {}
    for pkg in revoked:
        expected_excluded.setdefault(pkg["packageName"], set()).add(pkg["version"])
    assert {
        k: set(v) for k, v in qi["failureEvidence"]["excludedVersions"].items()
    } == expected_excluded

    cases = _load_json("interrupted-handoff.json")["cases"]
    assert set(cases) == {
        "downgradeBlocked",
        "unknownProtocol",
        "baselineDrifted",
        "interruptedHandoffResume",
        "fullUpgradeInstalledTakeover",
        "installerIncompleteBlocksTakeover",
        "failedSwapRollback",
        "uvExitOneArtifactReadFailed",
    }
    assert (
        cases["downgradeBlocked"]["expectedDecision"][
            "checkedBeforeActiveProtocolGuard"
        ]
        is True
    )
    assert cases["unknownProtocol"]["expectedDecision"]["mutateOrDeleteRecord"] is False
    assert cases["baselineDrifted"]["expectedDecision"]["retryStage"] == "preparing"
    resume_case = cases["interruptedHandoffResume"]
    assert resume_case["record"]["backup"]["executor"] == "python_online"
    assert _parse_utc(resume_case["record"]["backup"]["completedAt"]) < _parse_utc(
        resume_case["record"]["processHandoff"]["oldBackend"]["exitedAt"]
    )
    assert resume_case["expectedDecision"]["retryStage"] == "swapping"
    assert (
        cases["fullUpgradeInstalledTakeover"]["observedAtRestart"]["installerActive"]
        is False
    )
    assert (
        cases["fullUpgradeInstalledTakeover"]["observedAtRestart"][
            "targetInstallComplete"
        ]
        is True
    )
    takeover = cases["fullUpgradeInstalledTakeover"]["expectedDecision"]
    assert takeover["retryStage"] == "preparing"
    assert takeover["action"] == "resolve_and_verify_confirmation"
    inc = cases["installerIncompleteBlocksTakeover"]
    assert inc["observedAtRestart"]["installerActive"] is True
    assert inc["observedAtRestart"]["targetInstallComplete"] is False
    assert inc["expectedDecision"]["allowBackupOrSwap"] is False
    assert inc["expectedDecision"]["allowStartBackend"] is False
    assert inc["expectedDecision"]["retryStage"] is None
    rollback_case = cases["failedSwapRollback"]
    assert rollback_case["record"]["status"] != "rolled_back"
    assert (
        rollback_case["record"]["failureEvidence"]["recoveryResult"]
        != "restored_previous"
    )
    assert rollback_case["record"]["backup"]["executor"] == "runtime_startup"
    assert rollback_case["record"]["backup"]["verifiedAtStop"] == "created_quiescent"
    assert rollback_case["expectedDecision"]["retryStage"] == "rolling_back"
    assert (
        rollback_case["expectedDecision"]["expectedPostRecoveryStatus"] == "rolled_back"
    )
    assert (
        rollback_case["expectedDecision"]["expectedPostRecoveryResult"]
        == "restored_previous"
    )
    assert rollback_case["expectedDecision"]["recordSkippedCommit"]
    assert (
        rollback_case["expectedDecision"]["action"]
        == "restore_at_stop_then_recheck_yanks"
    )
    assert (
        cases["uvExitOneArtifactReadFailed"]["record"]["failureEvidence"]["outcome"]
        == "query_incomplete"
    )
    assert (
        cases["uvExitOneArtifactReadFailed"]["expectedDecision"][
            "forbidUnsolvableClassification"
        ]
        is True
    )
