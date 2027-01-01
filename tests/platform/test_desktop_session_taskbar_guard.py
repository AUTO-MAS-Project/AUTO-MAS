"""桌面分身全屏窗口任务栏遮挡守卫的边界与恢复回归测试。"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.execution_session.child_session import taskbar_guard as tg
from app.utils.common.process.scope import TaskProcessScope


@dataclass
class _FakeWindow:
    hwnd: int
    pid: int
    create_time: float = 100.0
    image: str = "Game.exe"
    class_name: str = "UnityWndClass"
    session_id: int = 4
    visible: bool = True
    iconic: bool = False
    client_rect: tuple[int, int, int, int] = (0, 0, 1920, 1080)
    window_rect: tuple[int, int, int, int] = (0, 0, 1920, 1080)
    monitor: int = 1
    monitor_rect: tuple[int, int, int, int] = (0, 0, 1920, 1080)
    ex_style: int = 0


@dataclass
class _FakeBackend:
    session: int = 4
    windows: dict[int, _FakeWindow] = field(default_factory=dict)
    taskbars: list[int] = field(default_factory=lambda: [2])
    foreground: int = 1
    point_hits: dict[tuple[int, int], int] = field(default_factory=dict)
    default_hit: int = 2
    children: set[tuple[int, int]] = field(default_factory=set)
    idle_ms: int | None = 5000
    shell: Mock = field(default_factory=Mock)
    topmost_calls: list[tuple[int, bool]] = field(default_factory=list)
    foreground_calls: list[int] = field(default_factory=list)
    raise_on_topmost_restore: bool = False
    closed: bool = False

    def own_session(self) -> int:
        return self.session

    def window_session(self, pid: int) -> int | None:
        for win in self.windows.values():
            if win.pid == pid:
                return win.session_id
        return None

    def is_window(self, hwnd: int) -> bool:
        return hwnd in self.windows

    def is_window_visible(self, hwnd: int) -> bool:
        return hwnd in self.windows and self.windows[hwnd].visible

    def is_iconic(self, hwnd: int) -> bool:
        return hwnd in self.windows and self.windows[hwnd].iconic

    def class_name(self, hwnd: int) -> str:
        return self.windows[hwnd].class_name if hwnd in self.windows else ""

    def window_pid(self, hwnd: int) -> int:
        return self.windows[hwnd].pid if hwnd in self.windows else 0

    def process_name(self, pid: int) -> str | None:
        for win in self.windows.values():
            if win.pid == pid:
                return win.image
        return None

    def process_create_time(self, pid: int) -> float | None:
        for win in self.windows.values():
            if win.pid == pid:
                return win.create_time
        return None

    def client_screen_rect(self, hwnd: int) -> tuple[int, int, int, int] | None:
        return self.windows[hwnd].client_rect if hwnd in self.windows else None

    def window_rect(self, hwnd: int) -> tuple[int, int, int, int] | None:
        return self.windows[hwnd].window_rect if hwnd in self.windows else None

    def monitor_for_window(
        self, hwnd: int
    ) -> tuple[int, tuple[int, int, int, int]] | None:
        if hwnd not in self.windows:
            return None
        win = self.windows[hwnd]
        return win.monitor, win.monitor_rect

    def foreground_window(self) -> int:
        return self.foreground

    def enum_windows(self) -> list[int]:
        return list(self.windows.keys())

    def find_taskbars(self) -> list[int]:
        return list(self.taskbars)

    def window_from_point(self, point: tuple[int, int]) -> int:
        return self.point_hits.get(point, self.default_hit)

    def is_child(self, parent: int, child: int) -> bool:
        return (parent, child) in self.children

    def window_ex_style(self, hwnd: int) -> int:
        return self.windows[hwnd].ex_style if hwnd in self.windows else 0

    def set_window_topmost(self, hwnd: int, topmost: bool) -> None:
        self.topmost_calls.append((hwnd, topmost))
        if not topmost and self.raise_on_topmost_restore:
            raise OSError(0, "SetWindowPos", None, 5)

    def set_foreground_window(self, hwnd: int) -> None:
        self.foreground_calls.append(hwnd)
        self.foreground = hwnd

    def user_idle_ms(self) -> int | None:
        return self.idle_ms

    def create_taskbar_api(self) -> Mock:
        return self.shell

    def close(self) -> None:
        self.closed = True


def _make_backend() -> _FakeBackend:
    return _FakeBackend(
        windows={
            1: _FakeWindow(hwnd=1, pid=100, create_time=10.0, image="Game.exe"),
            2: _FakeWindow(
                hwnd=2,
                pid=200,
                create_time=1.0,
                image="explorer.exe",
                class_name="Shell_TrayWnd",
                client_rect=(0, 1040, 1920, 1080),
                window_rect=(0, 1040, 1920, 1080),
            ),
            3: _FakeWindow(
                hwnd=3,
                pid=300,
                create_time=20.0,
                image="Script.exe",
                class_name="AppWindow",
                client_rect=(100, 100, 1100, 800),
                window_rect=(100, 100, 1100, 800),
            ),
            4: _FakeWindow(
                hwnd=4,
                pid=400,
                create_time=30.0,
                image="notepad.exe",
                class_name="Notepad",
                client_rect=(200, 200, 1000, 700),
                window_rect=(200, 200, 1000, 700),
            ),
        },
        taskbars=[2],
        foreground=1,
        default_hit=2,
    )


def _tick(guard: tg.FullscreenTaskbarGuard, count: int) -> None:
    for _ in range(count):
        guard.tick()


def test_marks_fullscreen_on_second_hit_and_unmarks_on_release() -> None:
    backend = _make_backend()
    events: list[tuple[str, dict[str, object]]] = []
    guard = tg.FullscreenTaskbarGuard(
        backend, lambda event, **fields: events.append((event, fields))
    )

    guard.tick()
    backend.shell.MarkFullscreenWindow.assert_not_called()

    guard.tick()
    backend.shell.MarkFullscreenWindow.assert_called_once_with(1, True)

    # 标记生效后任务栏退到底层，不再升级为临时置顶。
    backend.default_hit = 1
    _tick(guard, 6)
    assert backend.topmost_calls == []

    guard.release()
    assert backend.shell.MarkFullscreenWindow.call_args_list[-1].args == (1, False)
    assert any(name == "taskbar_unmarked" for name, _ in events)


def test_no_action_when_unobstructed_or_transient_single_hit() -> None:
    backend = _make_backend()
    guard = tg.FullscreenTaskbarGuard(backend, Mock())

    guard.tick()
    backend.default_hit = 1
    _tick(guard, 5)

    backend.shell.MarkFullscreenWindow.assert_not_called()
    assert backend.topmost_calls == []


def test_escalates_to_temporary_topmost_and_caps_logging() -> None:
    backend = _make_backend()
    events: list[str] = []
    guard = tg.FullscreenTaskbarGuard(backend, lambda event, **_: events.append(event))

    _tick(guard, 10)
    assert backend.shell.MarkFullscreenWindow.call_count == 1
    assert backend.topmost_calls == [(1, True)]
    assert events.count("taskbar_still_covered") == 1

    guard.release()
    assert backend.topmost_calls == [(1, True), (1, False)]
    assert backend.shell.MarkFullscreenWindow.call_args_list[-1].args == (1, False)


def test_preserves_preexisting_topmost_window() -> None:
    backend = _make_backend()
    backend.windows[1].ex_style = tg._WS_EX_TOPMOST
    guard = tg.FullscreenTaskbarGuard(backend, Mock())

    _tick(guard, 6)
    guard.release()

    assert backend.topmost_calls == []
    assert backend.shell.MarkFullscreenWindow.call_args_list[0].args == (1, True)
    assert backend.shell.MarkFullscreenWindow.call_args_list[-1].args == (1, False)


def test_focus_loss_to_unrelated_app_restores_without_stealing_focus() -> None:
    backend = _make_backend()
    guard = tg.FullscreenTaskbarGuard(backend, Mock(), owned_pids=lambda: {300})

    _tick(guard, 5)
    assert backend.topmost_calls == [(1, True)]

    backend.foreground = 4
    _tick(guard, 3)

    assert backend.topmost_calls == [(1, True), (1, False)]
    assert backend.shell.MarkFullscreenWindow.call_args_list[-1].args == (1, False)
    assert backend.foreground_calls == []


def test_recovers_focus_once_from_owned_process_only_when_user_idle() -> None:
    backend = _make_backend()
    backend.foreground = 3
    backend.idle_ms = 500
    guard = tg.FullscreenTaskbarGuard(backend, Mock(), owned_pids=lambda: {300})

    # 用户刚操作过，不抢焦点。
    _tick(guard, 3)
    assert backend.foreground_calls == []

    # 用户空闲后，仅从本任务派生进程尝试恢复一次焦点。
    backend.idle_ms = 3000
    guard.tick()
    assert backend.foreground_calls == [1]

    # 若脚本窗口再次抢走焦点，同一 (game, fg) 组合不再重复抢夺。
    backend.foreground = 3
    _tick(guard, 3)
    assert backend.foreground_calls == [1]


def test_skips_windowed_shell_and_cross_monitor_taskbar() -> None:
    backend = _make_backend()
    backend.windows[1].client_rect = (0, 0, 1280, 720)
    guard = tg.FullscreenTaskbarGuard(backend, Mock())
    _tick(guard, 6)
    backend.shell.MarkFullscreenWindow.assert_not_called()
    assert backend.topmost_calls == []

    # 全屏窗口位于副屏，主屏任务栏不构成遮挡。
    backend.windows[1].client_rect = (1920, 0, 3840, 1080)
    backend.windows[1].monitor = 2
    backend.windows[1].monitor_rect = (1920, 0, 3840, 1080)
    _tick(guard, 6)
    backend.shell.MarkFullscreenWindow.assert_not_called()

    # 副屏存在可见竖向任务栏且命中子控件时触发恢复。
    backend.windows[20] = _FakeWindow(
        hwnd=20,
        pid=200,
        create_time=1.0,
        image="explorer.exe",
        class_name="Shell_SecondaryTrayWnd",
        client_rect=(3780, 0, 3840, 1080),
        window_rect=(3780, 0, 3840, 1080),
        monitor=2,
        monitor_rect=(1920, 0, 3840, 1080),
    )
    backend.taskbars = [2, 20]
    backend.default_hit = 21
    backend.children.add((20, 21))
    _tick(guard, 2)
    backend.shell.MarkFullscreenWindow.assert_called_once_with(1, True)


def test_skips_restore_when_pid_or_create_time_reused() -> None:
    backend = _make_backend()
    guard = tg.FullscreenTaskbarGuard(backend, Mock())

    _tick(guard, 5)
    assert backend.topmost_calls == [(1, True)]

    # 同一 HWND 与 PID 被新进程复用（create_time 改变）时，不得误操作新窗口。
    backend.windows[1].create_time = 999.0
    guard.release()
    assert backend.topmost_calls == [(1, True)]
    assert backend.shell.MarkFullscreenWindow.call_count == 1


def test_release_unmarks_even_if_topmost_restore_fails() -> None:
    backend = _make_backend()
    backend.raise_on_topmost_restore = True
    events: list[str] = []
    guard = tg.FullscreenTaskbarGuard(backend, lambda event, **_: events.append(event))

    _tick(guard, 5)
    guard.release()

    assert backend.shell.MarkFullscreenWindow.call_args_list[-1].args == (1, False)
    assert "taskbar_release_error" in events
    assert "taskbar_unmarked" in events


def test_monitor_disabled_and_watch_skips_console_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called = Mock()
    monkeypatch.setattr(tg, "watch", called)
    with tg.monitor(False, None):
        pass
    called.assert_not_called()

    monkeypatch.setattr(tg.os, "name", "nt")
    import app.execution_session.child_session.native as native_mod

    monkeypatch.setattr(native_mod, "process_session", lambda _pid: 1)
    monkeypatch.setattr(tg, "_active_console_session_id", lambda: 1)
    lock_ctor = Mock()
    monkeypatch.setattr(tg, "_SessionGuardLock", lock_ctor)
    tg.watch(threading.Event(), Mock(), interval=0.01)
    lock_ctor.assert_not_called()


def test_watch_waits_for_session_lock_and_takes_over(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tg.os, "name", "nt")
    import app.execution_session.child_session.native as native_mod

    monkeypatch.setattr(native_mod, "process_session", lambda _pid: 4)
    monkeypatch.setattr(tg, "_active_console_session_id", lambda: 1)

    attempts = 0
    closed = False

    class _FakeLock:
        def __init__(self, session_id: int) -> None:
            assert session_id == 4

        def try_acquire(self) -> bool:
            nonlocal attempts
            attempts += 1
            return attempts >= 2

        def close(self) -> None:
            nonlocal closed
            closed = True

    fake_backend = _make_backend()
    stop = threading.Event()
    events: list[str] = []

    def _log(event: str, **_: object) -> None:
        events.append(event)
        if event == "taskbar_watch_started":
            stop.set()

    monkeypatch.setattr(tg, "_SessionGuardLock", _FakeLock)
    monkeypatch.setattr(tg, "_Win32Backend", lambda _sid: fake_backend)

    tg.watch(stop, _log, interval=0.005)
    assert attempts == 2
    assert events == ["taskbar_watch_started", "taskbar_watch_stopped"]
    assert fake_backend.closed
    assert closed


def test_task_process_scope_tracked_pids() -> None:
    scope = TaskProcessScope()
    scope._job = SimpleNamespace(process_ids=lambda: {101, 102})
    scope._processes[1] = (SimpleNamespace(pid=103), None)
    assert scope.tracked_pids() == {101, 102, 103}

    scope.closed = True
    assert scope.tracked_pids() == set()
