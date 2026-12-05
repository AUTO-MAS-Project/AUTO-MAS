"""插件接管虚拟显示器守卫时的设置来源。"""

from types import SimpleNamespace

import pytest

from app.core import desktop_guard


@pytest.mark.asyncio
async def test_plugin_settings_are_read_live_and_survive_host_start(monkeypatch):
    # 不起巡检循环，只看设置来源怎么切换。
    monkeypatch.setattr(desktop_guard, "IS_WINDOWS", False)
    monkeypatch.setattr(
        desktop_guard,
        "Config",
        SimpleNamespace(
            setting=SimpleNamespace(
                Display=SimpleNamespace(
                    IfEnableVirtualDisplay=True, VirtualDisplayMode="1920x1080@60"
                )
            )
        ),
    )
    guard = desktop_guard._DesktopGuard()
    assert guard._current_settings() == (True, "1920x1080@60")

    plugin = {"enabled": False, "mode": "1920x1080@30"}
    await guard.start(settings=lambda: (plugin["enabled"], plugin["mode"]))
    # 宿主启动阶段随后再调一次 start()，不能把插件的设置来源冲掉。
    await guard.start()
    assert guard._current_settings() == (False, "1920x1080@30")

    plugin["enabled"] = True
    assert guard._current_settings() == (True, "1920x1080@30")
