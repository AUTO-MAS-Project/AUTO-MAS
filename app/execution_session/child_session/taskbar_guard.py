"""在桌面分身会话内检测并恢复被 Windows 任务栏遮挡的全屏窗口层级。"""

from __future__ import annotations

import os
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from typing import Any, Protocol


def _format_error(error: BaseException) -> dict[str, object]:
    if sys.platform == "win32":
        from .diagnostics import error_fields

        return error_fields(error)
    code = getattr(error, "winerror", None) or getattr(error, "hresult", None)
    return {
        "error": type(error).__name__,
        "nativeCode": code if type(code) is int else None,
    }


_POLL_INTERVAL_SECONDS = 0.75
_MARK_THRESHOLD_HITS = 2
_RAISE_THRESHOLD_HITS = 5
_GIVE_UP_LOG_HITS = 8
_RELEASE_MAX_ATTEMPTS = 3
_RELEASE_RETRY_DELAY_SECONDS = 0.05
_MONITOR_EDGE_TOLERANCE_PX = 2

_SHELL_WINDOW_CLASSES = frozenset(
    {
        "Shell_TrayWnd",
        "Shell_SecondaryTrayWnd",
        "Progman",
        "WorkerW",
        "Windows.UI.Core.CoreWindow",
        "ApplicationFrameWindow",
        "MultitaskingViewFrame",
        "ForegroundStaging",
        "TaskListThumbnailWnd",
    }
)

_IGNORED_PROCESS_NAMES = frozenset(
    {
        "explorer.exe",
        "dwm.exe",
        "searchhost.exe",
        "startmenuexperiencehost.exe",
        "shellexperiencehost.exe",
        "lockapp.exe",
        "logonui.exe",
        "sihost.exe",
        "mstsc.exe",
        "auto-mas.exe",
        "auto-mas-local-rdp.exe",
    }
)

_HWND_TOPMOST = -1
_HWND_NOTOPMOST = -2
_GWL_EXSTYLE = -20
_WS_EX_TOPMOST = 0x00000008
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOACTIVATE = 0x0010
_SWP_NOOWNERZORDER = 0x0200
_MONITOR_DEFAULTTONEAREST = 2


@dataclass(frozen=True)
class _WindowIdentity:
    hwnd: int
    pid: int
    create_time: float


class _TaskbarApi(Protocol):
    def MarkFullscreenWindow(self, hwnd: int, fullscreen: bool) -> Any: ...


class _Backend(Protocol):
    def own_session(self) -> int: ...
    def window_session(self, pid: int) -> int | None: ...
    def is_window(self, hwnd: int) -> bool: ...
    def is_window_visible(self, hwnd: int) -> bool: ...
    def is_iconic(self, hwnd: int) -> bool: ...
    def class_name(self, hwnd: int) -> str: ...
    def window_pid(self, hwnd: int) -> int: ...
    def process_name(self, pid: int) -> str | None: ...
    def process_create_time(self, pid: int) -> float | None: ...
    def client_screen_rect(self, hwnd: int) -> tuple[int, int, int, int] | None: ...
    def window_rect(self, hwnd: int) -> tuple[int, int, int, int] | None: ...
    def monitor_for_window(
        self, hwnd: int
    ) -> tuple[int, tuple[int, int, int, int]] | None: ...
    def foreground_window(self) -> int: ...
    def find_taskbars(self) -> list[int]: ...
    def window_from_point(self, point: tuple[int, int]) -> int: ...
    def is_child(self, parent: int, child: int) -> bool: ...
    def window_ex_style(self, hwnd: int) -> int: ...
    def set_window_topmost(self, hwnd: int, topmost: bool) -> None: ...
    def create_taskbar_api(self) -> _TaskbarApi: ...
    def close(self) -> None: ...


