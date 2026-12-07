"""T01 跨进程操作记录、原生锁与交接共享样例契约校验。

``docs/fixtures/operation-handoff/`` 与 ``AUTO-MAS-Runtime/testdata/handoff/`` 保持字节级同源，
是 Electron、Runtime、Python 后端与安装程序四方联调的共同基线；任意样例的清单摘要、ULID、
冻结枚举、真实 ``uv 0.12.3`` 联合锁结构、版本映射、连续写冻结水印证明、安装器与备份因果链、
或重启前置归并路由发生漂移都会直接破坏跨仓契约。
"""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from datetime import datetime
from pathlib import Path
from typing import Any

from packaging.version import Version

_REPO_ROOT = Path(__file__).resolve().parents[2]
_FIXTURES_DIR = _REPO_ROOT / "docs" / "fixtures" / "operation-handoff"

_CROCKFORD_BASE32 = frozenset("0123456789ABCDEFGHJKMNPQRSTVWXYZ")
_COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_APP_VERSION_RE = re.compile(r"^v(\d+\.\d+\.\d+)(?:-beta\.(\d+))?$")

_EXPECTED_LOCK_SIZE = 161900
_EXPECTED_LOCK_SHA256 = (
    "1159e07a4b766779f9a9e12f857428aea72497216e7387e1e227af547e72e2a6"
)
_EXPECTED_MAA_WHEEL_SHA256 = (
    "sha256:d11bb61c50b9a120bcc67b90f6873a38125f37a18d7c19d7e4b93b3fc85e3500"
)
_EXPECTED_MAA_WHEEL_SIZE = 348043

_EXPECTED_FIXTURE_FILES = (
    "interrupted-handoff.json",
    "native.uv.lock",
    "online-batch-success.json",
    "query-incomplete.json",
    "startup-handoff-success.json",
    "unsolvable.json",
)
_JSON_FIXTURE_FILES = (
    "online-batch-success.json",
    "startup-handoff-success.json",
    "unsolvable.json",
    "query-incomplete.json",
    "interrupted-handoff.json",
)

VALID_KINDS = frozenset(
    {
        "first_run",
        "existing_install_repair",
        "full_upgrade",
        "same_sdk_hot_update",
        "online_plugin_batch",
    }
)
VALID_STAGES = frozenset(
    {
        "initialized",
        "metadata_checking",
        "solving",
        "preview_ready",
        "awaiting_confirmation",
        "draining_and_preparing",
        "backing_up",
        "stopping_backend",
        "installer_handoff",
        "waiting_restart_handoff",
        "verifying_handoff",
        "swapping",
        "starting_backend",
        "migrating_and_loading",
        "settling",
        "rolling_back",
        "completed",
    }
)
VALID_STATUSES = frozenset(
    {
        "in_progress",
        "waiting_confirmation",
        "waiting_handoff",
        "waiting_restart",
        "ready",
        "rolled_back",
        "needs_repair",
        "cancelled",
        "aborted",
    }
)
VALID_BACKUP_EXECUTORS = frozenset({"none", "python_online", "runtime_startup"})
VALID_VERIFIED_AT_STOP = frozenset(
    {"pending", "reused", "rebacked_up", "created_quiescent", "invalid"}
)
VALID_EXIT_REASONS = frozenset({"normal", "restart", "update_restart"})
VALID_FAILURE_OUTCOMES = frozenset(
    {
        "none",
        "unsolvable",
        "query_incomplete",
        "verification_failed",
        "swap_failed",
        "startup_failed",
        "restore_failed",
    }
)
VALID_RECOVERY_RESULTS = frozenset(
    {
        "not_needed",
        "restored_previous",
        "kept_new_sdk_restored_data",
        "needs_manual_repair",
    }
)
VALID_PYTHON_FAILURE_STAGES = frozenset(
    {
        "pre_config_restore",
        "plugin_load",
        "config_migration",
        "business_start",
    }
)
VALID_FAILED_STAGES = VALID_STAGES | VALID_PYTHON_FAILURE_STAGES

_BASELINE_FINGERPRINT_FIELDS = (
    "appVersion",
    "sdkVersion",
    "sourceCommit",
    "environmentDigest",
    "installedPluginsDigest",
    "revocationSnapshotDigest",
)
_PRE_SWAP_ENV_FIELDS = (
    "sdkVersion",
    "sourceCommit",
    "environmentDigest",
    "installedPluginsDigest",
    "revocationSnapshotDigest",
)

_PATH_A_WALKTHROUGH_STAGES = [
    "solving",
    "draining_and_preparing",
    "backing_up",
    "stopping_backend",
    "verifying_handoff",
    "swapping",
    "migrating_and_loading",
    "completed",
]
_PATH_B_WALKTHROUGH_STAGES = [
    "stopping_backend",
    "installer_handoff",
    "verifying_handoff",
    "backing_up",
    "swapping",
    "migrating_and_loading",
    "completed",
]

_PRE_CONFIG_RESTORE_READ_ORDER = [
    "stop_failed_backend_and_confirm_job_empty",
    "swap_previous_runtime_environment_back",
    "verify_backup_archive_and_sqlite_snapshot_self_contained",
    "restore_same_batch_config_data_history_before_config_import_or_db_open",
    "remove_stale_sqlite_wal_shm_journal_sidecars_after_verified_restore",
    "start_restored_backend_and_verify_business_ready",
]
_FULL_UPGRADE_REPAIR_READ_ORDER = [
    "stop_failed_backend_and_confirm_job_empty",
    "keep_new_app_and_new_sdk_without_downgrade",
    "verify_backup_archive_and_sqlite_snapshot_self_contained",
    "runtime_quiescent_restore_same_batch_config_data_history_if_migration_wrote",
    "remove_stale_sqlite_wal_shm_journal_sidecars_after_verified_restore",
    "open_backend_free_repair_page_for_new_sdk_resolve",
]


