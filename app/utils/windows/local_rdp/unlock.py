"""使用随包 RDP Wrapper 直接解锁本机远程桌面。"""

from __future__ import annotations

import json
import time
import winreg
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import psutil
import pywintypes
import win32file
import win32security
import win32service as scm
import win32ts
from win32com.shell import shell

from app.execution_session.child_session import pending_reboot
from app.utils.common.io import atomic_write

from . import bundled, system
from . import snapshot as inventory
from .recovery import DIRECTORY_PREFIX, StepBlocked, pending_recovery


def _protected_directory(path: Path) -> None:
    security = pywintypes.SECURITY_ATTRIBUTES()
    security.SECURITY_DESCRIPTOR = (
        win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
            "O:BAG:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FR;;;AU)", 1
        )
    )
    win32file.CreateDirectory(str(path), security)


def _save(work: Path, data: dict) -> None:
    atomic_write(
        work / "transaction.json",
        json.dumps(data, ensure_ascii=False).encode("utf-8"),
    )


def _policy_restricts_rdp() -> bool:
    policy = system._registry(inventory.POLICY, "fDenyTSConnections")
    return policy is not None and (
        policy[1] != winreg.REG_DWORD
        or not isinstance(policy[0], int)
        or policy[0] != 0
    )


def _prepare() -> tuple[UUID, dict, Path, bundled.WrapperPackage]:
    if not shell.IsUserAnAdmin():
        raise StepBlocked("rdp_unlock_admin_required")
    root = system.transaction_root()
    with bundled.transaction_lock():
        if pending_recovery(root):
            raise StepBlocked("rdp_recovery_pending")
        bundled._assert_idle()
        package = bundled.read_effective_package()
        native = system._system_dll()
        current = system._dll_path()
        if current != native or not native.is_file():
            raise StepBlocked("service_dll_not_native")
        versions = system._versions()
        if not system._ini_covers(package.ini_bytes, versions):
            raise StepBlocked("rdp_wrapper_version_unsupported")
        if _policy_restricts_rdp():
            raise StepBlocked("rdp_policy_restricted")
        transaction = uuid4()
        with system._service(
            scm.SERVICE_QUERY_CONFIG
            | scm.SERVICE_QUERY_STATUS
            | scm.SERVICE_ENUMERATE_DEPENDENTS
        ) as service:
            original = inventory.read_service(service)
            dependents = bundled._running_dependents(service)
        registry = [
            [key, name, system._registry(key, name)]
            for key, name in sorted(inventory.BASE_REGISTRY)
        ]
        raw = {
            "schemaVersion": 4,
            "kind": "bundled",
            "transactionId": str(transaction),
            "state": "prepared",
            "registry": registry,
            "version": versions,
            "service_start_type": original.start,
            "service_state": original.state,
            "service_dependents": dependents,
            "policySingleSessionPresent": (
                system._registry(inventory.POLICY, "fSingleSessionPerUser") is not None
            ),
            "packageDllSha256": package.dll_sha256,
            "packageIniSha256": package.ini_sha256,
            "recovery": {},
        }
        stage = root / ("AUTO-MAS-Snapshot-" + str(transaction))
        _protected_directory(stage)
        _save(stage, raw)
        work = root / (DIRECTORY_PREFIX + str(transaction))
        stage.rename(work)
        return transaction, raw, work, package


def _verify_running(transaction: UUID, *, attempts: int = 1) -> None:
    deployed = bundled.deployed_dll(transaction)
    if system._dll_path() != deployed:
        raise StepBlocked("service_dll_readback_mismatch")
    with system._service(scm.SERVICE_QUERY_STATUS) as service:
        status = scm.QueryServiceStatusEx(service)
        if status["CurrentState"] != scm.SERVICE_RUNNING:
            raise StepBlocked("term_service_not_running")
        pid = status["ProcessId"]
    bundled.verify_loaded(pid, deployed)
    # 服务已运行时监听器仍可能正在初始化，先短暂复查，避免误报重启或回退。
    for attempt in range(attempts):
        if attempt:
            time.sleep(0.5)
        if any(
            entry["WinStationName"].casefold() == "rdp-tcp"
            and entry["State"] == win32ts.WTSListen
            for entry in system._sessions()
        ):
            return
    raise StepBlocked("rdp_listener_missing")


def _listener_reboot_reason(
    raw: dict, baseline: int | None, started: datetime
) -> str | None:
    # 仅在服务和随包 DLL 已验证、仅监听未就绪时，沿用桌面分身的证据。
    if _policy_restricts_rdp():
        return None
    expected = dict(inventory.SETTINGS)
    if raw["policySingleSessionPresent"]:
        expected[inventory.POLICY, "fSingleSessionPerUser"] = 1
    for (key, name), value in expected.items():
        if system._registry(key, name) != (value, winreg.REG_DWORD):
            return None
    enabled_here = any(
        key == system.TERM_SERVER
        and name == "fDenyTSConnections"
        and original
        and tuple(original) == (1, winreg.REG_DWORD)
        for key, name, original in raw["registry"]
    )
    if (
        enabled_here
        and pending_reboot.recent_lsm_access_denied(baseline, started) is not None
    ):
        return "lsm_access_denied"
    if pending_reboot.windows_update_pending():
        return "windows_pending_reboot"
    return None


def unlock() -> dict:
    transaction, raw, work, package = _prepare()
    try:
        raw["state"] = "applying"
        _save(work, raw)
        bundled.stage(transaction, package)
        baseline = pending_reboot.lsm_baseline()
        started = datetime.now(UTC)
        bundled.restart_service(
            lambda: bundled.apply_registry(transaction, raw), start_after=True
        )
        try:
            _verify_running(transaction, attempts=5)
        except StepBlocked as blocked:
            if str(blocked) != "rdp_listener_missing":
                raise
            reason = _listener_reboot_reason(raw, baseline, started)
            if not reason:
                raise
            # 部署完成仍允许卸载。等待重启不当作连接就绪，也不占用分身的修复记录。
            raw["rebootReason"] = reason
            raw["rebootBootTime"] = psutil.boot_time()
        raw["state"] = "completed"
        _save(work, raw)
        return {
            "state": "pending_reboot" if "rebootReason" in raw else "completed",
            "transactionId": str(transaction),
        }
    except Exception as error:
        from app.utils import get_logger

        from .restore import recover

        get_logger("本地多用户").warning(
            "RDP 解锁失败，事务={}：{}: {}",
            transaction,
            type(error).__name__,
            error,
        )
        try:
            recovered = recover(transaction)
        except Exception as recovery_error:
            raw["state"] = "recovery_required"
            raw["recoveryError"] = type(recovery_error).__name__
            try:
                _save(work, raw)
            except Exception:
                pass
            recovered = {
                "state": "recovery_required",
                "transactionId": str(transaction),
            }
        return {
            "state": recovered.get("state", "recovery_required"),
            "transactionId": str(transaction),
            "error": str(error)
            if isinstance(error, StepBlocked)
            else "rdp_unlock_failed",
        }
