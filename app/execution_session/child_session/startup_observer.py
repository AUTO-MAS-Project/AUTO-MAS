"""在已核验的分身内短时观察窗口事件。只回传固定类别，不读取标题、截图或操作窗口。"""

import ctypes as C
import os
import time
from collections.abc import Callable
from ctypes import wintypes as W

import win32gui
import win32process

from .native import bind, process_session, user32
from .session_identity import _read_login


def overlaps(a: tuple[int, ...], b: tuple[int, ...]) -> bool:
    return max(a[0], b[0]) < min(a[2], b[2]) and max(a[1], b[1]) < min(a[3], b[3])


def observe(session: int, sid: str, logon: int, report: Callable[[str], None]) -> None:
    login = _read_login(session)
    if (
        process_session(os.getpid()) != session
        or not login
        or login.sid != sid
        or login.logon != logon
        or login.state != 0
    ):
        raise ValueError("session_changed")
    foreground, shown = 3, 0x8002
    callback_type = C.WINFUNCTYPE(
        None, W.HANDLE, W.DWORD, W.HWND, W.LONG, W.LONG, W.DWORD, W.DWORD
    )
    hook = bind(
        user32,
        "SetWinEventHook",
        W.HANDLE,
        W.DWORD,
        W.DWORD,
        W.HMODULE,
        callback_type,
        W.DWORD,
        W.DWORD,
        W.DWORD,
    )
    unhook = bind(user32, "UnhookWinEvent", W.BOOL, W.HANDLE)
    seen: set[str] = set()
    previous = win32gui.GetForegroundWindow()

    def notify(kind: str) -> None:
        if kind not in seen:
            seen.add(kind)
            report(kind)

    @callback_type
    def changed(_, event, hwnd, obj, child, thread, timestamp):
        nonlocal previous
        if not hwnd or obj or child:
            return
        try:
            if (
                not win32gui.IsWindowVisible(hwnd)
                or win32gui.GetAncestor(hwnd, 2) != hwnd
            ):
                return
            cls = win32gui.GetClassName(hwnd)
            if cls in ("Progman", "WorkerW", "Shell_TrayWnd", "tooltips_class32"):
                return
            if cls == "#32770":
                notify("dialog")
            old = previous
            if event == foreground:
                previous = hwnd
            if (
                not old
                or old == hwnd
                or not win32gui.IsWindowVisible(old)
                or win32gui.IsIconic(old)
            ):
                return
            if win32gui.GetClassName(old) in ("Progman", "WorkerW", "Shell_TrayWnd"):
                return
            if (
                win32process.GetWindowThreadProcessId(old)[1]
                == win32process.GetWindowThreadProcessId(hwnd)[1]
            ):
                return
            if event == foreground:
                notify("focus")
            # 仅报告几何重叠风险，不将它当作 OCR 失败或关闭弹窗的依据。
            if overlaps(win32gui.GetWindowRect(old), win32gui.GetWindowRect(hwnd)):
                notify("overlap")
        except (win32gui.error, OSError):
            return  # 窗口可能已在事件出队前关闭。

    handles = []
    try:
        for event in (foreground, shown):
            handle = hook(event, event, None, changed, 0, 0, 2)
            if not handle:
                raise C.WinError()
            handles.append(handle)
        end = time.monotonic() + 120
        while time.monotonic() < end and not win32gui.PumpWaitingMessages():
            time.sleep(0.1)
    finally:
        for handle in handles:
            unhook(handle)