def _load_json(filename: str) -> dict[str, Any]:
    path = _FIXTURES_DIR / filename
    assert path.is_file(), f"缺少共享契约样例: {path}"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _parse_utc(value: str) -> datetime:
    assert value.endswith("Z"), f"时间戳必须为 UTC Z 格式: {value!r}"
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _assert_valid_ulid(operation_id: Any) -> None:
    assert isinstance(operation_id, str)
    assert len(operation_id) == 26, f"ULID 长度必须为 26: {operation_id!r}"
    assert "0" <= operation_id[0] <= "7", f"ULID 首字符必须 <= '7': {operation_id!r}"
    invalid_chars = set(operation_id) - _CROCKFORD_BASE32
    assert not invalid_chars, f"ULID 含非法字符 {invalid_chars}: {operation_id!r}"


def _app_version_to_expected_sdk(app_version: str) -> str:
    match = _APP_VERSION_RE.fullmatch(app_version)
    assert match is not None, f"非法 appVersion 格式: {app_version!r}"
    base, beta = match.groups()
    return f"{base}b{beta}" if beta is not None else base


def _assert_app_and_sdk_version_pair(
    app_version: str, sdk_version: str, label: str
) -> None:
    expected_sdk = _app_version_to_expected_sdk(app_version)
    parsed_sdk = Version(sdk_version)
    assert str(parsed_sdk) == sdk_version, f"{label}: 非规范 PEP 440: {sdk_version!r}"
    assert sdk_version == expected_sdk, (
        f"{label}: appVersion={app_version!r} 应映射 sdkVersion={expected_sdk!r}，"
        f"实际 {sdk_version!r}"
    )


def _assert_pre_config_restore_order(order: list[str]) -> None:
    assert order == _PRE_CONFIG_RESTORE_READ_ORDER
    stop_idx = order.index("stop_failed_backend_and_confirm_job_empty")
    swap_idx = order.index("swap_previous_runtime_environment_back")
    verify_idx = order.index("verify_backup_archive_and_sqlite_snapshot_self_contained")
    restore_idx = order.index(
        "restore_same_batch_config_data_history_before_config_import_or_db_open"
    )
    sidecar_idx = order.index(
        "remove_stale_sqlite_wal_shm_journal_sidecars_after_verified_restore"
    )
    restart_idx = order.index("start_restored_backend_and_verify_business_ready")
    assert stop_idx < swap_idx < verify_idx < restore_idx < sidecar_idx < restart_idx


def _assert_non_dummy_sha256_prefixed(digest: str, label: str) -> None:
    assert digest.startswith("sha256:"), f"{label}: 缺少 sha256: 前缀: {digest!r}"
    raw_hex = digest.removeprefix("sha256:")
    assert _SHA256_HEX_RE.fullmatch(raw_hex), f"{label}: 非法 SHA-256: {digest!r}"
    assert len(set(raw_hex)) > 4, f"{label}: 疑似占位哈希: {digest!r}"


def _assert_valid_backup_watermark_interval(backup: dict[str, Any], label: str) -> None:
    assert backup["sqliteSnapshotSelfContained"] is True, label
    assert backup["watermarkIntervalProven"] is True, label
    assert (
        backup["preBackupWatermark"]
        == backup["postBackupWatermark"]
        == backup["writeWatermark"]
    ), label
    _assert_non_dummy_sha256_prefixed(backup["writeWatermark"], f"{label}:watermark")


def _iter_operation_records() -> list[tuple[str, dict[str, Any]]]:
    """收集全部单场景记录与 interrupted-handoff 套件内的 15 条子用例记录。"""
    records: list[tuple[str, dict[str, Any]]] = []
    for filename in _JSON_FIXTURE_FILES:
        payload = _load_json(filename)
        if filename == "interrupted-handoff.json":
            for case_name, case in payload["cases"].items():
                records.append((f"{filename}#{case_name}", case["record"]))
        else:
            records.append((filename, payload))
    return records


def test_manifest_matches_all_six_fixture_files_byte_for_byte() -> None:
    """manifest.json 锁定 6 份共享样例的精确文件名、字节长度与 SHA-256。"""
    manifest = _load_json("manifest.json")
    assert manifest["schemaVersion"] == 1
    assert manifest["handoffProtocol"] == 1
    assert manifest["fixtureCount"] == 6

    entries = manifest["files"]
    assert len(entries) == 6
    assert tuple(entry["file"] for entry in entries) == _EXPECTED_FIXTURE_FILES

    for entry in entries:
        path = _FIXTURES_DIR / entry["file"]
        assert path.is_file(), f"manifest 引用文件缺失: {entry['file']}"
        raw = path.read_bytes()
        assert len(raw) == entry["sizeBytes"], entry["file"]
        assert hashlib.sha256(raw).hexdigest() == entry["sha256"], entry["file"]

    for filename in _JSON_FIXTURE_FILES:
        payload = _load_json(filename)
        assert payload["schemaVersion"] == 1
        assert payload["handoffProtocol"] == 1


def test_native_uv_lock_is_real_uv_0123_joint_solve_with_published_plugin() -> None:
    """native.uv.lock 为 uv 0.12.3 真实联合求解产出：109 包、42 根依赖与全量真实 wheel 哈希。"""
    lock_path = _FIXTURES_DIR / "native.uv.lock"
    raw = lock_path.read_bytes()
    assert len(raw) == _EXPECTED_LOCK_SIZE
    assert hashlib.sha256(raw).hexdigest() == _EXPECTED_LOCK_SHA256

    parsed = tomllib.loads(raw.decode("utf-8"))
    assert parsed["version"] == 1
    assert parsed["requires-python"] == "==3.12.*"

    package_list = parsed["package"]
    assert len(package_list) == 109

    packages = {pkg["name"]: pkg for pkg in package_list}
    root = packages["auto-mas"]
    assert root["version"] == "5.10.0b1"
    assert root["source"] == {"virtual": "."}
    root_dep_names = {dep["name"] for dep in root["dependencies"]}
    assert len(root["dependencies"]) == 42
    assert "auto-mas-core" in root_dep_names
    assert "auto-mas-maa-adapter" in root_dep_names

    core = packages["auto-mas-core"]
    assert core["version"] == "5.10.0b1"

    maa = packages["auto-mas-maa-adapter"]
    assert maa["version"] == "0.1.4"
    assert any(
        wheel["hash"] == _EXPECTED_MAA_WHEEL_SHA256
        and wheel["size"] == _EXPECTED_MAA_WHEEL_SIZE
        for wheel in maa["wheels"]
    )

    registry_pkg_count = 0
    for pkg in package_list:
        source = pkg.get("source", {})
        if not isinstance(source, dict) or "registry" not in source:
            continue
        registry_pkg_count += 1
        wheels = pkg.get("wheels", [])
        sdist = pkg.get("sdist")
        assert wheels or sdist, f"{pkg['name']} 缺少制品哈希"
        for wheel in wheels:
            _assert_non_dummy_sha256_prefixed(wheel["hash"], f"{pkg['name']}:wheel")
        if isinstance(sdist, dict) and "hash" in sdist:
            _assert_non_dummy_sha256_prefixed(sdist["hash"], f"{pkg['name']}:sdist")

    assert registry_pkg_count >= 100


