"""本机 RDP 只读检测。"""

import re
import winreg
from contextlib import contextmanager
from pathlib import Path

import psutil
import pywintypes
import win32api
import win32service
import win32ts
from win32com.shell import shell, shellcon

from .recovery import DIRECTORY_PREFIX, load_record, pending_recovery

TERM_SERVER = r"SYSTEM\CurrentControlSet\Control\Terminal Server"
SERVICE_PARAMETERS = r"SYSTEM\CurrentControlSet\Services\TermService\Parameters"
RDP_TCP = TERM_SERVER + r"\WinStations\RDP-Tcp"
SERVICE = "TermService"


def _system_dll() -> Path:
    return Path(win32api.GetSystemDirectory()) / "termsrv.dll"


def _install_directory() -> Path:
    from .bundled import root_directory

    return root_directory()


def transaction_root() -> Path:
    return Path(shell.SHGetFolderPath(0, shellcon.CSIDL_COMMON_APPDATA, None, 0))


def _registry(key: str, name: str) -> tuple[str | int, int] | None:
    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, key, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY
        ) as handle:
            value, kind = winreg.QueryValueEx(handle, name)
    except FileNotFoundError:
        return None
    if not isinstance(value, (str, int)):
        raise RuntimeError(f"不支持的注册表值类型：{name}")
    return value, kind


def _dll_path() -> Path | None:
    dll = _registry(SERVICE_PARAMETERS, "ServiceDll")
    if not dll or not isinstance(dll[0], str):
        return None
    return Path(win32api.ExpandEnvironmentStrings(dll[0].strip('"')))


@contextmanager
def _service(access: int, name: str = SERVICE):
    manager = win32service.OpenSCManager(None, None, win32service.SC_MANAGER_CONNECT)
    try:
        service = win32service.OpenService(manager, name, access)
        try:
            yield service
        finally:
            win32service.CloseServiceHandle(service)
    finally:
        win32service.CloseServiceHandle(manager)


def _versions() -> list[str]:
    path = str(_system_dll())
    fixed = win32api.GetFileVersionInfo(path, "\\")
    ms, ls = fixed["FileVersionMS"], fixed["FileVersionLS"]
    versions = [f"{ms >> 16}.{ms & 65535}.{ls >> 16}.{ls & 65535}"]
    try:
        translations = win32api.GetFileVersionInfo(path, r"\VarFileInfo\Translation")
        for language, codepage in translations:
            key = rf"\StringFileInfo\{language:04x}{codepage:04x}\FileVersion"
            text = win32api.GetFileVersionInfo(path, key)
            result = re.search(r"\d+\.\d+\.\d+\.\d+", text)
            if result and result[0] not in versions:
                versions.append(result[0])
    except pywintypes.error:
        pass
    return versions


