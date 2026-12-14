"""启动静音：按端点还原、全部任务结束后才解除、失败与强杀都能兜住。"""

import asyncio
from types import SimpleNamespace

import pytest

import app.core.startup_mute as startup_mute
import app.utils as utils
from app.core.startup_mute import _StartupMute
from app.utils.contracts.audio import SystemMuteState


class FakeSystemAudio:
    """按端点记录状态的系统音频替身，能模拟换设备、恢复失败和在途调用。"""

    def __init__(self, *, endpoint_id: str = "endpoint-a", muted: bool = False) -> None:
        self.endpoint_id = endpoint_id
        self.muted = muted
        self.restore_ok = True
        self.gate: asyncio.Event | None = None
        self.restored: list[SystemMuteState] = []
        self.mute_calls = 0

    async def mute_system_once(self) -> SystemMuteState | None:
        self.mute_calls += 1
        if self.gate is not None:
            await self.gate.wait()
        state = SystemMuteState(endpoint_id=self.endpoint_id, muted=self.muted)
        self.muted = True
        return state

    async def restore_system(self, state: SystemMuteState) -> bool:
        if not self.restore_ok:
            return False
        self.restored.append(state)
        self.muted = state.muted
        return True


@pytest.fixture
def fake_audio(monkeypatch) -> FakeSystemAudio:
    fake = FakeSystemAudio()
    monkeypatch.setattr(utils, "audio", fake, raising=False)
    return fake


@pytest.fixture
def manager(monkeypatch, tmp_path) -> _StartupMute:
    monkeypatch.setattr(
        startup_mute, "_state_path", lambda: tmp_path / "startup-mute.json"
    )
    instance = _StartupMute()
    yield instance
    instance.close()


@pytest.fixture
def config(monkeypatch):
    """替身配置：只实现启动静音需要读取的那一个字段。"""

    def apply(*, mute_on_start: bool) -> None:
        fake = SimpleNamespace(
            setting=SimpleNamespace(Start=SimpleNamespace(IfMuteOnStart=mute_on_start))
        )
        monkeypatch.setattr("app.core.Config", fake, raising=False)

    return apply


@pytest.mark.asyncio
async def test_restore_keeps_originally_muted_device_muted(manager, fake_audio):
    fake_audio.muted = True

    await manager.mute()
    await manager._on_task_ended(SimpleNamespace(idle=True), task=object())

    assert fake_audio.restored == [SystemMuteState("endpoint-a", True)]
    assert manager._state is None


@pytest.mark.asyncio
async def test_restore_keeps_originally_unmuted_device_unmuted(manager, fake_audio):
    await manager.mute()

    await manager.restore()

    assert fake_audio.restored == [SystemMuteState("endpoint-a", False)]
    assert manager._state is None


@pytest.mark.asyncio
async def test_restore_targets_recorded_endpoint_after_device_switch(
    manager, fake_audio
):
    await manager.mute()
    # 任务期间用户把默认输出切到了耳机。
    fake_audio.endpoint_id = "endpoint-headset"

    await manager.restore()

    assert fake_audio.restored == [SystemMuteState("endpoint-a", False)]


@pytest.mark.asyncio
async def test_task_end_with_running_task_does_not_restore(manager, fake_audio):
    await manager.mute()

    await manager._on_task_ended(SimpleNamespace(idle=False), task=object())

    assert fake_audio.restored == []
    assert manager._state is not None


@pytest.mark.asyncio
async def test_stop_all_completion_restores_after_barrier(manager, fake_audio):
    await manager.mute()
    # 停止全部期间发出的结束信号被判为不空闲，静音保持。
    await manager._on_task_ended(SimpleNamespace(idle=False), task=object())
    assert fake_audio.restored == []

    await manager._on_all_stopped(SimpleNamespace(idle=True))

    assert fake_audio.restored == [SystemMuteState("endpoint-a", False)]


@pytest.mark.asyncio
async def test_restore_failure_keeps_record_for_retry(manager, fake_audio):
    fake_audio.restore_ok = False
    await manager.mute()

    await manager.restore()

    assert fake_audio.restored == []
    assert manager._state == SystemMuteState("endpoint-a", False)

    fake_audio.restore_ok = True
    await manager.restore()

    assert fake_audio.restored == [SystemMuteState("endpoint-a", False)]
    assert manager._state is None


@pytest.mark.asyncio
async def test_mute_records_state_and_recovers_after_forced_exit(manager, fake_audio):
    await manager.mute()
    path = startup_mute._state_path()
    assert path is not None and path.exists()

    restarted = _StartupMute()
    try:
        await restarted.recover()
    finally:
        restarted.close()

    assert fake_audio.restored == [SystemMuteState("endpoint-a", False)]
    assert not path.exists()


@pytest.mark.asyncio
async def test_apply_recovers_leftover_before_muting_again(
    manager, fake_audio, config, tmp_path
):
    leftover = SystemMuteState("endpoint-a", True)
    startup_mute._write_state(tmp_path / "startup-mute.json", leftover)
    config(mute_on_start=True)

    await manager.apply()

    assert fake_audio.restored == [leftover]
    assert fake_audio.mute_calls == 1
    assert fake_audio.muted is True


@pytest.mark.asyncio
async def test_cancelled_mute_is_settled_before_restore(manager, fake_audio):
    fake_audio.gate = asyncio.Event()
    task = asyncio.create_task(manager.mute())
    await asyncio.sleep(0)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    fake_audio.gate.set()

    await manager.restore()

    assert fake_audio.restored == [SystemMuteState("endpoint-a", False)]


@pytest.mark.asyncio
async def test_unsupported_platform_does_not_raise(manager, monkeypatch):
    class UnsupportedAudio:
        async def mute_system_once(self):
            raise RuntimeError("audio")

    monkeypatch.setattr(utils, "audio", UnsupportedAudio(), raising=False)

    await manager.mute()

    assert manager._state is None
