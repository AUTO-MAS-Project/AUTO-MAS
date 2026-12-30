"""在已核验的分身内短时观察窗口事件。只回传固定类别，不读取标题、截图或操作窗口。"""

# 部分自启动抑制和恢复机制参考 batvbs/DesktopTwin 项目 https://github.com/batvbs/DesktopTwin
# 参考 StartupGuardService.cs 限定分身范围。只观察窗口和短暂等待，不中止进程。
import asyncio
import ctypes as C
import os
import time
from collections.abc import Callable
from ctypes import wintypes as W
from typing import TYPE_CHECKING

import win32con
import win32event
import win32gui
import win32process
from pywintypes import error as WinError

from ..errors import SessionUnavailable
from .native import bind, process_session, user32
from .session_identity import _read_login

if TYPE_CHECKING:
    from app.utils.common.process.manager import ProcessInfo


def _name(logon: int) -> str:
    return rf"Local\AUTO-MAS-StartupObserver-{logon}"


def _observing() -> bool:
    # 只有经身份验证、MAS 托管的新登录在观察期持有该事件。手控或提前注销立即结束等待。
    try:
        login = _read_login(process_session(os.getpid()))
        if login is None or login.state != 0:
            return False
        handle = win32event.OpenEvent(win32con.SYNCHRONIZE, False, _name(login.logon))
        try:
            return win32event.WaitForSingleObject(handle, 0) == win32event.WAIT_OBJECT_0
        finally:
            handle.Close()
    except (OSError, WinError, SessionUnavailable):
        return False


def _clear(hwnd: int) -> bool:
    # 在客户区内部采样，使用实际命中窗口的根句柄，忽略游戏自己的嵌入子控件。
    if win32gui.GetForegroundWindow() != hwnd or win32gui.IsIconic(hwnd):
        return False
    _, _, width, height = win32gui.GetClientRect(hwnd)
    if width <= 0 or height <= 0:
        return False
    for x in (1, 5, 9):
        for y in (1, 5, 9):
            point = win32gui.ClientToScreen(hwnd, (width * x // 10, height * y // 10))
            hit = win32gui.WindowFromPoint(point)
            if not hit or win32gui.GetAncestor(hit, 2) != hwnd:
                return False
    return True


async def wait_game_visible(target: "ProcessInfo") -> bool:
    """分身窗口就绪后最多让出三秒，等连续稳定的首屏。保留脚本自身的超时和重试判定。"""
    from app.utils.common.process.manager import _find_ready_window

    if not _observing():
        return True
    deadline = time.monotonic() + 3
    stable = None
    while True:
        hwnd = None
        try:
            hwnd = await asyncio.to_thread(_find_ready_window, target)
            clear = bool(hwnd and _clear(hwnd))
        except (OSError, WinError, SessionUnavailable):
            clear = False
        if clear and stable == hwnd:
            return True
        stable = hwnd if clear else None
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(0.15)
        if not _observing():
            return True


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
    active = win32event.CreateEvent(None, True, False, _name(logon))
    try:
        for event in (foreground, shown):
            handle = hook(event, event, None, changed, 0, 0, 2)
            if not handle:
                raise C.WinError()
            handles.append(handle)
        win32event.SetEvent(active)
        end = time.monotonic() + 120
        while time.monotonic() < end and not win32gui.PumpWaitingMessages():
            time.sleep(0.1)
    finally:
        win32event.ResetEvent(active)
        active.Close()
        for handle in handles:
            unhook(handle)
