"""在父会话中承载 Windows RDP ActiveX。"""

from __future__ import annotations

import ctypes as C
import os
import queue
import time
from collections.abc import Callable
from ctypes import wintypes as W
from pathlib import Path
from typing import Any

import win32api
import win32con
import win32event
import win32process

from ..types import AuthMode
from .credentials import Credential
from .native import (
    SYSTEM32,
    bind,
    checked,
    child_session,
    kernel32,
    process_session,
    session_state,
    user32,
)

CLSID = "{A0C63C30-F08D-4AB4-907C-34905D770C7D}"
WINDOW_CLASS = "AutoMasDesktopSession"
WM_SIZE, WM_CLOSE, WM_SETFOCUS = 5, 0x10, 7
WM_DISPLAYCHANGE, WM_TIMER, WM_RDP_EVENT = 0x7E, 0x113, 0x8002
WM_HOST_COMMAND = 0x8003
SW_SHOW_NOACTIVATE, SW_RESTORE = 4, 9
SWP_NOSIZE, SWP_NOMOVE, SWP_NOZORDER, SWP_NOACTIVATE = 1, 2, 4, 16
GW_HWNDPREV = 3
WS_POPUP, WS_CLIPCHILDREN, WS_CHILD, WS_VISIBLE = (
    0x80000000,
    0x02000000,
    0x40000000,
    0x10000000,
)
WS_CLIPSIBLINGS = 0x04000000
WNDPROC = C.WINFUNCTYPE(C.c_ssize_t, W.HWND, W.UINT, W.WPARAM, W.LPARAM)
MONITORENUMPROC = C.WINFUNCTYPE(W.BOOL, W.HANDLE, W.HDC, C.POINTER(W.RECT), W.LPARAM)


class WNDCLASS(C.Structure):
    _fields_ = [
        ("style", W.UINT),
        ("proc", WNDPROC),
        ("cls_extra", C.c_int),
        ("wnd_extra", C.c_int),
        ("instance", W.HINSTANCE),
        ("icon", W.HICON),
        ("cursor", W.HANDLE),
        ("background", W.HBRUSH),
        ("menu", W.LPCWSTR),
        ("name", W.LPCWSTR),
    ]


class GUITHREADINFO(C.Structure):
    _fields_ = [
        ("size", W.DWORD),
        ("flags", W.DWORD),
        ("active", W.HWND),
        ("focus", W.HWND),
        ("capture", W.HWND),
        ("menu_owner", W.HWND),
        ("move_size", W.HWND),
        ("caret", W.HWND),
        ("caret_rect", W.RECT),
    ]


class RdpEvents:
    def __init__(self, viewer: RdpViewer) -> None:
        self.viewer = viewer

    def OnLoginComplete(self):
        self.viewer.queue_event("login_complete")

    def OnDisconnected(self, reason):
        self.viewer.queue_event("disconnected", reason)

    def OnFatalError(self, error):
        self.viewer.queue_event("fatal_error", error)

    def OnLogonError(self, error):
        self.viewer.queue_event("logon_error", error)

    def OnRemoteDesktopSizeChange(self, width, height):
        self.viewer.queue_event("remote_size", width, height)

    def OnRequestContainerMinimize(self):
        self.viewer.queue_event("minimize_requested")

    def OnConfirmClose(self):
        return False


def _preview_owner(window: int):
    # Only wait on the process that owns the verified preview HWND; never open
    # it with termination rights or resolve the same PID again on each tick.
    _, pid = win32process.GetWindowThreadProcessId(window)
    handle = win32api.OpenProcess(win32con.SYNCHRONIZE, False, pid)
    try:
        if win32process.GetWindowThreadProcessId(window)[1] != pid:
            raise RuntimeError("preview_owner_changed")
    except BaseException:
        handle.Close()
        raise
    return handle


class PreviewReparentUnconfirmed(RuntimeError):
    """The native child has not been proven to be back on its committed owner."""


