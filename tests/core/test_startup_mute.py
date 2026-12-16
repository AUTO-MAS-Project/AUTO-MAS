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
        self.fail_endpoints: set[str] = set()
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
        if not self.restore_ok or state.endpoint_id in self.fail_endpoints:
            return False
        self.restored.append(state)
        self.muted = state.muted
        return True


@pytest.fixture(autouse=True)
def supported_platform(monkeypatch) -> None:
    """测试跑在各平台，统一按「平台支持端点静音」执行。"""
    monkeypatch.setattr(startup_mute, "_platform_supported", lambda: True)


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
    assert manager._pending == []


@pytest.mark.asyncio
async def test_restore_keeps_originally_unmuted_device_unmuted(manager, fake_audio):
    await manager.mute()

    await manager.restore()

    assert fake_audio.restored == [SystemMuteState("endpoint-a", False)]
    assert manager._pending == []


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
    assert manager._pending == [SystemMuteState("endpoint-a", False)]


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
    assert manager._pending == [SystemMuteState("endpoint-a", False)]

    fake_audio.restore_ok = True
    await manager.restore()

    assert fake_audio.restored == [SystemMuteState("endpoint-a", False)]
    assert manager._pending == []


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
    startup_mute._write_records(tmp_path / "startup-mute.json", [leftover])
    config(mute_on_start=True)

    await manager.apply()

    assert fake_audio.restored == [leftover]
    assert fake_audio.mute_calls == 1
    assert fake_audio.muted is True


@pytest.mark.asyncio
async def test_leftover_value_survives_restore_failure_and_new_mute(
    manager, fake_audio, config, tmp_path
):
    # 上次退出时没能把「原本就是静音」还回去，记录留在盘上。
    orphan = SystemMuteState("endpoint-a", True)
    path = tmp_path / "startup-mute.json"
    startup_mute._write_records(path, [orphan])
    fake_audio.restore_ok = False

    await manager.recover()
    assert manager._pending == [orphan]

    # 恢复失败后又按配置静音了一次：新记录不能把首次静音前的旧值盖掉。
    config(mute_on_start=True)
    fake_audio.muted = False
    await manager.mute()
    assert manager._pending == [orphan]

    fake_audio.restore_ok = True
    await manager.restore()

    assert fake_audio.restored == [orphan]
    assert not path.exists()


@pytest.mark.asyncio
async def test_switch_off_retries_leftover_record_at_exit(
    manager, fake_audio, config, tmp_path
):
    orphan = SystemMuteState("endpoint-a", False)
    startup_mute._write_records(tmp_path / "startup-mute.json", [orphan])
    fake_audio.restore_ok = False
    config(mute_on_start=False)

    await manager.apply()
    assert manager._pending == [orphan]

    # 开关关着，退出流程仍要按内存里的待办再试一次。
    fake_audio.restore_ok = True
    await manager.restore()

    assert fake_audio.restored == [orphan]


def test_legacy_schema_one_record_is_still_read(tmp_path):
    path = tmp_path / "startup-mute.json"
    path.write_text('{"schema": 1, "endpointId": "endpoint-a", "muted": true}')

    assert startup_mute._read_records(path) == [SystemMuteState("endpoint-a", True)]


@pytest.mark.asyncio
async def test_same_endpoint_remute_after_failed_restore(manager, fake_audio, tmp_path):
    """同端点旧值是有声、恢复失败后重新静音，再开启开关时不能被 _current 短路。"""
    orphan = SystemMuteState("endpoint-a", False)
    startup_mute._write_records(tmp_path / "startup-mute.json", [orphan])
    fake_audio.fail_endpoints = {"endpoint-a"}
    await manager.recover()
    assert manager._pending == [orphan]

    # 上次没还回去，设备此刻仍是静音；重新静音读到的是「已静音」。
    fake_audio.muted = True
    await manager.mute()
    assert manager._current == SystemMuteState("endpoint-a", True)
    assert manager._pending == [orphan]

    fake_audio.fail_endpoints = set()
    await manager.restore()

    assert manager._current is None
    assert manager._pending == []
    assert fake_audio.restored == [orphan]

    await manager.mute()

    assert fake_audio.mute_calls == 2
    assert fake_audio.muted is True


