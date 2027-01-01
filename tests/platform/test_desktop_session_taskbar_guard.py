"""桌面分身全屏窗口任务栏遮挡守卫的边界与恢复回归测试。"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from unittest.mock import Mock

import pytest

from app.execution_session.child_session import taskbar_guard as tg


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
    shell: Mock = field(default_factory=Mock)
    topmost_calls: list[tuple[int, bool]] = field(default_factory=list)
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
        if topmost:
            self.windows[hwnd].ex_style |= tg._WS_EX_TOPMOST
        else:
            self.windows[hwnd].ex_style &= ~tg._WS_EX_TOPMOST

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
    guard = tg.FullscreenTaskbarGuard(backend, Mock())

    _tick(guard, 5)
    assert backend.topmost_calls == [(1, True)]

    backend.foreground = 4
    _tick(guard, 3)

    assert backend.topmost_calls == [(1, True), (1, False)]
    assert backend.shell.MarkFullscreenWindow.call_args_list[-1].args == (1, False)
    assert backend.foreground == 4


def test_manual_switch_to_launcher_keeps_focus_after_user_becomes_idle() -> None:
    backend = _make_backend()
    guard = tg.FullscreenTaskbarGuard(backend, Mock())
    _tick(guard, 5)
    backend.foreground = 3
    _tick(guard, 4)

    assert backend.foreground == 3
    assert not backend.windows[1].ex_style & tg._WS_EX_TOPMOST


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

    backend.raise_on_topmost_restore = True
    guard.release()
    assert backend.windows[1].ex_style & tg._WS_EX_TOPMOST

    # 清理期间同一 HWND 和 PID 被新进程复用，不得撤销新窗口自己的置顶。
    backend.raise_on_topmost_restore = False
    backend.windows[1].create_time = 999.0
    guard.release()
    assert backend.topmost_calls == [(1, True), (1, False)]
    assert backend.windows[1].ex_style & tg._WS_EX_TOPMOST


def test_switch_to_another_fullscreen_retries_topmost_restore() -> None:
    backend = _make_backend()
    backend.raise_on_topmost_restore = True
    backend.windows[5] = _FakeWindow(hwnd=5, pid=500)
    events: list[str] = []
    guard = tg.FullscreenTaskbarGuard(backend, lambda event, **_: events.append(event))

    _tick(guard, 5)
    backend.foreground = 5
    guard.tick()

    assert backend.shell.MarkFullscreenWindow.call_args_list[-1].args == (1, False)
    assert "taskbar_release_error" in events
    assert "taskbar_unmarked" in events
    assert backend.windows[1].ex_style & tg._WS_EX_TOPMOST

    backend.raise_on_topmost_restore = False
    _tick(guard, 2)

    assert not backend.windows[1].ex_style & tg._WS_EX_TOPMOST
    assert backend.shell.MarkFullscreenWindow.call_args_list[-1].args == (5, True)


def test_release_retries_only_the_failed_fullscreen_unmark() -> None:
    backend = _make_backend()
    backend.shell.MarkFullscreenWindow.side_effect = [
        None,
        OSError("Explorer is temporarily unavailable"),
        None,
    ]
    guard = tg.FullscreenTaskbarGuard(backend, Mock())
    _tick(guard, 5)

    guard.release()
    guard.release()

    assert backend.topmost_calls == [(1, True), (1, False)]
    assert [
        call.args for call in backend.shell.MarkFullscreenWindow.call_args_list
    ] == [
        (1, True),
        (1, False),
        (1, False),
    ]


def test_persistent_restore_failure_stops_retrying() -> None:
    backend = _make_backend()
    backend.raise_on_topmost_restore = True
    log = Mock()
    guard = tg.FullscreenTaskbarGuard(backend, log)
    _tick(guard, 5)

    backend.foreground = 3
    _tick(guard, 10)

    assert backend.topmost_calls == [(1, True), (1, False), (1, False), (1, False)]
    log.assert_called_with(
        "taskbar_release_exhausted",
        gamePid=100,
        topmostPending=True,
        fullscreenMarkPending=False,
    )


def test_monitor_disabled_and_watch_skips_console_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called = Mock()
    monkeypatch.setattr(tg, "watch", called)
    with tg.monitor(False, None):
        pass
    called.assert_not_called()

    monkeypatch.setattr(tg.os, "name", "nt")
    monkeypatch.setattr(tg, "_current_process_session_id", lambda: 1)
    monkeypatch.setattr(tg, "_active_console_session_id", lambda: 1)
    lock_ctor = Mock()
    monkeypatch.setattr(tg, "_SessionGuardLock", lock_ctor)
    tg.watch(threading.Event(), Mock(), interval=0.01)
    lock_ctor.assert_not_called()


def test_watch_waits_for_lock_and_retries_restore_before_handoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tg.os, "name", "nt")
    monkeypatch.setattr(tg, "_current_process_session_id", lambda: 4)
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
            assert not fake_backend.windows[1].ex_style & tg._WS_EX_TOPMOST
            assert fake_backend.closed
            closed = True

    fake_backend = _make_backend()
    fake_backend.raise_on_topmost_restore = True
    stop = threading.Event()
    events: list[str] = []

    def _log(event: str, **_: object) -> None:
        events.append(event)
        if event == "taskbar_raised":
            stop.set()
        if event == "taskbar_release_error":
            fake_backend.raise_on_topmost_restore = False

    monkeypatch.setattr(tg, "_SessionGuardLock", _FakeLock)
    monkeypatch.setattr(tg, "_Win32Backend", lambda _sid: fake_backend)

    tg.watch(stop, _log, interval=0.005)
    assert attempts == 2
    assert events[0] == "taskbar_watch_started"
    assert events[-1] == "taskbar_watch_stopped"
    assert fake_backend.topmost_calls == [(1, True), (1, False), (1, False)]
    assert fake_backend.closed
    assert closed
