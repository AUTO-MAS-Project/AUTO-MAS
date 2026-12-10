"""等游戏窗口就绪：窗口可见但客户区还是 0×0 时不能放行。

回归的是真实故障：游戏拉起后主窗口已经可见，引擎仍在初始化，客户区还是 0×0，
此时脚本截图拿到空图、识别全失败却仍被记成成功。等待必须等客户区有面积。
"""

import asyncio
from unittest.mock import Mock

import pytest

from app.utils.common.process import manager


class _FakeWindow:
    """按调用次序返回客户区尺寸的窗口替身。"""

    def __init__(self, sizes: list[tuple[int, int]], *, visible: bool = True) -> None:
        self.sizes = sizes
        self.visible = visible
        self.calls = 0

    def is_visible(self, hwnd: int) -> bool:
        return self.visible

    def get_client_size(self, hwnd: int) -> tuple[int, int]:
        index = min(self.calls, len(self.sizes) - 1)
        self.calls += 1
        return self.sizes[index]


def _prepare(monkeypatch: pytest.MonkeyPatch, fake: _FakeWindow, hwnd: int) -> None:
    monkeypatch.setattr(manager, "IS_WINDOWS", True)
    monkeypatch.setattr(manager, "window", fake)
    monkeypatch.setattr(manager, "get_main_window_handle", lambda pid: hwnd)


def test_visible_tool_window_does_not_count_as_running_game(monkeypatch):
    """同名进程只有工具窗时不能跳过游戏启动，实际主窗口可见后才可复用。"""
    win32gui = pytest.importorskip("win32gui")
    win32con = pytest.importorskip("win32con")
    from app.utils.windows import window

    proc = Mock(pid=73)
    proc.info = {"name": "Game.exe"}
    proc.as_dict.return_value = proc.info
    monkeypatch.setattr(manager.psutil, "process_iter", lambda *args: [proc])
    monkeypatch.setattr(manager, "process_in_scope", lambda pid: True)
    monkeypatch.setattr(window, "get_window_handles", lambda pid: [42])
    monkeypatch.setattr(win32gui, "IsWindow", lambda hwnd: True)
    monkeypatch.setattr(win32gui, "GetParent", lambda hwnd: 0)
    monkeypatch.setattr(win32gui, "GetWindow", lambda hwnd, command: 0)
    monkeypatch.setattr(win32gui, "IsWindowVisible", lambda hwnd: True)
    monkeypatch.setattr(win32gui, "GetWindowRect", lambda hwnd: (0, 0, 1280, 720))
    monkeypatch.setattr(win32gui, "GetClientRect", lambda hwnd: (0, 0, 1280, 720))
    monkeypatch.setattr(
        win32gui, "GetWindowLong", lambda hwnd, index: win32con.WS_EX_TOOLWINDOW
    )

    assert not manager.is_process_running("Game.exe")

    monkeypatch.setattr(win32gui, "GetWindowLong", lambda hwnd, index: 0)
    assert manager.is_process_running("Game.exe")


@pytest.mark.asyncio
async def test_visible_zero_client_main_window_counts_as_running_but_not_ready(
    monkeypatch,
):
    """主窗口已可见但客户区仍为 0×0 时算已有主窗口、不算截图就绪。"""

    proc = Mock(pid=73)
    proc.info = {"name": "Game.exe"}
    proc.as_dict.return_value = proc.info
    monkeypatch.setattr(manager.psutil, "process_iter", lambda *args: [proc])
    monkeypatch.setattr(manager, "process_in_scope", lambda pid: True)

    hidden = _FakeWindow([(0, 0)], visible=False)
    _prepare(monkeypatch, hidden, hwnd=4242)
    assert not manager.is_process_running("Game.exe")

    initializing = _FakeWindow([(0, 0), (0, 0), (1280, 720)], visible=True)
    _prepare(monkeypatch, initializing, hwnd=4242)
    assert manager.is_process_running("Game.exe")
    assert await manager.has_process_window("Game.exe")
    assert manager._find_ready_window(manager.ProcessInfo(name="Game.exe")) is None

    ready = await manager.wait_process_window_ready(
        manager.ProcessInfo(name="Game.exe"), 2.0, poll_interval=0.01
    )
    assert ready is True
    assert initializing.calls >= 3


@pytest.mark.asyncio
async def test_zero_client_area_is_not_ready(monkeypatch):
    """客户区 0×0 时继续等，画出面积后才放行。"""

    fake = _FakeWindow([(0, 0), (0, 0), (1280, 720)])
    _prepare(monkeypatch, fake, hwnd=4242)

    ready = await manager.wait_process_window_ready(
        manager.ProcessInfo(pid=4242), 2.0, poll_interval=0.01
    )

    assert ready is True
    assert fake.calls >= 3


@pytest.mark.asyncio
async def test_ready_timeout_raises(monkeypatch):
    """客户区一直不出面积时按上限报错，而不是放行。"""

    fake = _FakeWindow([(0, 0)])
    _prepare(monkeypatch, fake, hwnd=4242)

    with pytest.raises(RuntimeError):
        await asyncio.wait_for(
            manager.wait_process_window_ready(
                manager.ProcessInfo(pid=4242), 0.2, poll_interval=0.01
            ),
            timeout=5,
        )


@pytest.mark.asyncio
async def test_missing_identifier_returns_without_waiting(monkeypatch):
    """通用脚本允许不填进程名：没有可等的目标时直接放行。"""

    fake = _FakeWindow([(0, 0)])
    _prepare(monkeypatch, fake, hwnd=4242)

    ready = await manager.wait_process_window_ready(
        manager.ProcessInfo(), timeout_seconds=5.0
    )

    assert ready is False
    assert fake.calls == 0


@pytest.mark.asyncio
async def test_zero_timeout_falls_back_to_default_cap(monkeypatch):
    """启动等待时间填 0 仍然等窗口，用的是兜底上限而不是「不等」。"""

    fake = _FakeWindow([(0, 0)])
    _prepare(monkeypatch, fake, hwnd=4242)
    monkeypatch.setattr(manager, "_WINDOW_READY_FALLBACK_SECONDS", 0.3)

    started = manager.time.monotonic()
    with pytest.raises(RuntimeError):
        await manager.wait_process_window_ready(
            manager.ProcessInfo(pid=4242), 0, poll_interval=0.01
        )
    elapsed = manager.time.monotonic() - started

    assert elapsed >= 0.25
