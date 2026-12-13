"""启动静音只恢复自己记录的原状态，全部任务结束后才解除。"""

from types import SimpleNamespace

import pytest

import app.utils as utils
from app.core.startup_mute import _StartupMute


class FakeSystemAudio:
    def __init__(self, previous: bool) -> None:
        self.previous = previous
        self.restored: list[bool] = []

    async def mute_system_once(self) -> bool:
        return self.previous

    async def restore_system(self, previous: bool) -> bool:
        self.restored.append(previous)
        return True


@pytest.mark.asyncio
async def test_restore_keeps_originally_muted_device_muted(monkeypatch):
    fake = FakeSystemAudio(previous=True)
    monkeypatch.setattr(utils, "audio", fake, raising=False)
    manager = _StartupMute()

    await manager.mute()
    assert manager._muted is True

    await manager._on_task_ended(SimpleNamespace(idle=True), task=object())

    assert fake.restored == [True]
    assert manager._muted is False


@pytest.mark.asyncio
async def test_restore_keeps_originally_unmuted_device_unmuted(monkeypatch):
    fake = FakeSystemAudio(previous=False)
    monkeypatch.setattr(utils, "audio", fake, raising=False)
    manager = _StartupMute()

    await manager.mute()
    await manager.restore()

    assert fake.restored == [False]
    assert manager._muted is False


@pytest.mark.asyncio
async def test_non_idle_task_end_does_not_restore(monkeypatch):
    fake = FakeSystemAudio(previous=False)
    monkeypatch.setattr(utils, "audio", fake, raising=False)
    manager = _StartupMute()
    await manager.mute()

    await manager._on_task_ended(SimpleNamespace(idle=False), task=object())

    assert fake.restored == []
    assert manager._muted is True