def test_every_record_adheres_to_frozen_enums_and_version_commit_formats() -> None:
    """所有记录严格遵守冻结枚举、40 位提交哈希与 appVersion/sdkVersion 一一映射。"""
    for label, record in _iter_operation_records():
        if label == "interrupted-handoff.json#malformedKnownVersionRecord":
            assert "kind" not in record
            assert "stage" not in record
            assert record["status"] in VALID_STATUSES
            continue

        assert record["kind"] in VALID_KINDS, f"{label}: invalid kind"
        assert record["stage"] in VALID_STAGES, f"{label}: invalid stage"
        assert record["status"] in VALID_STATUSES, f"{label}: invalid status"

        pending_intent = record.get("pendingIntent")
        if isinstance(pending_intent, dict):
            assert pending_intent["step"] in VALID_STAGES, (
                f"{label}: invalid pendingIntent.step"
            )
            assert pending_intent["targetStage"] in VALID_STAGES, (
                f"{label}: invalid pendingIntent.targetStage"
            )

        target = record.get("target")
        if isinstance(target, dict):
            assert _COMMIT_SHA_RE.fullmatch(target["targetSourceCommit"]), label
            _assert_app_and_sdk_version_pair(
                target["appVersion"], target["sdkVersion"], f"{label}:target"
            )
            _app_version_to_expected_sdk(target["originAppVersion"])
            _app_version_to_expected_sdk(target["lastSuccessfulAppVersion"])

        baseline = record.get("baseline")
        if isinstance(baseline, dict):
            assert _COMMIT_SHA_RE.fullmatch(baseline["sourceCommit"]), label
            _assert_app_and_sdk_version_pair(
                baseline["appVersion"], baseline["sdkVersion"], f"{label}:baseline"
            )

        backup = record.get("backup")
        if isinstance(backup, dict):
            assert backup["executor"] in VALID_BACKUP_EXECUTORS, label
            assert backup["verifiedAtStop"] in VALID_VERIFIED_AT_STOP, label

        handoff = record.get("processHandoff")
        if isinstance(handoff, dict) and isinstance(handoff.get("oldBackend"), dict):
            assert handoff["oldBackend"]["exitReason"] in VALID_EXIT_REASONS, label

        evidence = record.get("failureEvidence")
        if isinstance(evidence, dict):
            assert evidence["outcome"] in VALID_FAILURE_OUTCOMES, label
            if evidence.get("failedStage") is not None:
                assert evidence["failedStage"] in VALID_FAILED_STAGES, label
            assert evidence["recoveryResult"] in VALID_RECOVERY_RESULTS, label
            for attempt in evidence.get("sourceAttempts", []):
                assert attempt["tool"] in {"t02_cli", "uv"}, (
                    f"{label}: invalid sourceAttempts.tool {attempt.get('tool')}"
                )
                if attempt["tool"] == "t02_cli":
                    t02_status = attempt["t02JsonStatus"]
                    assert t02_status in {"ok", "yanked", "missing", "incomplete"}, (
                        f"{label}: invalid t02JsonStatus {t02_status}"
                    )
                    # 对齐 app/plugin/release_query.py:55：仅 status == "ok" 退 0，其余退 1
                    expected_code = 0 if t02_status == "ok" else 1
                    assert attempt["exitCode"] == expected_code, (
                        f"{label}: t02_cli status={t02_status} exitCode={attempt['exitCode']} != {expected_code}"
                    )
                elif attempt["status"] == "unsolvable":
                    # uv 0.12.3 依赖无解返回 ExitStatus::Failure = 1（2 为工具错误）
                    assert attempt["exitCode"] == 1, label
                    assert attempt["queryIncomplete"] is False, label


def test_every_operation_id_is_unique_valid_ulid_and_isolated_candidate_paths() -> None:
    """全部 23 条记录的 operationId 满足严格 ULID 且唯一，候选路径收归独立隔离命名空间。"""
    records = dict(_iter_operation_records())
    assert len(records) == 23

    seen: dict[str, str] = {}
    for label, record in records.items():
        op_id = record["operationId"]
        _assert_valid_ulid(op_id)
        assert op_id not in seen, (
            f"重复的 operationId {op_id}: {seen[op_id]} 与 {label}"
        )
        seen[op_id] = label

        backup = record.get("backup")
        if isinstance(backup, dict) and backup.get("backupId") is not None:
            assert backup["backupId"] == op_id

        candidate = record.get("candidate")
        if isinstance(candidate, dict):
            prefix = f"runtime/candidates/{op_id}/"
            assert candidate["venvDir"] == f"{prefix}venv", label
            if candidate.get("stagedSourceDir") is not None:
                assert candidate["stagedSourceDir"] == f"{prefix}repo", label
            if candidate.get("installerPath") is not None:
                assert candidate["installerPath"].startswith(f"{prefix}installer/"), (
                    label
                )

    for label in (
        "unsolvable.json",
        "query-incomplete.json",
        "interrupted-handoff.json#downgradeBlockedRecord",
    ):
        assert records[label]["candidate"] is None, label