@pytest.mark.asyncio
async def test_remute_on_new_device_after_failed_restore(manager, fake_audio):
    """关闭开关时 A 还原失败，切到 B 再打开，B 必须真的静音。"""
    await manager.mute()
    assert manager._current == SystemMuteState("endpoint-a", False)

    # 关闭开关时音频服务暂不可用，A 的还原失败，只留在待办里。
    fake_audio.restore_ok = False
    await manager.restore()

    assert manager._pending == [SystemMuteState("endpoint-a", False)]
    assert manager._current is None

    # 服务恢复，用户把默认输出换到有声的 B，再打开开关。
    fake_audio.restore_ok = True
    fake_audio.endpoint_id = "endpoint-b"
    fake_audio.muted = False
    await manager.mute()

    assert fake_audio.mute_calls == 2
    assert fake_audio.muted is True
    assert manager._current == SystemMuteState("endpoint-b", False)


@pytest.mark.asyncio
async def test_other_endpoint_failure_does_not_block_remute(
    manager, fake_audio, tmp_path
):
    # 旧设备 A 的原状态还不上，不代表当前设备 B 不能被再次静音。
    orphan = SystemMuteState("endpoint-old", True)
    startup_mute._write_records(tmp_path / "startup-mute.json", [orphan])
    fake_audio.fail_endpoints = {"endpoint-old"}
    await manager.recover()
    assert manager._pending == [orphan]

    fake_audio.endpoint_id = "endpoint-b"
    fake_audio.muted = False
    await manager.mute()
    assert manager._current == SystemMuteState("endpoint-b", False)

    await manager.restore()
    assert manager._current is None
    assert manager._pending == [orphan]
    assert SystemMuteState("endpoint-b", False) in fake_audio.restored

    fake_audio.muted = False
    await manager.mute()

    assert fake_audio.mute_calls == 2
    assert fake_audio.muted is True

    # 两台设备的记录并存时按登记顺序还原：先 A 后 B。
    fake_audio.fail_endpoints = set()
    await manager.restore()

    assert manager._pending == []
    assert fake_audio.restored[-2:] == [
        orphan,
        SystemMuteState("endpoint-b", False),
    ]


@pytest.mark.asyncio
async def test_creation_window_close_notifies_idle():
    """唯一的任务在创建期间被单独停止后，计数归零时要补一次空闲通知。"""
    from app.core import task_manager as task_manager_module

    manager = task_manager_module._TaskManager()
    seen = []

    async def record(sender):
        seen.append(sender)

    task_manager_module._TaskManager.all_stopped.connect(record)
    try:
        manager._running.clear()
        manager._creating = 1
        manager._ended_in_creation = True
        manager._creation_idle.clear()

        manager._creation_settled()

        await asyncio.gather(*manager._all_stopped_tasks, return_exceptions=True)
        assert manager._creation_idle.is_set()
        assert seen == [manager]
    finally:
        task_manager_module._TaskManager.all_stopped.disconnect(record)


@pytest.mark.asyncio
async def test_creation_settled_skips_notice_when_no_task_ended():
    """受理被跳过（如循环排期改到未来）没有任务结束，不能提前解除静音。"""
    from app.core import task_manager as task_manager_module

    manager = task_manager_module._TaskManager()
    seen = []

    async def record(sender):
        seen.append(sender)

    task_manager_module._TaskManager.all_stopped.connect(record)
    try:
        manager._running.clear()
        manager._creating = 1
        manager._creation_idle.clear()

        manager._creation_settled()

        await asyncio.gather(*manager._all_stopped_tasks, return_exceptions=True)
        assert manager._creation_idle.is_set()
        assert seen == []
    finally:
        task_manager_module._TaskManager.all_stopped.disconnect(record)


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

    assert manager._pending == []


@pytest.mark.asyncio
async def test_all_stopped_subscriber_does_not_hold_the_stop_task(monkeypatch):
    """慢订阅者（如系统音频恢复）不能拖住停止任务，否则再次「停止全部」会漏任务。"""
    from app.core import task_manager as task_manager_module

    manager = task_manager_module._TaskManager()
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow(sender):
        entered.set()
        await release.wait()

    async def cancel_power_task():
        return None

    task_manager_module._TaskManager.all_stopped.connect(slow)
    try:
        manager._running.clear()
        monkeypatch.setattr(
            "app.core.Power",
            SimpleNamespace(cancel_power_task=cancel_power_task),
            raising=False,
        )

        first = manager.begin_stop_all()
        await asyncio.wait_for(first, timeout=1)
        await asyncio.wait_for(entered.wait(), timeout=1)

        # 订阅者还挂着，但停止任务已经结束：再点「停止全部」要新建任务。
        second = manager.begin_stop_all()
        assert second is not first
        await asyncio.wait_for(second, timeout=1)
    finally:
        release.set()
        task_manager_module._TaskManager.all_stopped.disconnect(slow)
        await asyncio.gather(*manager._all_stopped_tasks, return_exceptions=True)
