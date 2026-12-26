"""只读检查 Windows 远程桌面归属、服务状态和监听状态。"""

import sys
from dataclasses import dataclass
from ntpath import normpath
from pathlib import PureWindowsPath
from typing import Literal

RdpOwner = Literal["windows", "external", "unknown"]
RdpService = Literal["running", "stopped", "unknown"]
RdpListener = Literal["listening", "not-listening", "unknown"]


@dataclass(frozen=True)
class RdpStatus:
    ownership: RdpOwner = "unknown"
    service: RdpService = "unknown"
    listener: RdpListener = "unknown"


def _registered_owner(dll: str, system_dir: str, windows_dir: str) -> RdpOwner:
    component = PureWindowsPath(normpath(dll.strip().strip('"')))
    if not component.is_absolute() or len(component.drive) != 2:
        return "unknown"
    if component == PureWindowsPath(system_dir) / "termsrv.dll":
        return "windows"
    # 仅识别指向 Windows 目录之外的第三方登记，不读取或载入该组件。
    if (
        component.suffix.casefold() == ".dll"
        and component.name.casefold() != "termsrv.dll"
        and not component.is_relative_to(PureWindowsPath(windows_dir))
    ):
        return "external"
    return "unknown"


def read_rdp_status() -> RdpStatus:
    if sys.platform != "win32":
        return RdpStatus()

    import winreg

    import pywintypes
    import win32api
    import win32service
    import win32ts

    ownership: RdpOwner = "unknown"
    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Services\TermService\Parameters",
            0,
            winreg.KEY_QUERY_VALUE | winreg.KEY_WOW64_64KEY,
        ) as key:
            dll, value_type = winreg.QueryValueEx(key, "ServiceDll")
        if isinstance(dll, str) and value_type in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
            ownership = _registered_owner(
                win32api.ExpandEnvironmentStrings(dll),
                win32api.GetSystemDirectory(),
                win32api.GetWindowsDirectory(),
            )
    except (OSError, pywintypes.error):
        pass

    service: RdpService = "unknown"
    try:
        manager = win32service.OpenSCManager(
            None, None, win32service.SC_MANAGER_CONNECT
        )
        try:
            handle = win32service.OpenService(
                manager, "TermService", win32service.SERVICE_QUERY_STATUS
            )
            try:
                status = win32service.QueryServiceStatus(handle)[1]
                if status == win32service.SERVICE_RUNNING:
                    service = "running"
                elif status == win32service.SERVICE_STOPPED:
                    service = "stopped"
            finally:
                win32service.CloseServiceHandle(handle)
        finally:
            win32service.CloseServiceHandle(manager)
    except (OSError, pywintypes.error):
        pass

    listener: RdpListener = "unknown"
    try:
        sessions = win32ts.WTSEnumerateSessions(win32ts.WTS_CURRENT_SERVER_HANDLE, 1, 0)
        listener = (
            "listening"
            if any(
                item["WinStationName"].casefold() == "rdp-tcp"
                and item["State"] == win32ts.WTSListen
                for item in sessions
            )
            else "not-listening"
        )
    except (OSError, pywintypes.error):
        pass
    # 仅返回这三个枚举：不导出路径、会话编号、用户名或凭据。
    return RdpStatus(ownership, service, listener)