def test_native_uv_lock_digest_and_size_match_every_lock_reference() -> None:
    """真实计算 native.uv.lock 的 SHA-256 与字节长度，并核对全部 13 处 lock 引用原样保留。"""
    lock_bytes = (_FIXTURES_DIR / "native.uv.lock").read_bytes()
    actual_size = len(lock_bytes)
    actual_sha256 = hashlib.sha256(lock_bytes).hexdigest()
    assert actual_size == _EXPECTED_LOCK_SIZE
    assert actual_sha256 == _EXPECTED_LOCK_SHA256

    matched_records = 0
    for label, record in _iter_operation_records():
        lock = record.get("lock")
        if lock is None:
            continue
        matched_records += 1
        op_id = record["operationId"]
        assert lock["fixtureFile"] == "native.uv.lock", label
        assert lock["path"] == f"runtime-state/operations/{op_id}/native.uv.lock", label
        assert lock["sha256"] == actual_sha256, label
        assert lock["sizeBytes"] == actual_size, label
        assert lock["preservedVerbatim"] is True, label
        assert lock["uvVersion"] == "0.12.3", label

    assert matched_records == 13


def test_online_batch_success_backup_walkthrough_and_restore_order() -> None:
    """路径 A 在线插件批次：连续写冻结水印区间证明、备份早于旧后端退出、演练与 6 步回退序。"""
    record = _load_json("online-batch-success.json")

    assert record["kind"] == "online_plugin_batch"
    assert record["stage"] == "completed"
    assert record["status"] == "ready"
    assert record["writer"] == "electron"
    assert record["attemptSeq"] >= 1
    assert record["pendingIntent"] is None

    provenance = record["fixtureProvenance"]
    assert provenance["hostDependencyCount"] == 40
    assert provenance["resolvedPackageCount"] == 109
    assert provenance["pluginSpecs"] == ["auto-mas-maa-adapter==0.1.4"]

    backup = record["backup"]
    handoff = record["processHandoff"]
    old_backend = handoff["oldBackend"]
    assert handoff["changeGateOwnerId"] == f"operation:{record['operationId']}"
    assert backup["executor"] == "python_online"
    assert backup["directories"] == ["config", "data", "history"]
    assert backup["sqliteSnapshotMethod"] == "sqlite_online_backup"
    _assert_valid_backup_watermark_interval(backup, "online-batch-success")
    assert backup["verifiedAtStop"] == "reused"
    assert backup["restoreRequiredBeforeConfigLoad"] is False
    assert _parse_utc(backup["completedAt"]) < _parse_utc(old_backend["exitedAt"])
    assert old_backend["exitReason"] == "update_restart"
    assert old_backend["timedResumeFrom"]
    _assert_pre_config_restore_order(record["restoreReadOrder"])

    steps = record["walkthroughSteps"]
    assert steps, "walkthroughSteps 不可为空"
    assert [step["stage"] for step in steps] == _PATH_A_WALKTHROUGH_STAGES


def test_startup_handoff_success_follows_real_windows_installer_and_quiescent_chain() -> (
    None
):
    """路径 B 整包升级：满足真实 Windows nowait 安装器与停稳备份双因果链及隔离候选路径。"""
    record = _load_json("startup-handoff-success.json")

    assert record["kind"] == "full_upgrade"
    assert record["stage"] == "completed"
    assert record["status"] == "ready"
    assert record["writer"] == "electron"
    assert record["attemptSeq"] >= 1
    assert record["pendingIntent"] is None

    target = record["target"]
    assert target["originAppVersion"] != target["appVersion"]
    assert target["lastSuccessfulAppVersion"] == target["appVersion"]

    op_id = record["operationId"]
    candidate = record["candidate"]
    assert candidate["venvDir"] == f"runtime/candidates/{op_id}/venv"
    assert candidate["stagedSourceDir"] == f"runtime/candidates/{op_id}/repo"
    assert (
        candidate["installerPath"]
        == f"runtime/candidates/{op_id}/installer/AUTO-MAS-Setup.exe"
    )

    backup = record["backup"]
    handoff = record["processHandoff"]
    old_backend = handoff["oldBackend"]
    installer = handoff["installer"]
    owner = handoff["owner"]
    assert installer is not None
    assert handoff["previousOwner"] is not None
    assert (
        installer["handoffPath"]
        == f"runtime-state/operations/{op_id}/installer-handoff.json"
    )
    assert installer["lockPath"] == "runtime-state/operations/installer.lock"
    assert installer["graceWindowSeconds"] == 30
    assert (
        installer["receiptPath"]
        == f"runtime-state/operations/{op_id}/installer-receipt.json"
    )
    assert backup["executor"] == "runtime_startup"
    assert backup["directories"] == ["config", "data", "history"]
    assert backup["sqliteSnapshotMethod"] == "quiescent_wal_checkpoint_truncate"
    _assert_valid_backup_watermark_interval(backup, "startup-handoff-success")
    assert backup["verifiedAtStop"] == "created_quiescent"

    assert (
        _parse_utc(old_backend["exitedAt"])
        < _parse_utc(installer["launchedAt"])
        < _parse_utc(installer["completedAt"])
        < _parse_utc(owner["startedAt"])
        <= _parse_utc(installer["exitedAt"])
    )
    assert (
        _parse_utc(owner["startedAt"])
        < _parse_utc(old_backend["quiescentVerifiedAt"])
        < _parse_utc(backup["completedAt"])
    )
    assert record["restoreReadOrder"] == _FULL_UPGRADE_REPAIR_READ_ORDER

    steps = record["walkthroughSteps"]
    assert steps, "walkthroughSteps 不可为空"
    assert [step["stage"] for step in steps] == _PATH_B_WALKTHROUGH_STAGES