def _ini_covers(data: bytes, versions: list[str]) -> bool:
    section = ""
    for raw in data.decode("utf-8-sig", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith((";", "#")):
            continue
        if line.startswith("["):
            section = line[1:].partition("]")[0].strip()
            continue
        key, delimiter, _ = line.partition("=")
        if (
            section in versions
            and delimiter
            and key.rstrip().casefold().endswith(".x64")
        ):
            return True
    return False


def _sessions():
    return win32ts.WTSEnumerateSessions(win32ts.WTS_CURRENT_SERVER_HANDLE, 1, 0)


def connection_port() -> int:
    value = _registry(RDP_TCP, "PortNumber")
    if value is None:
        return 3389
    port, kind = value
    if kind != winreg.REG_DWORD or not isinstance(port, int) or not 1 <= port <= 65535:
        raise RuntimeError("RDP 监听端口配置无效")
    return port


def _reboot_status(transaction: str, checks: list[dict[str, str]]) -> str | None:
    # 只读复查，不能因打开设置页而修改系统或重复执行启用。
    try:
        _, raw, record = load_record(
            transaction_root() / (DIRECTORY_PREFIX + transaction)
        )
    except (OSError, ValueError, pywintypes.error):
        # 缺失的部署记录不能作为需要重启的证据，损坏记录由 pending_recovery 处理。
        return None
    if record.state != "completed" or not raw.get("rebootReason"):
        return None
    try:
        if abs(psutil.boot_time() - raw["rebootBootTime"]) < 2 and any(
            row["key"] == "listener" and row["status"] != "ok" for row in checks
        ):
            return "pending_reboot"
        if any(row["status"] != "ok" for row in checks):
            return "reboot_recheck_failed"
        from uuid import UUID

        from .unlock import _verify_running

        _verify_running(UUID(transaction))
    except (OSError, ValueError, TypeError, RuntimeError, KeyError, pywintypes.error):
        return "reboot_recheck_failed"
    return None


def detect() -> dict:
    from uuid import UUID

    checks: list[dict[str, str]] = []

    def add(key: str, ok: bool, detail: str) -> None:
        checks.append(
            {"key": key, "status": "ok" if ok else "warning", "detail": detail}
        )

    dll = None
    recovery_ownership = "unknown"
    deployed_transaction = None
    try:
        dll = _dll_path()
        if dll and dll.name.casefold() == "rdpwrap.dll":
            if dll.parent.parent != _install_directory():
                # 此项仅确认 Windows 登记的管理归属，不代表监听或版本兼容。
                # 外部程序可能不允许当前账户读取其组件目录。
                recovery_ownership = "external"
                add("wrapper", True, "Windows 登记为由其他程序管理的 RDP Wrapper")
            elif dll.is_file():
                recovery_ownership = "auto-mas"
                try:
                    deployed_transaction = str(UUID(dll.parent.name))
                except ValueError:
                    deployed_transaction = None
                add("wrapper", True, "随包 RDP Wrapper 已部署")
            else:
                add("wrapper", False, "已登记随包 RDP Wrapper，但未找到组件文件")
        else:
            if dll is not None and dll == _system_dll() and dll.is_file():
                recovery_ownership = "windows"
            add("wrapper", False, "未检测到已登记的 RDP Wrapper")
    except PermissionError:
        add("wrapper", False, "无法确认 RDP Wrapper 状态：缺少读取权限")
    except (OSError, pywintypes.error):
        add("wrapper", False, "无法读取 RDP Wrapper 状态")
    service_state = None
    try:
        with _service(win32service.SERVICE_QUERY_STATUS) as service:
            service_state = win32service.QueryServiceStatus(service)[1]
            running = service_state == win32service.SERVICE_RUNNING
        add(
            "term_service",
            running,
            "TermService 正在运行" if running else "TermService 未运行",
        )
    except pywintypes.error:
        add("term_service", False, "无法读取 TermService 状态")
    try:
        listening = any(
            entry["WinStationName"].casefold() == "rdp-tcp"
            and entry["State"] == win32ts.WTSListen
            for entry in _sessions()
        )
        add(
            "listener",
            listening,
            "RDP-Tcp 正在监听" if listening else "未检测到 RDP-Tcp 监听",
        )
    except pywintypes.error:
        add("listener", False, "无法读取 RDP 监听状态")
    version_uncovered = False
    if recovery_ownership == "external":
        checks.append(
            {
                "key": "version",
                "status": "delegated",
                "detail": "版本兼容性由原应用负责，AUTO-MAS 未检测。",
            }
        )
    else:
        try:
            versions = _versions()
            if dll and dll.name.casefold() == "rdpwrap.dll":
                ini = dll.parent / "rdpwrap.ini"
                covered = ini.is_file() and _ini_covers(ini.read_bytes(), versions)
            else:
                from . import bundled

                covered = _ini_covers(bundled.effective_ini_bytes(), versions)
            suffix = "已被 INI 覆盖" if covered else "尚未被 INI 覆盖"
            add("version", covered, f"TermService {versions[0]} {suffix}")
            version_uncovered = not covered
        except PermissionError:
            add("version", False, "无法确认版本兼容性：缺少读取权限。")
        except (OSError, KeyError, RuntimeError, pywintypes.error):
            add("version", False, "无法检测 TermService 版本或 INI 配置")
    try:
        recovery = pending_recovery(transaction_root())
    except (OSError, pywintypes.error):
        recovery = {"state": "manual_review", "reason": "transaction_root_unreadable"}
    reboot = None
    # 仅在回退已超时且服务仍卡在切换中时建议重启，不能把它判成部署成功。
    if (
        recovery
        and recovery.get("state") == "recovery_required"
        and recovery_ownership in {"windows", "auto-mas"}
        and service_state
        in {win32service.SERVICE_START_PENDING, win32service.SERVICE_STOP_PENDING}
        and any(
            recovery.get("steps", {}).get(step, {}).get("error") == "TimeoutError"
            for step in ("service_stopped", "service_state")
        )
    ):
        reboot = "recovery_restart"
    if deployed_transaction and not recovery:
        reboot = _reboot_status(deployed_transaction, checks)
    return {
        **({"rebootStatus": reboot} if reboot else {}),
        "checks": checks,
        "externallyManaged": recovery_ownership == "external",
        "recoveryOwnership": recovery_ownership,
        "deployedTransactionId": deployed_transaction,
        "versionUncovered": version_uncovered,
        "pendingRecovery": recovery,
    }