class RdpViewer:
    # Retain both original process witnesses after a partial native reparent.
    _unconfirmed_owner: tuple[int, Any] | None = None
    _window_state_confirmed = True

    def __init__(
        self,
        *,
        auth_mode: AuthMode = "password",
        port: int,
        size: tuple[int, int],
        owner: int | None,
        bounds: tuple[int, int, int, int],
        report: Callable[..., None],
        tick: Callable[[], None],
        on_connected: Callable[[], None],
        adopt_session_id: int | None = None,
        input_enabled: bool = True,
    ) -> None:
        self.auth_mode = auth_mode
        self.port = port
        self.size = size
        self.owner = owner
        self.owner_process = _preview_owner(owner) if owner else None
        self.thread_timer = 0
        self.attachment_id: str | None = None
        self.bounds = bounds
        self.report = report
        self.tick = tick
        self.on_connected = on_connected
        self.adopt_session_id = adopt_session_id
        self.input_enabled = input_enabled
        self.parent_session = process_session(os.getpid())
        self.preview = self.host = None
        self.rdp = self.events = self.active_object = None
        self.login_complete = False
        self.connect_started = False
        self.logon_error: int | None = None
        self.session_id: int | None = None
        self.remote_size: tuple[int, int] | None = None
        self.started = time.monotonic()
        self.closing = False
        self._tick_due = False
        self._disconnect_seen = False
        self.window_state = "visible" if owner is not None else "hidden"
        self.phase = "connecting"
        self.last_observation: tuple | None = None
        self.last_input_state: tuple[str, str, str] | None = None
        self.event_queue: queue.SimpleQueue[tuple[str, tuple[int, ...]]] = (
            queue.SimpleQueue()
        )
        self.window_proc = WNDPROC(self.on_message)
        self.instance = bind(kernel32, "GetModuleHandleW", W.HMODULE, W.LPCWSTR)(None)
        self.show = bind(user32, "ShowWindow", W.BOOL, W.HWND, C.c_int)
        self.move = bind(
            user32,
            "SetWindowPos",
            W.BOOL,
            W.HWND,
            W.HWND,
            C.c_int,
            C.c_int,
            C.c_int,
            C.c_int,
            W.UINT,
        )
        self.iconic = bind(user32, "IsIconic", W.BOOL, W.HWND)
        self.visible = bind(user32, "IsWindowVisible", W.BOOL, W.HWND)
        self.embedded = owner is not None

    def _embed(self, embedded: bool, *, force: bool = False) -> None:
        if not force and self.embedded == embedded:
            return
        set_parent = bind(user32, "SetParent", W.HWND, W.HWND, W.HWND)
        set_style = bind(user32, "SetWindowLongW", W.LONG, W.HWND, C.c_int, W.LONG)

        def change_parent(parent: int | None) -> None:
            C.set_last_error(0)
            if not set_parent(self.preview, parent) and C.get_last_error():
                checked(False, "SetParent")

        def change_style(style: int) -> None:
            C.set_last_error(0)
            if not set_style(
                self.preview,
                -16,
                style | WS_VISIBLE | WS_CLIPCHILDREN | WS_CLIPSIBLINGS,
            ):
                if C.get_last_error():
                    checked(False, "SetWindowLongW(GWL_STYLE)")

        if embedded:
            change_style(WS_CHILD)
            try:
                change_parent(self.owner)
            except OSError:
                change_style(WS_POPUP)
                raise
        else:
            change_parent(None)
            change_style(WS_POPUP)
        if force:
            expected = self.owner if embedded else None
            if (
                not bind(user32, "IsWindow", W.BOOL, W.HWND)(self.preview)
                or (bind(user32, "GetParent", W.HWND, W.HWND)(self.preview) or None)
                != expected
            ):
                raise PreviewReparentUnconfirmed("session_unverified")
        self.embedded = embedded

    def open(self, credential: Credential | None) -> None:
        name = WINDOW_CLASS
        cursor = bind(user32, "LoadCursorW", W.HANDLE, W.HINSTANCE, C.c_void_p)
        cls = WNDCLASS(
            0,
            self.window_proc,
            0,
            0,
            self.instance,
            None,
            cursor(None, 32512),
            W.HBRUSH(5),
            None,
            name,
        )
        register = bind(user32, "RegisterClassW", W.ATOM, C.POINTER(WNDCLASS))
        checked(register(C.byref(cls)), "RegisterClassW")
        create = bind(
            user32,
            "CreateWindowExW",
            W.HWND,
            W.DWORD,
            W.LPCWSTR,
            W.LPCWSTR,
            W.DWORD,
            C.c_int,
            C.c_int,
            C.c_int,
            C.c_int,
            W.HWND,
            W.HMENU,
            W.HINSTANCE,
            W.LPVOID,
        )
        self.preview = checked(
            create(
                0x80,
                name,
                "AUTO-MAS",
                (WS_CHILD if self.embedded else WS_POPUP)
                | WS_CLIPCHILDREN
                | WS_CLIPSIBLINGS,
                *self.bounds,
                self.owner,
                None,
                self.instance,
                None,
            ),
            "CreateWindowExW(preview)",
        )
        self.host = checked(
            create(
                0,
                "STATIC",
                "",
                WS_CHILD | WS_VISIBLE | WS_CLIPCHILDREN,
                0,
                0,
                *self.bounds[2:],
                self.preview,
                None,
                self.instance,
                None,
            ),
            "CreateWindowExW(ATL host)",
        )
        if self.embedded:
            self.position(self.bounds)
            self.show(self.preview, SW_SHOW_NOACTIVATE)
        else:
            # 在第一次显示前移出所有显示器，不短暂覆盖主桌面。
            self._park()
        self.report("viewer_step", step="window_ready", size=self.size)
        self.set_input_enabled(self.input_enabled)
        self.connect(credential)
        timer = bind(
            user32, "SetTimer", C.c_size_t, W.HWND, C.c_size_t, W.UINT, C.c_void_p
        )
        # A window timer disappears with Electron’s embedded HWND. The thread
        # timer keeps EOF/owner checks alive even after the window tree is gone.
        self.thread_timer = checked(timer(None, 0, 100, None), "SetTimer")

    def set_input_enabled(self, enabled: bool) -> None:
        previous = self.input_enabled
        self.input_enabled = enabled
        if self.host:
            # 禁用 ActiveX 的承载窗口及子窗口，不隐藏画面或中断渲染。
            enable = bind(user32, "EnableWindow", W.BOOL, W.HWND, W.BOOL)
            is_enabled = bind(user32, "IsWindowEnabled", W.BOOL, W.HWND)
            enable(self.host, enabled)
            if bool(is_enabled(self.host)) != enabled:
                self.input_enabled = previous
                raise RuntimeError("无法切换 ActiveX 输入状态")
            if previous != enabled and self.window_state == "visible":
                self._redraw_host()

    def _redraw_host(self) -> None:
        if not self.host:
            return
        # 只让 ActiveX 子树异步重绘，避免同步刷背景造成闪白或重入。
        redraw = bind(
            user32, "RedrawWindow", W.BOOL, W.HWND, C.POINTER(W.RECT), W.HANDLE, W.UINT
        )
        redraw(
            self.host,
            None,
            None,
            win32con.RDW_INVALIDATE | win32con.RDW_ALLCHILDREN | win32con.RDW_NOERASE,
        )

    def attach(self, owner: int, bounds: tuple[int, int, int, int]) -> None:
        self.reconcile_attachment()
        next_process = _preview_owner(owner)
        previous = self.owner, self.bounds, self.window_state, self.owner_process
        try:
            if self.owner is not None and self.owner != owner:
                self.detach()
            self.owner = owner
            self.bounds = bounds
            if self.window_state == "visible":
                self.position(bounds)
            else:
                self.set_window_state("visible", attaching=True)
        except BaseException:
            self.owner, self.bounds, self.window_state, self.owner_process = previous
            self._unconfirmed_owner = (owner, next_process)
            self.reconcile_attachment()
            raise
        self.owner_process = next_process

    @staticmethod
    def _owner_gone(owner, process) -> bool:
        return process is not None and (
            win32event.WaitForSingleObject(process, 0) == win32event.WAIT_OBJECT_0
            or not bind(user32, "IsWindow", W.BOOL, W.HWND)(owner)
        )

    def reconcile_attachment(self) -> None:
        pending = self._unconfirmed_owner
        if pending is None:
            return
        try:
            # SetParent(B) may have succeeded before positioning B failed.
            # Reapply and verify the real HWND parent irrespective of the cached bit.
            old_gone = self._owner_gone(self.owner, self.owner_process)
            visible = (
                not old_gone
                and self.owner is not None
                and self.window_state == "visible"
            )
            self._embed(visible, force=True)
            if visible:
                self.position(self.bounds)
                self.show(self.preview, SW_SHOW_NOACTIVATE)
            else:
                self._park()
        except (OSError, RuntimeError) as error:
            raise PreviewReparentUnconfirmed("session_unverified") from error
        if old_gone:
            self.owner = self.owner_process = self.attachment_id = None
            self.window_state = "hidden"
        self._window_state_confirmed = True
        self._unconfirmed_owner = None
        pending[1].Close()

    def owner_exited(self) -> bool:
        if pending := self._unconfirmed_owner:
            # The transport may itself have been destroyed with its parent.
            if not bind(user32, "IsWindow", W.BOOL, W.HWND)(self.preview):
                return True
            # One owner's death is not proof that the uncertain native carrier died.
            return (
                self.owner_process is None
                or self._owner_gone(self.owner, self.owner_process)
            ) and self._owner_gone(*pending)
        return self._owner_gone(self.owner, self.owner_process)

    def detach(self) -> None:
        self.set_window_state("hidden")
        self.owner = None
        self.owner_process = None

    def position(self, bounds: tuple[int, int, int, int]) -> None:
        self.bounds = bounds
        if self.window_state == "visible":
            checked(
                # HWND_TOP 只调整同一父窗内的顺序，避免 Chromium 渲染子窗遮住画面。
                self.move(self.preview, None, *bounds, SWP_NOACTIVATE),
                "Position preview",
            )

    def _park(self) -> None:
        # 后台模式临时把 ActiveX 停到屏幕外，恢复时装回 Electron 客户区。
        self._embed(False)
        if self.iconic(self.preview):
            self.show(self.preview, SW_RESTORE)
        edges: list[int] = []

        @MONITORENUMPROC
        def remember(_monitor, _dc, rect, _data):
            edges.append(rect.contents.right)
            return True

        enumerate_monitors = bind(
            user32,
            "EnumDisplayMonitors",
            W.BOOL,
            W.HDC,
            C.POINTER(W.RECT),
            MONITORENUMPROC,
            W.LPARAM,
        )
        checked(enumerate_monitors(None, None, remember, 0), "EnumDisplayMonitors")
        checked(
            self.move(
                self.preview,
                None,
                max(edges) + 64,
                0,
                0,
                0,
                SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE,
            ),
            "Park preview",
        )
        self.show(self.preview, SW_SHOW_NOACTIVATE)
        monitor = bind(user32, "MonitorFromWindow", W.HANDLE, W.HWND, W.DWORD)
        if (
            monitor(self.preview, 0)
            or self.iconic(self.preview)
            or not self.visible(self.host)
        ):
            raise RuntimeError("proxy_parking_failed")

    def set_window_state(self, state: str, *, attaching: bool = False) -> None:
        if self.owner is None and state != "hidden":
            return
        if state == self.window_state and self._window_state_confirmed:
            return
        previous = self.window_state
        # A failed rollback invalidates both the cached state and parent relation.
        if not self._window_state_confirmed:
            self._embed(state == "visible", force=True)
        self.window_state = state
        try:
            if state == "visible":
                if self.iconic(self.preview):
                    self.show(self.preview, SW_RESTORE)
                self._embed(True)
                self.position(self.bounds)
                self.show(self.preview, SW_SHOW_NOACTIVATE)
                self._redraw_host()
            else:
                self._park()
        except (OSError, RuntimeError):
            self.window_state = previous
            if attaching:
                # attach() owns rollback to the previous HWND and its process handle.
                raise
            self._window_state_confirmed = False
            # SetParent may already have succeeded when positioning failed.
            # Restore the actual carrier before acknowledging its previous state.
            self._embed(previous == "visible", force=True)
            if previous == "visible":
                self.position(self.bounds)
                self.show(self.preview, SW_SHOW_NOACTIVATE)
            else:
                self._park()
            self._window_state_confirmed = True
            raise
        self._window_state_confirmed = True
        self.report("window", state=state, bounds=self.bounds)

    def sample_input(self) -> None:
        """记录前台预览的焦点、鼠标捕获与命中归属，不记录输入内容。"""
        foreground = bind(user32, "GetForegroundWindow", W.HWND)
        if self.window_state != "visible" or foreground() != self.owner:
            self.last_input_state = None
            return

        get_info = bind(
            user32, "GetGUIThreadInfo", W.BOOL, W.DWORD, C.POINTER(GUITHREADINFO)
        )
        info = GUITHREADINFO(size=C.sizeof(GUITHREADINFO))
        get_cursor = bind(user32, "GetCursorPos", W.BOOL, C.POINTER(W.POINT))
        cursor = W.POINT()
        if not get_info(0, C.byref(info)) or not get_cursor(C.byref(cursor)):
            return

        hit_test = bind(user32, "WindowFromPoint", W.HWND, W.POINT)
        hit = hit_test(cursor)
        is_child = bind(user32, "IsChild", W.BOOL, W.HWND, W.HWND)

        def region(hwnd: int | None) -> str:
            if not hwnd:
                return "none"
            if hwnd == self.host or is_child(self.host, hwnd):
                return "rdp"
            if hwnd == self.preview:
                return "preview"
            if hwnd == self.owner or is_child(self.owner, hwnd):
                return "container"
            return "other"

        state = (region(info.focus), region(info.capture), region(hit))
        if state != self.last_input_state:
            self.last_input_state = state
            self.report("viewer_input", focus=state[0], capture=state[1], hit=state[2])

    def _restore_preview_order(self) -> None:
        """Chromium 可在后台重新置顶渲染子窗，恢复画面不应依赖鼠标命中。"""
        if (
            not self.embedded
            or self.window_state != "visible"
            or self._unconfirmed_owner
        ):
            return
        previous = bind(user32, "GetWindow", W.HWND, W.HWND, W.UINT)
        sibling = previous(self.preview, GW_HWNDPREV)
        if not sibling:
            return
        name = C.create_unicode_buffer(64)
        get_class = bind(user32, "GetClassNameW", C.c_int, W.HWND, W.LPWSTR, C.c_int)
        if (
            not get_class(sibling, name, len(name))
            or name.value != "Chrome_RenderWidgetHostHWND"
        ):
            return
        moved = self.move(
            self.preview, None, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
        )
        if moved:
            self._redraw_host()
        self.report("viewer_input_order", restored=bool(moved))

    def queue_event(self, name: str, *args: int) -> None:
        if name == "disconnected":
            # 关闭时仍需接收 STA 断开确认，但不能再向宿主报告运行态变化。
            self._disconnect_seen = True
        if not self.closing:
            self.event_queue.put((name, args))
            post = bind(
                user32, "PostMessageW", W.BOOL, W.HWND, W.UINT, W.WPARAM, W.LPARAM
            )
            if self.preview:
                post(self.preview, WM_RDP_EVENT, 0, 0)

    def handle_events(self) -> None:
        while not self.event_queue.empty():
            name, args = self.event_queue.get_nowait()
            self.report("rdp_event", name=name, nativeCodes=args)
            if name == "login_complete":
                self.login_complete = True
                self.logon_error = None
            elif name == "logon_error":
                if args[0] in {
                    0,
                    1,
                    -1,
                    -1073741715,
                    -1073741714,
                    -1073741276,
                    -1073741260,
                }:
                    self.logon_error = args[0]
            elif name == "disconnected":
                if self.phase == "disconnected":
                    continue
                self.login_complete = False
                self.phase = "disconnected"
                self.report(
                    "state",
                    state=self.phase,
                    code="rdp_disconnected",
                    nativeCodes=(*args, int(self.rdp.ExtendedDisconnectReason)),
                    logonError=self.logon_error,
                    sessionId=self.session_id,
                )
            elif name == "fatal_error":
                self.login_complete = False
                self.phase = "disconnected"
                self.report(
                    "state",
                    state=self.phase,
                    code="rdp_fatal",
                    logonError=self.logon_error,
                    sessionId=self.session_id,
                )
            elif name == "remote_size":
                self.remote_size = (args[0], args[1])
                self.report("desktop_size", size=self.remote_size, expected=self.size)
                if self.remote_size != self.size:
                    self.phase = "disconnected"
                    self.report(
                        "state",
                        state=self.phase,
                        code="desktop_size_changed",
                        sessionId=self.session_id,
                    )
            elif name == "minimize_requested":
                self.report("minimize_requested")

    def sample(self) -> None:
        if self.phase == "disconnected":
            return
        if self.phase == "connected":
            self.sample_input()
        if self.login_complete and int(self.rdp.Connected) == 1:
            try:
                session = child_session()
                active = (
                    session not in (None, 0, self.parent_session)
                    and session_state(session) == 0
                )
            except OSError as exc:
                native_code = getattr(exc, "winerror", None)
                observation = ("query_failed", native_code)
                if self.last_observation != observation:
                    self.report(
                        "viewer_step", step="query_failed", nativeCode=native_code
                    )
                    self.last_observation = observation
                if self.session_id is None:
                    return
                session, active = None, False
            else:
                if self.last_observation != (session, active):
                    self.report(
                        "viewer_step",
                        step="session_observed",
                        sessionId=session,
                        active=active,
                    )
                    self.last_observation = (session, active)
            if self.session_id is None and active:
                if (
                    self.adopt_session_id is not None
                    and session != self.adopt_session_id
                ):
                    self.phase = "disconnected"
                    self.report("state", state=self.phase, code="session_changed")
                    return
                self.session_id = session
                if self.remote_size is None:
                    self.remote_size = (
                        int(self.rdp.DesktopWidth),
                        int(self.rdp.DesktopHeight),
                    )
                self.on_connected()
                self.phase = "connected"
                self.report(
                    "state",
                    state=self.phase,
                    sessionId=session,
                    size=self.remote_size,
                    adopted=self.adopt_session_id is not None,
                )
            elif self.session_id is not None and (
                session != self.session_id or not active
            ):
                self.phase = "disconnected"
                self.report(
                    "state",
                    state=self.phase,
                    code="session_changed",
                    sessionId=self.session_id,
                    observed=session,
                )
        if self.phase == "connecting" and time.monotonic() - self.started >= 90:
            self.phase = "disconnected"
            self.report(
                "state",
                state=self.phase,
                code="connect_timeout",
                logonError=self.logon_error,
                sessionId=self.session_id,
            )

    def on_message(self, hwnd, message, wparam, lparam):
        default = bind(
            user32, "DefWindowProcW", C.c_ssize_t, W.HWND, W.UINT, W.WPARAM, W.LPARAM
        )
        if self.closing or hwnd != self.preview:
            return default(hwnd, message, wparam, lparam)
        try:
            if message == WM_CLOSE:
                self.report("close_requested")
                return 0
            if message == WM_SIZE and wparam != 1 and self.host:
                rect = W.RECT()
                get_rect = bind(
                    user32, "GetClientRect", W.BOOL, W.HWND, C.POINTER(W.RECT)
                )
                checked(get_rect(self.preview, C.byref(rect)), "GetClientRect")
                checked(
                    self.move(
                        self.host,
                        None,
                        0,
                        0,
                        rect.right,
                        rect.bottom,
                        SWP_NOZORDER | SWP_NOACTIVATE,
                    ),
                    "Resize ATL host",
                )
            elif (
                message == WM_SETFOCUS
                and self.input_enabled
                and self.host
                and self.window_state == "visible"
            ):
                set_focus = bind(user32, "SetFocus", W.HWND, W.HWND)
                C.set_last_error(0)
                if not set_focus(self.host) and (code := C.get_last_error()):
                    self.report("viewer_focus_failed", nativeCode=code)
            elif message == WM_DISPLAYCHANGE and self.window_state != "visible":
                self._park()
            elif message == WM_RDP_EVENT:
                self.handle_events()
                return 0
            elif message == WM_TIMER:
                self._tick_due = True
                return 0
        except Exception as exc:
            self.report(
                "viewer_error",
                code=type(exc).__name__,
                nativeCode=getattr(exc, "winerror", None),
            )
            self.phase = "disconnected"
            self.report(
                "state",
                state=self.phase,
                code="viewer_failed",
                sessionId=self.session_id,
            )
        return default(hwnd, message, wparam, lparam)

    def connect(self, credential: Credential | None) -> None:
        from comtypes import GUID, STDMETHOD, COMError, IUnknown
        from comtypes.automation import VARIANT
        from comtypes.client import GetEvents, GetModule
        from comtypes.typeinfo import LoadTypeLibEx

        class IOleInPlaceActiveObject(IUnknown):
            _iid_ = GUID("{00000117-0000-0000-C000-000000000046}")
            _methods_ = [
                STDMETHOD(C.HRESULT, "GetWindow", [C.POINTER(W.HWND)]),
                STDMETHOD(C.HRESULT, "ContextSensitiveHelp", [W.BOOL]),
                STDMETHOD(C.HRESULT, "TranslateAccelerator", [C.POINTER(W.MSG)]),
            ]

        mstscax = GetModule(
            LoadTypeLibEx(str(Path(os.environ["SystemRoot"]) / "System32/mstscax.dll"))
        )
        self.report("viewer_step", step="mstscax_loaded")
        atl = C.WinDLL("atl", use_last_error=True, winmode=SYSTEM32)
        pointer = C.POINTER(IUnknown)
        create = bind(
            atl,
            "AtlAxCreateControlEx",
            C.HRESULT,
            W.LPCWSTR,
            W.HWND,
            C.c_void_p,
            C.POINTER(pointer),
            C.POINTER(pointer),
            C.POINTER(GUID),
            pointer,
        )
        control = pointer()
        create(CLSID, self.host, None, None, C.byref(control), C.byref(GUID()), None)
        if not control:
            raise RuntimeError("activex_missing")
        self.rdp = control.QueryInterface(mstscax.IMsRdpClient10)
        self.report("viewer_step", step="activex_ready")
        try:
            self.active_object = control.QueryInterface(IOleInPlaceActiveObject)
        except COMError as exc:
            if exc.hresult != -2147467262:  # E_NOINTERFACE
                raise
        self.events = GetEvents(
            control, RdpEvents(self), interface=mstscax.IMsTscAxEvents
        )
        self.report("viewer_step", step="events_attached")
        rdp = self.rdp
        rdp.Server = "localhost"
        rdp.DesktopWidth, rdp.DesktopHeight = self.size
        rdp.ColorDepth = 32
        rdp.SecuredSettings2.AudioRedirectionMode = 0
        settings = rdp.AdvancedSettings7
        settings.RDPPort = self.port
        settings.EnableCredSspSupport = True
        settings.SmartSizing = True
        settings.EnableAutoReconnect = False
        self.report("viewer_step", step="rdp_settings_applied")
        nonscriptable = control.QueryInterface(mstscax.IMsRdpClientNonScriptable5)
        nonscriptable.UseMultimon = False
        nonscriptable.AllowCredentialSaving = False
        nonscriptable.AllowPromptingForCredentials = False
        extended = control.QueryInterface(mstscax.IMsRdpExtendedSettings)
        extended.Property["ConnectToChildSession"] = C.byref(VARIANT(True))
        if self.auth_mode == "passwordless":
            extended.Property["DisableCredentialsDelegation"] = C.byref(VARIANT(True))
        # 主桌面与子会话各自处理输入法，避免切走分身时影响主桌面的候选框。
        try:
            extended.Property["RedirectTextProcessing"] = C.byref(VARIANT(False))
        except COMError as exc:
            # 旧版 RDP 控件不支持此属性，保留其默认行为。
            self.report(
                "viewer_step",
                step="text_redirection_unavailable",
                nativeCode=exc.hresult,
            )
        else:
            self.report("viewer_step", step="text_redirection_disabled")
        # 本机凭证登录交给 CredSSP。无密码连接保留子会话的本机登录入口。
        if credential is not None:
            rdp.Domain, rdp.UserName = credential.rdp_identity
            nonscriptable.ClearTextPassword = credential.password
        current = child_session()
        if current != self.adopt_session_id:
            # 验证凭据和初始化 ActiveX 期间也可能出现别的子会话。
            self.phase = "disconnected"
            self.report(
                "state",
                state="idle",
                viewerStarted=True,
                code="existing_child_session"
                if self.adopt_session_id is None
                else "session_changed",
                existingSessionId=current,
            )
            return
        self.report("viewer_step", step="connect_start")
        self.started = time.monotonic()
        self.connect_started = True
        rdp.Connect()
        self.report("viewer_step", step="connect_returned")

    def pump_until(self, finished: Callable[[], bool]) -> None:
        from comtypes import COMError

        get = bind(
            user32, "GetMessageW", C.c_int, C.POINTER(W.MSG), W.HWND, W.UINT, W.UINT
        )
        translate = bind(user32, "TranslateMessage", W.BOOL, C.POINTER(W.MSG))
        dispatch = bind(user32, "DispatchMessageW", C.c_ssize_t, C.POINTER(W.MSG))
        is_child = bind(user32, "IsChild", W.BOOL, W.HWND, W.HWND)
        message = W.MSG()
        while not finished() and (result := get(C.byref(message), None, 0, 0)) != 0:
            if result == -1:
                checked(False, "GetMessageW")
            keyboard = 0x100 <= message.message <= 0x109
            mouse = 0x200 <= message.message <= 0x20E
            rdp_input = (
                (keyboard or mouse)
                and self.host
                and (message.hWnd == self.host or is_child(self.host, message.hWnd))
            )
            if rdp_input and not self.input_enabled:
                # 切换时消息队列可能仍有旧的输入，不转交给 ActiveX。
                continue
            if keyboard and rdp_input and self.active_object:
                try:
                    if self.active_object.TranslateAccelerator(C.byref(message)) == 0:
                        continue
                except COMError:
                    # ActiveX 可拒绝此条快捷键，继续按普通消息分发。
                    pass
            timer = (
                not message.hWnd
                and message.message == WM_TIMER
                and message.wParam == self.thread_timer
            )
            if timer or (not message.hWnd and message.message == WM_HOST_COMMAND):
                self._tick_due = True
            translate(C.byref(message))
            dispatch(C.byref(message))
            if self._tick_due and not self.closing:
                self._tick_due = False
                # tick 可关闭 ActiveX；必须在窗口过程返回后执行，避免同步销毁重入。
                try:
                    if timer:
                        self._restore_preview_order()
                    self.tick()
                except Exception as exc:
                    self.report(
                        "viewer_error",
                        code=type(exc).__name__,
                        nativeCode=getattr(exc, "winerror", None),
                    )
                    self.phase = "disconnected"
                    self.report(
                        "state",
                        state=self.phase,
                        code="viewer_failed",
                        sessionId=self.session_id,
                    )

    def _wait_disconnected(self) -> None:
        from comtypes import COMError

        peek = bind(
            user32,
            "PeekMessageW",
            W.BOOL,
            C.POINTER(W.MSG),
            W.HWND,
            W.UINT,
            W.UINT,
            W.UINT,
        )
        translate = bind(user32, "TranslateMessage", W.BOOL, C.POINTER(W.MSG))
        dispatch = bind(user32, "DispatchMessageW", C.c_ssize_t, C.POINTER(W.MSG))
        deadline = time.monotonic() + 5
        message = W.MSG()
        while not self._disconnect_seen and time.monotonic() < deadline:
            try:
                if self.rdp is None or int(self.rdp.Connected) == 0:
                    return
            except COMError:
                # 控件已失去 COM 连接时不再访问其状态。
                return
            if peek(C.byref(message), None, 0, 0, 1):  # PM_REMOVE
                translate(C.byref(message))
                dispatch(C.byref(message))
            else:
                time.sleep(0.01)

    def close(self) -> None:
        from comtypes import COMError

        if self.closing:
            return
        self.closing = True
        self._tick_due = False
        self.report("viewer_step", step="close_start")
        if self.thread_timer:
            bind(user32, "KillTimer", W.BOOL, W.HWND, C.c_size_t)(
                None, self.thread_timer
            )
            self.thread_timer = 0
        if self._unconfirmed_owner is not None:
            self._unconfirmed_owner[1].Close()
            self._unconfirmed_owner = None
        self.owner_process = None
        try:
            if self.rdp is not None:
                try:
                    connected = int(self.rdp.Connected) != 0
                except COMError:
                    connected = False
                if connected:
                    self.report("viewer_step", step="close_disconnect_start")
                    self.rdp.Disconnect()
                    self.report("viewer_step", step="close_disconnect_returned")
                    self.report("viewer_step", step="close_wait_disconnected")
                    self._wait_disconnected()
        finally:
            try:
                if self.events is not None:
                    self.report("viewer_step", step="close_events_disconnect")
                    self.events.disconnect()
            finally:
                self.events = self.active_object = self.rdp = None
                if self.preview:
                    self.report("viewer_step", step="close_destroy_window")
                    destroy = bind(user32, "DestroyWindow", W.BOOL, W.HWND)
                    destroy(self.preview)
                    self.preview = self.host = None
                unregister = bind(
                    user32, "UnregisterClassW", W.BOOL, W.LPCWSTR, W.HINSTANCE
                )
                unregister(WINDOW_CLASS, self.instance)
                self.report("viewer_step", step="close_done")