def _create_taskbar_api() -> _TaskbarApi:
    from ctypes.wintypes import BOOL, HWND

    from comtypes import COMMETHOD, GUID, HRESULT, CoCreateInstance, IUnknown

    class _ITaskbarList2(IUnknown):
        _iid_ = GUID("{602D4995-B13A-429B-A66E-1935E44F4317}")
        _methods_ = [
            COMMETHOD([], HRESULT, "HrInit"),
            COMMETHOD([], HRESULT, "AddTab", (["in"], HWND, "hwnd")),
            COMMETHOD([], HRESULT, "DeleteTab", (["in"], HWND, "hwnd")),
            COMMETHOD([], HRESULT, "ActivateTab", (["in"], HWND, "hwnd")),
            COMMETHOD([], HRESULT, "SetActiveAlt", (["in"], HWND, "hwnd")),
            COMMETHOD(
                [],
                HRESULT,
                "MarkFullscreenWindow",
                (["in"], HWND, "hwnd"),
                (["in"], BOOL, "full"),
            ),
        ]

    api = CoCreateInstance(
        GUID("{56FDF344-FD6D-11d0-958A-006097C9A090}"),
        interface=_ITaskbarList2,
    )
    api.HrInit()
    return api


class _Win32Backend:
    """封装当前子会话内的 Win32 与 COM 调用，隔离平台依赖。"""

    def __init__(self, session_id: int) -> None:
        import psutil
        import win32api
        import win32gui
        import win32process
        from pywintypes import error as Win32Error

        from .native import process_session

        self._session_id = session_id
        self._psutil = psutil
        self._win32api = win32api
        self._win32gui = win32gui
        self._win32process = win32process
        self._win32_error = Win32Error
        self._process_session = process_session
        self._com_initialized = False

    def own_session(self) -> int:
        return self._session_id

    def window_session(self, pid: int) -> int | None:
        if pid <= 0:
            return None
        try:
            return int(self._process_session(pid))
        except OSError:
            return None

    def is_window(self, hwnd: int) -> bool:
        return bool(hwnd and self._win32gui.IsWindow(hwnd))

    def is_window_visible(self, hwnd: int) -> bool:
        return bool(hwnd and self._win32gui.IsWindowVisible(hwnd))

    def is_iconic(self, hwnd: int) -> bool:
        return bool(hwnd and self._win32gui.IsIconic(hwnd))

    def class_name(self, hwnd: int) -> str:
        try:
            return str(self._win32gui.GetClassName(hwnd))
        except self._win32_error:
            return ""

    def window_pid(self, hwnd: int) -> int:
        if not hwnd:
            return 0
        try:
            return int(self._win32process.GetWindowThreadProcessId(hwnd)[1])
        except self._win32_error:
            return 0

    def process_name(self, pid: int) -> str | None:
        if pid <= 0:
            return None
        try:
            return str(self._psutil.Process(pid).name())
        except (self._psutil.Error, OSError):
            return None

    def process_create_time(self, pid: int) -> float | None:
        if pid <= 0:
            return None
        try:
            return float(self._psutil.Process(pid).create_time())
        except (self._psutil.Error, OSError):
            return None

    def client_screen_rect(self, hwnd: int) -> tuple[int, int, int, int] | None:
        try:
            _, _, width, height = self._win32gui.GetClientRect(hwnd)
            if width <= 0 or height <= 0:
                return None
            x, y = self._win32gui.ClientToScreen(hwnd, (0, 0))
            return int(x), int(y), int(x + width), int(y + height)
        except self._win32_error:
            return None

    def window_rect(self, hwnd: int) -> tuple[int, int, int, int] | None:
        try:
            left, top, right, bottom = self._win32gui.GetWindowRect(hwnd)
            return int(left), int(top), int(right), int(bottom)
        except self._win32_error:
            return None

    def monitor_for_window(
        self, hwnd: int
    ) -> tuple[int, tuple[int, int, int, int]] | None:
        try:
            monitor = self._win32api.MonitorFromWindow(hwnd, _MONITOR_DEFAULTTONEAREST)
            if not monitor:
                return None
            left, top, right, bottom = self._win32api.GetMonitorInfo(monitor)["Monitor"]
            return int(monitor), (int(left), int(top), int(right), int(bottom))
        except self._win32_error:
            return None

    def foreground_window(self) -> int:
        try:
            return int(self._win32gui.GetForegroundWindow())
        except self._win32_error:
            return 0

    def find_taskbars(self) -> list[int]:
        bars: list[int] = []
        with suppress(self._win32_error):
            primary = int(self._win32gui.FindWindow("Shell_TrayWnd", None))
            if primary:
                bars.append(primary)
        after = 0
        while True:
            try:
                secondary = int(
                    self._win32gui.FindWindowEx(
                        0, after, "Shell_SecondaryTrayWnd", None
                    )
                )
            except self._win32_error:
                break
            if not secondary or secondary in bars:
                break
            bars.append(secondary)
            after = secondary
        return bars

    def window_from_point(self, point: tuple[int, int]) -> int:
        try:
            return int(self._win32gui.WindowFromPoint(point))
        except self._win32_error:
            return 0

    def is_child(self, parent: int, child: int) -> bool:
        if not parent or not child:
            return False
        try:
            return bool(self._win32gui.IsChild(parent, child))
        except self._win32_error:
            return False

    def window_ex_style(self, hwnd: int) -> int:
        return int(self._win32gui.GetWindowLong(hwnd, _GWL_EXSTYLE))

    def set_window_topmost(self, hwnd: int, topmost: bool) -> None:
        order = _HWND_TOPMOST if topmost else _HWND_NOTOPMOST
        self._win32gui.SetWindowPos(
            hwnd,
            order,
            0,
            0,
            0,
            0,
            _SWP_NOACTIVATE | _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOOWNERZORDER,
        )

    def create_taskbar_api(self) -> _TaskbarApi:
        if not self._com_initialized:
            import pythoncom

            pythoncom.CoInitialize()
            self._com_initialized = True
        return _create_taskbar_api()

    def close(self) -> None:
        if self._com_initialized:
            import pythoncom

            with suppress(Exception):
                pythoncom.CoUninitialize()
            self._com_initialized = False


