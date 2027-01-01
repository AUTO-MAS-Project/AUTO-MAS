"""定时唤醒对账失败后，冷却期间不能报告恢复。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core import Config, Notify, timer
from app.models.config.setting import GlobalConfig


@pytest.mark.asyncio
async def test_wakeup_cooldown_does_not_report_recovery(
    monkeypatch, isolated_app_paths
):
    settings = GlobalConfig.build(payload={"Start": {"IfScheduledWakeUp": True}})
    await settings.activate()
    monkeypatch.setattr(Config, "setting", settings)
    monkeypatch.setattr(Config, "flush", AsyncMock())
    monkeypatch.setattr(
        timer._utils_environment, "is_development_environment", lambda: False
    )
    monkeypatch.setattr(timer.startup, "supported", True)
    sync = AsyncMock(side_effect=[RuntimeError(), RuntimeError(), None])
    monkeypatch.setattr(timer.startup, "sync_wakeup", sync)
    notice = AsyncMock()
    monkeypatch.setattr(Notify, "push_system_notice", notice)
    monkeypatch.setattr(timer, "monotonic_time", SimpleNamespace(monotonic=lambda: now))

    clock = timer._MainTimer()
    messages = []
    sink = timer.logger.add(lambda event: messages.append(event.record["message"]))
    try:
        for now in (0, 1, 30, 59, 60, 61):
            await clock._run_loop_step("定时唤醒同步", clock.sync_scheduled_wakeup)
        assert sync.await_count == 2
        assert messages.count("定时唤醒同步已恢复正常") == 0
        assert sum(line.startswith("定时唤醒同步异常") for line in messages) == 1
        notice.assert_awaited_once()

        for now in (120, 121):
            await clock._run_loop_step("定时唤醒同步", clock.sync_scheduled_wakeup)
        assert sync.await_count == 3
        assert messages.count("定时唤醒同步已恢复正常") == 1
    finally:
        timer.logger.remove(sink)
