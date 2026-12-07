"""等游戏窗口就绪：窗口可见但客户区还是 0×0 时不能放行。

回归的是真实故障：游戏拉起后主窗口已经可见，引擎仍在初始化，客户区还是 0×0，
此时脚本截图拿到空图、识别全失败却仍被记成成功。等待必须等客户区有面积。
"""

import pytest

from app.utils.common.process import manager


class _FakeWindow:
    """按调用次序返回客户区尺寸的窗口替身。"""

    def __init__(self, sizes: list[tuple[int, int]]) -> None:
        self.sizes = sizes
        self.calls = 0

    def is_visible(self, hwnd: int) -> bool:
        return True

    def get_client_size(self, hwnd: int) -> tuple[int, int]:
        index = min(self.calls, len(self.sizes) - 1)
        self.calls += 1
        return self.sizes[index]


def _prepare(monkeypatch: pytest.MonkeyPatch, fake: _FakeWindow, hwnd: int) -> None:
    monkeypatch.setattr(manager, "IS_WINDOWS", True)
    monkeypatch.setattr(manager, "window", fake)
    monkeypatch.setattr(manager, "get_main_window_handle", lambda pid: hwnd)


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