def _rect_intersection(
    first: tuple[int, int, int, int], second: tuple[int, int, int, int]
) -> tuple[int, int, int, int] | None:
    left = max(first[0], second[0])
    top = max(first[1], second[1])
    right = min(first[2], second[2])
    bottom = min(first[3], second[3])
    if right <= left or bottom <= top:
        return None
    return left, top, right, bottom


def _probe_points(overlap: tuple[int, int, int, int]) -> tuple[tuple[int, int], ...]:
    left, top, right, bottom = overlap
    width = right - left
    height = bottom - top
    if width >= height:
        mid_y = (top + bottom) // 2
        return tuple((left + width * col // 4, mid_y) for col in (1, 2, 3))
    mid_x = (left + right) // 2
    return tuple((mid_x, top + height * row // 4) for row in (1, 2, 3))


class FullscreenTaskbarGuard:
    """监测子会话内全屏窗口是否被任务栏遮挡，并在失焦或退出时还原层级。"""

    def __init__(
        self,
        backend: _Backend,
        log: Callable[..., None],
    ) -> None:
        self._backend = backend
        self._log = log
        self._shell: _TaskbarApi | None = None
        self._target: _WindowIdentity | None = None
        self._last_state: tuple[int, bool, int, int] | None = None
        self._marked = False
        self._raised = False
        self._hits = 0
        self._release_attempts = 0

    def _same_identity(self, identity: _WindowIdentity) -> bool | None:
        if not self._backend.is_window(identity.hwnd):
            return False
        pid = self._backend.window_pid(identity.hwnd)
        if not pid:
            return None
        if pid != identity.pid:
            return False
        created = self._backend.process_create_time(pid)
        return None if created is None else created == identity.create_time

    def _undo(
        self, target: _WindowIdentity, action: Callable[[], None], event: str
    ) -> bool:
        same = self._same_identity(target)
        if same is not True:
            # 窗口消失或身份已变可直接结束，暂时无法核验时留待下次。
            return same is False
        try:
            action()
        except Exception as exc:  # noqa: BLE001 - 恢复失败不能中断收尾
            self._log("taskbar_release_error", **_format_error(exc))
            return False
        self._log(event, gamePid=target.pid)
        return True

    def release(self) -> bool:
        """尝试撤销本守卫的改动，返回是否可以放弃当前窗口记录。"""
        target = self._target
        if target is not None:
            if self._raised:
                self._raised = not self._undo(
                    target,
                    lambda: self._backend.set_window_topmost(target.hwnd, False),
                    "taskbar_restored",
                )
            shell = self._shell
            if self._marked and shell is not None:
                self._marked = not self._undo(
                    target,
                    lambda: shell.MarkFullscreenWindow(target.hwnd, False),
                    "taskbar_unmarked",
                )
            if self._raised or self._marked:
                self._release_attempts += 1
                if self._release_attempts < _RELEASE_MAX_ATTEMPTS:
                    return False
                self._log(
                    "taskbar_release_exhausted",
                    gamePid=target.pid,
                    topmostPending=self._raised,
                    fullscreenMarkPending=self._marked,
                )

        self._target = None
        self._last_state = None
        self._marked = False
        self._raised = False
        self._hits = 0
        self._release_attempts = 0
        return True

    def _inspect_fullscreen(
        self, hwnd: int
    ) -> tuple[_WindowIdentity, tuple[int, int, int, int], int] | None:
        if (
            not hwnd
            or not self._backend.is_window(hwnd)
            or not self._backend.is_window_visible(hwnd)
            or self._backend.is_iconic(hwnd)
        ):
            return None
        if self._backend.class_name(hwnd) in _SHELL_WINDOW_CLASSES:
            return None
        pid = self._backend.window_pid(hwnd)
        if pid <= 0 or self._backend.window_session(pid) != self._backend.own_session():
            return None
        image = self._backend.process_name(pid)
        if image is None or image.lower() in _IGNORED_PROCESS_NAMES:
            return None
        client_rect = self._backend.client_screen_rect(hwnd)
        if client_rect is None:
            return None
        monitor_info = self._backend.monitor_for_window(hwnd)
        if monitor_info is None:
            return None
        monitor, monitor_rect = monitor_info
        if not all(
            abs(actual - expected) <= _MONITOR_EDGE_TOLERANCE_PX
            for actual, expected in zip(client_rect, monitor_rect)
        ):
            return None
        created = self._backend.process_create_time(pid)
        if created is None:
            return None
        return (
            _WindowIdentity(hwnd=hwnd, pid=pid, create_time=created),
            client_rect,
            monitor,
        )

    def _is_covered_by_taskbar(
        self,
        client_rect: tuple[int, int, int, int],
        monitor: int,
    ) -> bool:
        for bar in self._backend.find_taskbars():
            if not self._backend.is_window_visible(bar):
                continue
            bar_monitor = self._backend.monitor_for_window(bar)
            if bar_monitor is not None and bar_monitor[0] != monitor:
                continue
            bar_rect = self._backend.window_rect(bar)
            if bar_rect is None:
                continue
            overlap = _rect_intersection(client_rect, bar_rect)
            if overlap is None:
                continue
            for point in _probe_points(overlap):
                hit = self._backend.window_from_point(point)
                if hit == bar or (hit != 0 and self._backend.is_child(bar, hit)):
                    return True
        return False

    def tick(self) -> None:
        foreground = self._backend.foreground_window()
        inspected = self._inspect_fullscreen(foreground)
        if inspected is None:
            self.release()
            return

        identity, client_rect, monitor = inspected
        # 先完成旧窗口的撤销，避免切回时把遗留置顶误认成窗口自身状态。
        if self._release_attempts or self._target != identity:
            if not self.release():
                return
            self._target = identity

        covered = self._is_covered_by_taskbar(client_rect, monitor)
        width = client_rect[2] - client_rect[0]
        height = client_rect[3] - client_rect[1]
        state = (identity.hwnd, covered, width, height)
        if state != self._last_state:
            self._log(
                "taskbar_check",
                gamePid=identity.pid,
                foregroundPid=identity.pid,
                active=True,
                covered=covered,
                fullscreen=True,
                width=width,
                height=height,
            )
            self._last_state = state

        self._hits = self._hits + 1 if covered else 0
        if self._hits == _MARK_THRESHOLD_HITS:
            if self._shell is None:
                self._shell = self._backend.create_taskbar_api()
            if (
                self._same_identity(identity)
                and self._backend.foreground_window() == identity.hwnd
            ):
                self._shell.MarkFullscreenWindow(identity.hwnd, True)
                self._marked = True
                self._log("taskbar_marked", gamePid=identity.pid)
        elif self._hits == _RAISE_THRESHOLD_HITS and not self._raised:
            if (
                self._same_identity(identity)
                and self._backend.foreground_window() == identity.hwnd
                and not (self._backend.window_ex_style(identity.hwnd) & _WS_EX_TOPMOST)
            ):
                self._backend.set_window_topmost(identity.hwnd, True)
                self._raised = True
                self._log("taskbar_raised", gamePid=identity.pid)
        elif self._hits == _GIVE_UP_LOG_HITS:
            self._log("taskbar_still_covered", gamePid=identity.pid)


class _SessionGuardLock:
    """同一子会话只运行一个活跃的任务栏守卫，前任退出后继任自动接管。"""

    def __init__(self, session_id: int) -> None:
        from ctypes import wintypes as W

        from .native import bind, kernel32

        create_mutex = bind(
            kernel32, "CreateMutexW", W.HANDLE, W.LPVOID, W.BOOL, W.LPCWSTR
        )
        self._wait = bind(kernel32, "WaitForSingleObject", W.DWORD, W.HANDLE, W.DWORD)
        self._release = bind(kernel32, "ReleaseMutex", W.BOOL, W.HANDLE)
        self._close = bind(kernel32, "CloseHandle", W.BOOL, W.HANDLE)
        self._handle = create_mutex(
            None, False, f"Local\\AUTO-MAS-TaskbarGuard-Session-{session_id}"
        )
        self._held = False

    def try_acquire(self) -> bool:
        if self._held:
            return True
        if not self._handle:
            return True
        result = int(self._wait(self._handle, 0))
        if result in (0, 0x80):  # WAIT_OBJECT_0 / WAIT_ABANDONED
            self._held = True
            return True
        return False

    def close(self) -> None:
        if self._handle:
            if self._held:
                with suppress(Exception):
                    self._release(self._handle)
                self._held = False
            with suppress(Exception):
                self._close(self._handle)
            self._handle = None


def _current_process_session_id() -> int:
    from .native import process_session

    return int(process_session(os.getpid()))


def _active_console_session_id() -> int:
    from ctypes import wintypes as W

    from .native import bind, kernel32

    fn = bind(kernel32, "WTSGetActiveConsoleSessionId", W.DWORD)
    return int(fn())


def watch(
    stop: threading.Event,
    log: Callable[..., None],
    *,
    interval: float = _POLL_INTERVAL_SECONDS,
) -> None:
    if os.name != "nt":
        return
    try:
        session_id = _current_process_session_id()
        if session_id <= 0 or session_id == _active_console_session_id():
            return

        session_lock = _SessionGuardLock(session_id)
        try:
            while not session_lock.try_acquire():
                if stop.wait(interval):
                    return
            backend = _Win32Backend(session_id)
            guard = FullscreenTaskbarGuard(backend, log)
            log("taskbar_watch_started", sessionId=session_id)
            logged_errors: set[str] = set()
            try:
                while not stop.wait(interval):
                    try:
                        guard.tick()
                    except Exception as exc:  # noqa: BLE001 - 诊断与兜底逻辑不得影响业务执行器
                        error_name = type(exc).__name__
                        if error_name not in logged_errors:
                            log("taskbar_check_error", **_format_error(exc))
                            logged_errors.add(error_name)
            finally:
                try:
                    while not guard.release():
                        time.sleep(_RELEASE_RETRY_DELAY_SECONDS)
                finally:
                    backend.close()
                log("taskbar_watch_stopped", sessionId=session_id)
        finally:
            session_lock.close()
    except Exception as exc:  # noqa: BLE001 - 守卫启动失败不得影响业务执行器
        log("taskbar_watch_error", **_format_error(exc))


@contextmanager
def monitor(
    enabled: bool,
    log: Callable[..., None] | None,
) -> Iterator[None]:
    thread: threading.Thread | None = None
    stop = threading.Event()
    if enabled and os.name == "nt":
        with suppress(Exception):
            thread = threading.Thread(
                target=watch,
                args=(stop, log or (lambda *args, **kwargs: None)),
                name="desktop-taskbar-guard",
                daemon=True,
            )
            thread.start()
    try:
        yield
    finally:
        stop.set()
        if thread is not None and thread.is_alive():
            thread.join(1.0)
