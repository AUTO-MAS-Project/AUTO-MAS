"""处理子会话登录时 Windows Shell 显示的已知跨设备错误。"""

import ctypes as C
import os
import time
from ctypes import wintypes as W
from pathlib import Path

import psutil
import win32gui
import win32process
from pywintypes import error as Win32Error

from .native import bind, process_session, user32


def dismiss_cross_device_error(timeout: float = 12) -> bool:
    """只关闭与已确认的 Windows Shell 跨设备启动错误匹配的对话框。"""
    windows = Path(os.environ["SystemRoot"])
    title = str(
        windows
        / "SystemApps"
        / "MicrosoftWindows.Client.CBS_cw5n1h2txyewy"
        / "CrossDeviceResume.exe"
    ).casefold()
    shell = windows / "System32" / "sihost.exe"
    session = process_session(os.getpid())
    send = bind(
        user32,
        "SendMessageTimeoutW",
        C.c_ssize_t,
        W.HWND,
        W.UINT,
        W.WPARAM,
        W.LPARAM,
        W.UINT,
        W.UINT,
        C.POINTER(C.c_size_t),
    )
    deadline = time.monotonic() + timeout
    requested: set[int] = set()

    def close_matching(hwnd: int, _) -> bool:
        try:
            if (
                hwnd in requested
                or not win32gui.IsWindowVisible(hwnd)
                or win32gui.GetClassName(hwnd) != "#32770"
                or win32gui.GetWindowText(hwnd).casefold() != title
            ):
                return True
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if (
                process_session(pid) != session
                or Path(psutil.Process(pid).exe()) != shell
            ):
                return True
            result = C.c_size_t()
            # WM_CLOSE, SMTO_ABORTIFHUNG：只通知该对话框关闭，不发送按键。
            if send(hwnd, 0x10, 0, 0, 0x2, 300, C.byref(result)):
                requested.add(hwnd)
        except (psutil.Error, OSError, Win32Error):
            # 枚举期间窗口或所属进程可能已退出。
            return True
        return True

    while True:
        win32gui.EnumWindows(close_matching, None)
        if time.monotonic() >= deadline:
            return bool(requested) and all(
                not win32gui.IsWindowVisible(hwnd) for hwnd in requested
            )
        time.sleep(0.25)