def test_unsolvable_distinguishes_complete_t02_and_forbids_silent_uninstall() -> None:
    """确定无解场景：T02 catalog/yanks 均 ok、全部源完整返回、确认卸载为空，给出缺包与冲突。"""
    record = _load_json("unsolvable.json")

    assert record["lock"] is None
    assert record["candidate"] is None
    assert record["stage"] == "solving"
    assert record["status"] == "needs_repair"
    assert record["userDecisions"]["confirmedUninstalls"] == []

    evidence = record["failureEvidence"]
    assert evidence["outcome"] == "unsolvable"
    assert evidence["t02CatalogStatus"] == "ok"
    assert evidence["t02YanksStatus"] == "ok"
    assert evidence["retryable"] is False
    assert evidence["sourceAttempts"]
    assert all(
        attempt["queryIncomplete"] is False for attempt in evidence["sourceAttempts"]
    )
    # uv 0.12.3 对依赖求解无解返回 ExitStatus::Failure = 1（2 为工具/CLI 错误，不可混作确定无解）
    assert all(
        attempt["exitCode"] == 1 and attempt["status"] == "unsolvable"
        for attempt in evidence["sourceAttempts"]
    )
    assert evidence["missingPackages"]
    assert evidence["conflicts"]


def test_query_incomplete_unions_prior_and_newly_confirmed_revocations() -> None:
    """T02 yanks 查询不完整场景：同时保留既往与本轮新确认撤包，excludedVersions 等于精确并集。"""
    record = _load_json("query-incomplete.json")

    assert record["lock"] is None
    assert record["candidate"] is None
    assert record["stage"] == "metadata_checking"
    assert record["status"] == "needs_repair"

    evidence = record["failureEvidence"]
    assert evidence["outcome"] == "query_incomplete"
    assert evidence["t02QueryCommand"] == "yanks"
    assert evidence["t02QueryStatus"] == "incomplete"
    assert evidence["retryable"] is True
    assert any(
        attempt["queryIncomplete"] is True for attempt in evidence["sourceAttempts"]
    )

    revoked = evidence["revokedPackages"]
    assert any(pkg["retainedFromPriorSnapshot"] is True for pkg in revoked)
    assert any(pkg["retainedFromPriorSnapshot"] is False for pkg in revoked)

    expected_union: dict[str, set[str]] = {}
    for pkg in revoked:
        expected_union.setdefault(pkg["packageName"], set()).add(pkg["version"])

    actual_excluded = {
        pkg_name: set(versions)
        for pkg_name, versions in evidence["excludedVersions"].items()
    }
    assert actual_excluded == expected_union


