"""正式版没有桌面分身，但主桌面的游戏探测同样须排除工具窗。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.utils.common.process import manager


@pytest.mark.parametrize(("main_window", "expected"), [(None, False), (10, True)])
def test_running_game_requires_visible_main_window(monkeypatch, main_window, expected):
    visible = Mock(return_value=True)
    monkeypatch.setattr(manager.window, "is_visible", visible)
    monkeypatch.setattr(
        manager.psutil,
        "process_iter",
        lambda _: [SimpleNamespace(pid=1, info={"name": "game.exe"})],
    )
    monkeypatch.setattr(manager, "get_window_handles", lambda _: [20])
    monkeypatch.setattr(manager, "get_main_window_handle", lambda _: main_window)

    assert manager.is_process_running("game.exe") is expected
    if main_window is None:
        visible.assert_not_called()
    else:
        visible.assert_called_once_with(main_window)
