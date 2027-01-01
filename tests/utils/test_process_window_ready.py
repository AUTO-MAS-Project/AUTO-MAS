"""等游戏窗口就绪：窗口可见但客户区还是 0×0 时不能放行。

回归的是真实故障：游戏拉起后主窗口已经可见，引擎仍在初始化，客户区还是 0×0，
此时脚本截图拿到空图、识别全失败却仍被记成成功。等待必须等客户区有面积。
"""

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
async def test_open_process_and_protocol_forward_target_timeout(monkeypatch, tmp_path):
    """open_process 与 open_protocol 将 target_timeout 透传给 search_process。"""

    recorded: list[float] = []
    pm = manager.ProcessManager()

    async def fake_create_subprocess(*args, **kwargs):
        return Mock(pid=100, returncode=0)

    async def fake_open_protocol(url: str):
        return None

    async def fake_search_process(target, timeout_seconds=60.0, **kwargs):
        recorded.append(timeout_seconds)

    monkeypatch.setattr(manager, "create_subprocess", fake_create_subprocess)
    monkeypatch.setattr(
        manager.process_platform.platform_process, "open_protocol", fake_open_protocol
    )
    monkeypatch.setattr(pm, "search_process", fake_search_process)

    launcher = tmp_path / "launcher.exe"
    launcher.touch()
    target = manager.ProcessInfo(exe=str(tmp_path / "game.exe"))

    await pm.open_process(launcher, target_process=target, target_timeout=180.0)
    await pm.open_protocol("game://start", target, target_timeout=150.0)

    assert recorded == [180.0, 150.0]