def test_interrupted_handoff_suite_covers_all_nineteen_recovery_cases() -> None:
    """中断与边界套件：完整覆盖全部 19 个恢复、安装两次落盘空窗、单文件回执、写脏中断、水印破坏、清单缺失、撤包后真无解与 uv 退 1 读制品失败反例。"""
    suite = _load_json("interrupted-handoff.json")
    cases = suite["cases"]
    assert set(cases) == {
        "interruptedAtVerifyingHandoff",
        "unknownSchemaVersionOnly",
        "unknownHandoffProtocolOnly",
        "malformedKnownVersionRecord",
        "downgradeBlockedRecord",
        "baselineDriftedRecord",
        "fullUpgradeInstalledBeforeSwap",
        "installerOverwrittenWithoutReceipt",
        "crashAfterInstallerSpawnBeforeIdentityWrite",
        "fullUpgradeSwappedBeforeSettle",
        "crashAfterSwapBeforeReceipt",
        "staleRuntimeReceiptRejected",
        "matchingRuntimeReceiptAdvancesActive",
        "crashWhileStartingBackendAfterMigrationWrite",
        "onlineBackupMutatedBeforeWatermark",
        "failedSwapRollbackReadOrder",
        "catalogReleaseManifestMissing",
        "yankedCompleteUnsolvable",
        "uvExitOneArtifactReadFailed",
    }

    # 1. 锁优先获取后识别 PID 复用，阶段族 A 六项基线一致 -> verifying_handoff
    pid_case = cases["interruptedAtVerifyingHandoff"]
    owner_started = _parse_utc(
        pid_case["record"]["processHandoff"]["owner"]["startedAt"]
    )
    actual_started = _parse_utc(
        pid_case["observedAtRestart"]["ownerPidActualStartedAt"]
    )
    assert pid_case["observedAtRestart"]["operationLockAcquired"] is True
    assert pid_case["observedAtRestart"]["ownerPidAlive"] is True
    assert actual_started > owner_started
    _assert_valid_backup_watermark_interval(
        pid_case["record"]["backup"], "interruptedAtVerifyingHandoff"
    )
    for field in _BASELINE_FINGERPRINT_FIELDS:
        assert (
            pid_case["observedAtRestart"]["currentBaseline"][field]
            == pid_case["record"]["baseline"][field]
        ), f"基线字段不匹配: {field}"
    assert (
        pid_case["expectedDecision"]["classification"] == "stale_interrupted_operation"
    )
    assert pid_case["expectedDecision"]["ownerIdentityStatus"] == "pid_reused"
    assert pid_case["expectedDecision"]["stageFamily"] == "pre_swap_same_app"
    assert pid_case["expectedDecision"]["retryStage"] == "verifying_handoff"

    # 2 & 3. 仅 schemaVersion 或仅 handoffProtocol 不在 {1} 内 -> 失败关闭且零删改
    for case_name, bad_field in (
        ("unknownSchemaVersionOnly", "schemaVersion"),
        ("unknownHandoffProtocolOnly", "handoffProtocol"),
    ):
        proto_case = cases[case_name]
        assert proto_case["record"][bad_field] != 1
        assert (
            proto_case["expectedDecision"]["classification"]
            == "unknown_handoff_protocol"
        )
        assert proto_case["expectedDecision"]["action"] == "fail_closed_preserve_all"
        assert proto_case["expectedDecision"]["retryStage"] is None
        assert proto_case["expectedDecision"]["mutateOrDeleteRecord"] is False
        assert proto_case["expectedDecision"]["mutateOrDeleteCandidate"] is False

    # 4. 版本均在 {1} 内但缺少必填字段 -> malformed_operation_record 失败关闭且零删改
    malformed_case = cases["malformedKnownVersionRecord"]
    assert malformed_case["record"]["schemaVersion"] == 1
    assert malformed_case["record"]["handoffProtocol"] == 1
    assert "kind" not in malformed_case["record"]
    assert "stage" not in malformed_case["record"]
    assert (
        malformed_case["expectedDecision"]["classification"]
        == "malformed_operation_record"
    )
    assert malformed_case["expectedDecision"]["action"] == "fail_closed_preserve_all"
    assert malformed_case["expectedDecision"]["retryStage"] is None
    assert malformed_case["expectedDecision"]["mutateOrDeleteRecord"] is False
    assert malformed_case["expectedDecision"]["mutateOrDeleteCandidate"] is False

    # 5. 权威 Electron initializedVersion 降级阻断
    downgrade_case = cases["downgradeBlockedRecord"]
    assert downgrade_case["record"]["stage"] == "initialized"
    assert downgrade_case["record"]["status"] == "needs_repair"
    assert downgrade_case["record"]["lock"] is None
    assert downgrade_case["record"]["candidate"] is None
    assert Version(
        _app_version_to_expected_sdk(
            downgrade_case["observedAtRestart"]["currentAppVersion"]
        )
    ) < Version(
        _app_version_to_expected_sdk(
            downgrade_case["observedAtRestart"][
                "authoritativeElectronInitializedVersion"
            ]
        )
    )
    assert downgrade_case["expectedDecision"]["classification"] == "downgrade_blocked"
    assert downgrade_case["expectedDecision"]["action"] == "block_startup_show_repair"
    assert downgrade_case["expectedDecision"]["retryStage"] is None
    assert downgrade_case["expectedDecision"]["preserveExistingEnvironment"] is True

    # 6. 阶段族 A 基线漂移 -> 退回 solving 并重新确认
    drift_case = cases["baselineDriftedRecord"]
    actual_drifted = {
        field
        for field in _BASELINE_FINGERPRINT_FIELDS
        if drift_case["record"]["baseline"][field]
        != drift_case["observedAtRestart"]["currentBaseline"][field]
    }
    assert actual_drifted == set(drift_case["expectedDecision"]["driftedFields"])
    assert drift_case["expectedDecision"]["classification"] == "baseline_drifted"
    assert drift_case["expectedDecision"]["stageFamily"] == "pre_swap_same_app"
    assert (
        drift_case["expectedDecision"]["action"] == "invalidate_candidate_and_resolve"
    )
    assert drift_case["expectedDecision"]["retryStage"] == "solving"
    assert drift_case["expectedDecision"]["requiresFreshUserConfirmation"] is True

    # 7. 阶段族 B（整包已安装、有 installer-receipt.json、环境未换入）-> verifying_handoff
    installed_case = cases["fullUpgradeInstalledBeforeSwap"]
    assert (
        installed_case["observedAtRestart"]["currentAppVersion"]
        == installed_case["record"]["target"]["appVersion"]
    )
    assert installed_case["observedAtRestart"]["installerLockHeld"] is False
    assert installed_case["observedAtRestart"]["installerReceiptStatus"] == "succeeded"
    for field in _PRE_SWAP_ENV_FIELDS:
        assert (
            installed_case["observedAtRestart"]["currentPreSwapEnvironment"][field]
            == installed_case["record"]["baseline"][field]
        ), f"阶段族 B 旧环境基线不匹配: {field}"
    assert (
        installed_case["expectedDecision"]["stageFamily"]
        == "full_upgrade_installed_pre_swap"
    )
    assert installed_case["expectedDecision"]["retryStage"] == "verifying_handoff"

    # 8. 安装器已覆盖至 target.appVersion 但未写出 installer-receipt.json -> 核验完整性补记回执并进 verifying_handoff
    no_receipt_case = cases["installerOverwrittenWithoutReceipt"]
    assert no_receipt_case["observedAtRestart"]["installerLockHeld"] is False
    assert no_receipt_case["observedAtRestart"]["installerProcessAlive"] is False
    assert no_receipt_case["observedAtRestart"]["installerReceiptPresent"] is False
    assert (
        no_receipt_case["observedAtRestart"]["installedFilesIntegrityVerified"] is True
    )
    assert (
        no_receipt_case["observedAtRestart"]["currentAppVersion"]
        == no_receipt_case["record"]["target"]["appVersion"]
    )
    for field in _PRE_SWAP_ENV_FIELDS:
        assert (
            no_receipt_case["observedAtRestart"]["currentPreSwapEnvironment"][field]
            == no_receipt_case["record"]["baseline"][field]
        ), f"无回执覆盖接管旧环境基线不匹配: {field}"
    assert no_receipt_case["expectedDecision"]["installerTakeoverSynthesized"] is True
    assert (
        no_receipt_case["expectedDecision"]["takeoverRecordTarget"]
        == "active.json#processHandoff.installer"
    )
    assert (
        no_receipt_case["expectedDecision"]["forbidElectronWritingInstallerReceipt"]
        is True
    )
    assert (
        no_receipt_case["expectedDecision"]["action"]
        == "record_takeover_in_active_and_resume"
    )
    assert no_receipt_case["expectedDecision"]["retryStage"] == "verifying_handoff"

    # 8b. 安装器两次落盘空窗：已写 spawning 意图并 spawn 安装器，但在补记 PID 前崩溃 -> 阻断并发重试/取消与启动后端
    spawn_crash_case = cases["crashAfterInstallerSpawnBeforeIdentityWrite"]
    sc_obs = spawn_crash_case["observedAtRestart"]
    assert sc_obs["operationLockAcquired"] is True
    assert sc_obs["installerHandoffState"] == "spawning"
    assert sc_obs["installerIdentityRecorded"] is False
    assert sc_obs["withinGraceWindow"] is True
    assert sc_obs["installerLockHeld"] is True
    assert sc_obs["installerReceiptPresent"] is False
    sc_dec = spawn_crash_case["expectedDecision"]
    assert sc_dec["classification"] == "installer_spawn_in_progress_preemption_blocked"
    assert sc_dec["allowConcurrentRetryOrCancel"] is False
    assert sc_dec["allowStartBackend"] is False
    assert sc_dec["action"] == "bounded_wait_or_exit_until_installer_finishes"
    assert sc_dec["retryStage"] is None

    # 9. 阶段族 C（已换入、结算前中断）-> 核对换入后身份，续跑 settling
    swapped_case = cases["fullUpgradeSwappedBeforeSettle"]
    post_identity = swapped_case["observedAtRestart"]["currentPostSwapIdentity"]
    assert post_identity["appVersion"] == swapped_case["record"]["target"]["appVersion"]
    assert post_identity["sdkVersion"] == swapped_case["record"]["target"]["sdkVersion"]
    assert (
        post_identity["sourceCommit"]
        == swapped_case["record"]["target"]["targetSourceCommit"]
    )
    assert (
        post_identity["candidateDigest"]
        == swapped_case["record"]["candidate"]["candidateDigest"]
    )
    assert swapped_case["expectedDecision"]["stageFamily"] == "post_swap"
    assert swapped_case["expectedDecision"]["retryStage"] == "settling"

    # 10. 崩溃窗口 1：副作用已换入、单文件回执未落盘 -> 磁盘真实事实推进至 starting_backend
    win1_case = cases["crashAfterSwapBeforeReceipt"]
    assert win1_case["record"]["stage"] == "verifying_handoff"
    assert win1_case["record"]["pendingIntent"]["step"] == "swapping"
    assert win1_case["observedAtRestart"]["runtimeReceiptOnDisk"] is None
    assert (
        win1_case["observedAtRestart"]["activeCandidateDigest"]
        == win1_case["record"]["pendingIntent"]["expectedArtifactDigest"]
    )
    assert (
        win1_case["expectedDecision"]["classification"] == "reconciled_from_disk_facts"
    )
    assert win1_case["expectedDecision"]["reconciledStage"] == "starting_backend"
    assert win1_case["expectedDecision"]["retryStage"] == "starting_backend"
    assert win1_case["expectedDecision"]["reexecuteSwap"] is False

    # 11. 崩溃窗口 2A：单文件覆盖模型下仅存陈旧 attemptSeq=1 回执 -> 拒收并回 verifying_handoff
    stale_case = cases["staleRuntimeReceiptRejected"]
    stale_receipt = stale_case["observedAtRestart"]["runtimeReceiptOnDisk"]
    assert stale_case["record"]["attemptSeq"] == 2
    assert stale_receipt["attemptSeq"] == 1
    assert stale_receipt["status"] == "failed"
    assert stale_receipt["outcome"] == "swap_failed"
    assert stale_case["observedAtRestart"]["diskSwapState"] == "old_environment_intact"
    assert stale_case["expectedDecision"]["classification"] == "stale_receipt_rejected"
    assert stale_case["expectedDecision"]["rejectedStaleAttemptSeq"] == 1
    assert stale_case["expectedDecision"]["retryStage"] == "verifying_handoff"

    # 12. 崩溃窗口 2B：单文件已覆写匹配 attemptSeq=2 成功回执 -> 消费并推进至 starting_backend
    match_case = cases["matchingRuntimeReceiptAdvancesActive"]
    match_receipt = match_case["observedAtRestart"]["runtimeReceiptOnDisk"]
    assert match_case["record"]["attemptSeq"] == 2
    assert match_receipt["operationId"] == match_case["record"]["operationId"]
    assert match_receipt["attemptSeq"] == 2
    assert match_receipt["step"] == match_case["record"]["pendingIntent"]["step"]
    assert match_receipt["status"] == "succeeded"
    assert match_receipt["outcome"] == "none"
    assert (
        match_receipt["artifactDigest"]
        == match_case["record"]["pendingIntent"]["expectedArtifactDigest"]
    )
    assert (
        match_case["expectedDecision"]["classification"]
        == "reconciled_from_matching_receipt"
    )
    assert match_case["expectedDecision"]["consumedAttemptSeq"] == 2
    assert match_case["expectedDecision"]["retryStage"] == "starting_backend"
    assert match_case["expectedDecision"]["reexecuteSwap"] is False

    # 13. 崩溃窗口 3：stage=starting_backend 但停稳水印漂移、无未写入证明 -> 禁直接重启，先还原三目录
    dirty_start_case = cases["crashWhileStartingBackendAfterMigrationWrite"]
    assert dirty_start_case["record"]["stage"] == "starting_backend"
    _assert_valid_backup_watermark_interval(
        dirty_start_case["record"]["backup"],
        "crashWhileStartingBackendAfterMigrationWrite",
    )
    assert (
        dirty_start_case["observedAtRestart"]["currentQuiescentWatermark"]
        != dirty_start_case["record"]["backup"]["writeWatermark"]
    )
    assert dirty_start_case["observedAtRestart"]["nonWriteProven"] is False
    assert dirty_start_case["expectedDecision"]["allowDirectRestart"] is False
    assert (
        dirty_start_case["expectedDecision"]["action"]
        == "restore_before_retry_or_rollback"
    )
    assert dirty_start_case["expectedDecision"]["retryStage"] == "rolling_back"
    _assert_pre_config_restore_order(
        dirty_start_case["expectedDecision"]["restoreReadOrder"]
    )

    # 14. 在线备份区间被破坏（pre != post 且 watermarkIntervalProven=false）-> 禁复用，强制停稳重备
    broken_wm_case = cases["onlineBackupMutatedBeforeWatermark"]
    broken_backup = broken_wm_case["record"]["backup"]
    assert broken_backup["preBackupWatermark"] != broken_backup["postBackupWatermark"]
    assert broken_backup["watermarkIntervalProven"] is False
    assert (
        broken_wm_case["observedAtRestart"]["quiescentDiskWatermark"]
        == broken_backup["postBackupWatermark"]
    )
    assert broken_wm_case["expectedDecision"]["allowReuseOnlineBackup"] is False
    assert broken_wm_case["expectedDecision"]["requiredVerifiedAtStop"] == "rebacked_up"
    assert broken_wm_case["expectedDecision"]["action"] == "force_quiescent_rebackup"
    assert broken_wm_case["expectedDecision"]["retryStage"] == "backing_up"

    # 15. 换入启动/迁移失败且无重入证明 -> 先验自包含快照、配置导入前还原三目录、验证后清旁车
    rollback_case = cases["failedSwapRollbackReadOrder"]
    assert rollback_case["record"]["status"] == "rolled_back"
    _assert_valid_backup_watermark_interval(
        rollback_case["record"]["backup"], "failedSwapRollbackReadOrder"
    )
    assert rollback_case["record"]["backup"]["restoreRequiredBeforeConfigLoad"] is True
    assert rollback_case["record"]["failureEvidence"]["outcome"] == "startup_failed"
    assert rollback_case["expectedDecision"]["migrationReentrancyProven"] is False
    assert rollback_case["expectedDecision"]["retryStage"] == "rolling_back"
    assert (
        rollback_case["expectedDecision"]["action"]
        == "rollback_and_restore_before_config_read"
    )
    _assert_pre_config_restore_order(
        rollback_case["expectedDecision"]["restoreReadOrder"]
    )

    # 16. T02 catalog 返回 missing -> query_incomplete + RELEASE_MANIFEST_MISSING，严禁归类为 unsolvable
    manifest_missing_case = cases["catalogReleaseManifestMissing"]
    mm_record = manifest_missing_case["record"]
    assert mm_record["stage"] == "metadata_checking"
    assert mm_record["status"] == "needs_repair"
    assert mm_record["lock"] is None
    assert mm_record["candidate"] is None
    mm_ev = mm_record["failureEvidence"]
    assert mm_ev["t02QueryCommand"] == "catalog"
    assert mm_ev["t02QueryStatus"] == "missing"
    assert mm_ev["outcome"] == "query_incomplete"
    assert mm_ev["outcome"] != "unsolvable"
    assert mm_ev["code"] == "RELEASE_MANIFEST_MISSING"
    assert mm_ev["retryable"] is True
    assert (
        manifest_missing_case["expectedDecision"]["mappedOutcome"] == "query_incomplete"
    )
    assert (
        manifest_missing_case["expectedDecision"]["forbidUnsolvableClassification"]
        is True
    )
    assert (
        manifest_missing_case["expectedDecision"]["retryStage"] == "metadata_checking"
    )

    # 17. T02 catalog=ok 且 yanks=yanked（查询完整）-> 带入排除项求解无解必须归为确定 unsolvable，严禁装入 query_incomplete
    yanked_unsolvable_case = cases["yankedCompleteUnsolvable"]
    yu_record = yanked_unsolvable_case["record"]
    assert yu_record["stage"] == "solving"
    assert yu_record["status"] == "needs_repair"
    assert yu_record["lock"] is None
    assert yu_record["candidate"] is None
    assert yu_record["userDecisions"]["confirmedUninstalls"] == []
    yu_ev = yu_record["failureEvidence"]
    assert yu_ev["t02CatalogStatus"] == "ok"
    assert yu_ev["t02YanksStatus"] == "yanked"
    assert yu_ev["sourceAttempts"]
    assert all(
        attempt["queryIncomplete"] is False for attempt in yu_ev["sourceAttempts"]
    )
    # uv 0.12.3 依赖无解退出码必须为 1（Failure），严禁误写为工具错误退出码 2（Error）
    solve_attempts = [
        attempt for attempt in yu_ev["sourceAttempts"] if attempt["source"] == "pypi"
    ]
    assert len(solve_attempts) == 1
    assert solve_attempts[0]["exitCode"] == 1
    assert solve_attempts[0]["exitCode"] != 2
    assert solve_attempts[0]["status"] == "unsolvable"
    assert yu_ev["revokedPackages"]
    assert yu_ev["excludedVersions"] == {
        "auto-mas-plugin-mumu": ["0.1.3"],
    }
    assert yu_ev["conflicts"]
    assert yu_ev["outcome"] == "unsolvable"
    assert yu_ev["outcome"] != "query_incomplete"
    assert yu_ev["retryable"] is False
    yu_dec = yanked_unsolvable_case["expectedDecision"]
    assert yu_dec["mappedOutcome"] == "unsolvable"
    assert yu_dec["forbidQueryIncompleteClassification"] is True
    assert yu_dec["retryStage"] is None
    assert yu_dec["preserveExistingEnvironment"] is True
    assert yu_dec["requiresFreshUserConfirmation"] is True

    # 19. 反例：T02 两项均 ok，uv 退出码为 1 但诊断为读取发行物/元数据失败（queryIncomplete=true）-> 严禁判 unsolvable
    uv_read_fail_case = cases["uvExitOneArtifactReadFailed"]
    urf_record = uv_read_fail_case["record"]
    assert urf_record["stage"] == "solving"
    assert urf_record["status"] == "needs_repair"
    assert urf_record["lock"] is None
    assert urf_record["candidate"] is None
    urf_ev = urf_record["failureEvidence"]
    assert urf_ev["t02CatalogStatus"] == "ok"
    assert urf_ev["t02YanksStatus"] == "ok"
    uv_attempts = [
        attempt for attempt in urf_ev["sourceAttempts"] if attempt["tool"] == "uv"
    ]
    assert len(uv_attempts) == 1
    assert uv_attempts[0]["exitCode"] == 1
    assert uv_attempts[0]["queryIncomplete"] is True
    assert uv_attempts[0]["status"] == "artifact_read_failed"
    assert urf_ev["outcome"] == "query_incomplete"
    assert urf_ev["outcome"] != "unsolvable"
    assert urf_ev["retryable"] is True
    urf_dec = uv_read_fail_case["expectedDecision"]
    assert urf_dec["classification"] == "uv_exit_one_not_unsolvable_proof"
    assert urf_dec["mappedOutcome"] == "query_incomplete"
    assert urf_dec["forbidUnsolvableClassification"] is True
    assert urf_dec["retryStage"] == "solving"
    assert urf_dec["preserveExistingEnvironment"] is True
