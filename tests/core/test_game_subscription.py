"""配置恢复失败不能使无人值守任务永久丢失设备或串行名额。"""

import asyncio
import subprocess
import sys
from uuid import uuid4

import pytest

from app.config import ConfigCollection
from app.core.game_manager import _GameManager
from app.models.config.game import GameDeviceEntry, GameEntry
from app.plugin.base.game import DeviceSubscribeError, GameControl
from tests.support.scheduler import scheduler as scheduler


class ExternalControl(GameControl):
    """替换厂商进程边界，保留真实订阅、配置锁和串行准入。"""

    fail_restore = True

    async def refresh(self):
        pass

    async def open(self, device_uid, *, ticket):
        self.check_subscription(device_uid, ticket)

    close = show = hide = minimize = maximize = open

    async def _on_device_unsubscribed(self, device_uid):
        if self.fail_restore:
            raise OSError("vendor configuration is busy")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("field", "interruptible"), [("open", False), ("refresh", True)]
)
async def test_game_cancel_respects_operation_protection(field, interruptible):
    """刷新可中断；启动保护不能把取消传给会关闭既有实例的适配器。"""
    from app.config.core.manager import ConfigManager
    from app.core.background_tasks import BackgroundTaskRegistry

    started = asyncio.Event()
    release = asyncio.Event()
    operation = asyncio.Lock()
    existing_process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    )

    class WaitingControl(ExternalControl):
        @property
        def busy(self):
            return operation.locked()

        async def refresh(self):
            async with self.operation_scope(operation):
                started.set()
                await release.wait()

        async def open(self, device_uid, *, ticket):
            await super().open(device_uid, ticket=ticket)
            try:
                await self.refresh()
            except asyncio.CancelledError:
                # 厂商边界模拟 ModAVD：取消 start 会关掉已经在跑的进程。
                existing_process.terminate()
                await asyncio.to_thread(existing_process.wait, timeout=2)
                raise

    games = ConfigCollection[GameEntry].build([GameEntry])
    await games.activate()
    game_uid = games.add(GameEntry)
    await games.commit()
    game = games[game_uid]
    device_uid = game.devices.add(GameDeviceEntry)
    await game.devices.commit()
    _GameManager.create_control(config=game, control_class=WaitingControl)
    target = game.devices[device_uid] if field == "open" else game
    background = BackgroundTaskRegistry()
    dispatcher = ConfigManager()
    dispatcher.initialize_triggers(background, max_running=1)
    try:
        task = dispatcher.submit_trigger(
            target, group="action", field=field, value=True
        )
        await asyncio.wait_for(started.wait(), timeout=2)
        assert game.actions_busy
        assert (
            dispatcher.submit_trigger(target, group="action", field=field, value=False)
            == task
        )
        if not interruptible:
            assert not await background.get_group("config-triggers").drain(0.1)
            assert background.public_result(task).state == "cancelling"
            assert game.actions_busy
            assert existing_process.poll() is None
            release.set()
        assert await background.get_group("config-triggers").drain(0.5)
        assert background.public_result(task).state == "cancelled"
        assert not dispatcher.active_trigger_count
        assert not game.actions_busy
        assert getattr(target.action, field) is None
        assert existing_process.poll() is None
    finally:
        release.set()
        await dispatcher.shutdown_triggers()
        await background.shutdown(timeout=2)
        if existing_process.poll() is None:
            existing_process.terminate()
        existing_process.wait(timeout=2)


@pytest.mark.asyncio
async def test_device_action_reserves_its_game_before_execution(monkeypatch):
    from app.api.games import GameGetIn, get_games
    from app.config.core.manager import ConfigManager, TriggerUnavailable
    from app.config.fields.hints import TriggerUiState
    from app.core import Config
    from app.core.background_tasks import BackgroundTaskRegistry
    from app.models.emulator import DeviceStatus

    online = asyncio.Event()
    finish = asyncio.Event()

    class StartingControl(ExternalControl):
        async def open(self, device_uid, *, ticket):
            await super().open(device_uid, ticket=ticket)
            device = self.config.devices[device_uid]
            device.info.status = DeviceStatus.ONLINE
            await device.commit()
            online.set()
            await finish.wait()

    def action(document, uid, field):
        node = document.devices.data.get(str(uid), document)
        return next(
            (
                hint
                for hint in node.ui.hints.get("action", [])
                if hint.get("field") == field
            ),
            None,
        )

    games = ConfigCollection[GameEntry].build([GameEntry])
    await games.activate()
    first_uid, other_uid = games.add(GameEntry), games.add(GameEntry)
    await games.commit()
    first, other = games[first_uid], games[other_uid]
    a_uid = first.devices.add(GameDeviceEntry, payload={"info": {"index": "a"}})
    b_uid = first.devices.add(GameDeviceEntry, payload={"info": {"index": "b"}})
    await first.devices.commit()
    _GameManager.create_control(config=first, control_class=StartingControl)
    _GameManager.create_control(config=other, control_class=ExternalControl)
    monkeypatch.setattr(Config, "GameConfig", games)
    background = BackgroundTaskRegistry()
    dispatcher = ConfigManager()
    dispatcher.initialize_triggers(background, max_running=2)

    try:
        task = dispatcher.submit_trigger(
            first.devices[a_uid], group="action", field="open", value=True
        )
        assert task is not None
        assert first.devices[a_uid].action.open == task
        with pytest.raises(TriggerUnavailable, match="trigger_not_editable"):
            dispatcher.submit_trigger(
                first.devices[b_uid], group="action", field="open", value=True
            )
        await asyncio.wait_for(online.wait(), timeout=2)
        status = (await get_games(GameGetIn())).data
        first_hints = status[str(first_uid)]
        # 已在线后启动入口通常隐藏，正在执行的启动必须保持可见。
        opening = action(first_hints, a_uid, "open")
        assert opening is not None
        assert opening["state"] is TriggerUiState.BUSY
        assert opening["editable"] is False
        assert (hint := action(first_hints, a_uid, "close")) is not None and hint[
            "state"
        ] is TriggerUiState.IDLE
        assert (hint := action(first_hints, b_uid, "open")) is not None and hint[
            "editable"
        ] is False
        assert (hint := action(first_hints, first_uid, "refresh")) is not None and hint[
            "editable"
        ] is False
        assert (
            hint := action(status[str(other_uid)], other_uid, "refresh")
        ) is not None and hint["editable"] is True
        assert dispatcher.submit_trigger(
            other, group="action", field="refresh", value=True
        )
        finish.set()
        group = background.get_group("config-triggers")
        assert group is not None
        assert await group.drain(2)
        status = (await get_games(GameGetIn())).data[str(first_uid)]
        assert action(status, a_uid, "open") is None
        assert (hint := action(status, a_uid, "close")) is not None and hint[
            "editable"
        ] is True
        assert (hint := action(status, b_uid, "open")) is not None and hint[
            "editable"
        ] is True

        ticket = await first.lock_x(cascade=False)
        try:
            with pytest.raises(TriggerUnavailable, match="trigger_not_editable"):
                dispatcher.submit_trigger(
                    first.devices[b_uid], group="action", field="open", value=True
                )
            status = (await get_games(GameGetIn())).data[str(first_uid)]
            assert (hint := action(status, b_uid, "open")) is not None and hint[
                "editable"
            ] is False
        finally:
            await first.unlock(ticket)
    finally:
        finish.set()
        await dispatcher.shutdown_triggers()
        await background.shutdown(timeout=2)


@pytest.mark.asyncio
async def test_failed_restore_releases_device_config_and_serial_admission(monkeypatch):
    """真实恢复抛错后，同设备和下一托管仍可订阅，旧票不能操作新订阅。"""
    from app.core import Config

    games = ConfigCollection[GameEntry].build([GameEntry])
    await games.activate()
    uid = games.add(GameEntry, payload={"info": {"concurrent_execution": False}})
    await games.commit()
    game = games[uid]
    device_uid = game.devices.add(GameDeviceEntry)
    await game.devices.commit()
    control = _GameManager.create_control(config=game, control_class=ExternalControl)
    monkeypatch.setattr(Config, "GameConfig", games)
    manager = _GameManager()
    _, ticket = await manager.subscribe(uid, subscriber_id=uuid4())
    handle = await control.subscribe_device(ticket, device_uid, "first run")

    with pytest.raises(OSError):
        await manager.unsubscribe(ticket)

    assert not game.is_locked
    # 释放失败后旧句柄仍可幂等结束，不影响后续真实订阅。
    await handle.release()
    _, next_ticket = await asyncio.wait_for(
        manager.subscribe(uid, subscriber_id=uuid4()), timeout=1
    )
    next_handle = await control.subscribe_device(next_ticket, device_uid, "next run")
    with pytest.raises(DeviceSubscribeError):
        await handle.open()
    await next_handle.open()
    assert isinstance(control, ExternalControl)
    control.fail_restore = False
    await manager.unsubscribe(next_ticket)
    assert not game.is_locked


@pytest.mark.asyncio
async def test_serial_waiter_acquires_current_controller_after_rebuild(monkeypatch):
    """等待另一游戏的串行名额时目标已重建，获准后必须使用新的控制器。"""
    from app.core import Config

    games = ConfigCollection.build([GameEntry])
    await games.activate()
    first_uid = games.add(GameEntry)
    waiting_uid = games.add(GameEntry)
    await games.commit()
    for game in games.values():
        _GameManager.create_control(config=game, control_class=ExternalControl)
    monkeypatch.setattr(Config, "GameConfig", games)
    manager = _GameManager()
    monkeypatch.setattr("app.core.GameManager", manager)
    _, held = await manager.subscribe(first_uid, subscriber_id=uuid4())
    started = asyncio.Event()

    async def wait_for_target():
        started.set()
        return await manager.subscribe(waiting_uid, subscriber_id=uuid4())

    pending = asyncio.create_task(wait_for_target())
    acquired = None
    try:
        await started.wait()
        replacement = await manager.rebuild_control(games[waiting_uid])
        await manager.unsubscribe(held)
        control, acquired = await asyncio.wait_for(pending, timeout=2)
        assert control is replacement
    finally:
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)
        if acquired is not None:
            await manager.unsubscribe(acquired)
        await manager.unsubscribe(held)


@pytest.mark.asyncio
async def test_restore_failure_preserves_account_success_counts_and_runs_later_scripts(
    scheduler, monkeypatch
):
    """公共调度入口：恢复失败仅影响托管终态，成功账号仍计次并继续下一托管。"""
    from uuid import uuid4

    from pydantic import Field

    from app.config import ConfigGroup, collection, config_manager
    from app.core import Config, Plugin
    from app.models.config import ScriptEntry, UserEntry
    from app.models.task import TaskMode
    from app.plugin.base.script import ScriptTypeDecl
    from app.task.mode_worker import AutoProxyWorker
    from app.task.user_expander import UserExpander

    class Account(UserEntry):
        class Data(ConfigGroup):
            successes: int = 0

        data: Data = Field(default_factory=Data)

    class Script(ScriptEntry):
        users: ConfigCollection[Account] = collection(Account)  # pyright: ignore[reportIncompatibleVariableOverride]

    class Worker(AutoProxyWorker):
        async def main_logic(self):
            user = self.user_config
            assert isinstance(user, Account)
            user.data.successes += 1
            await user.commit()
            await self.user_info.set_state(status="完成")

    class Expander(UserExpander):
        def build_worker(self, user, config, *, device=None):
            return Worker(self, user, config, device=device)

    manager, scripts, _, _ = scheduler
    games = ConfigCollection[GameEntry].build([GameEntry])
    monkeypatch.setattr(Config, "GameConfig", games)
    monkeypatch.setitem(config_manager._collections, "games", games)
    monkeypatch.setattr("app.core.GameManager", _GameManager())
    await games.activate()
    gid = games.add(GameEntry)
    await games.commit()
    did = games[gid].devices.add(GameDeviceEntry)
    await games[gid].devices.commit()
    _GameManager.create_control(config=games[gid], control_class=ExternalControl)
    scripts.add_type(Script)
    await scripts.commit()
    sids = []
    for name in ("first", "later"):
        sid = scripts.add(
            Script,
            payload={
                "info": {"name": name},
                "game": {"game_id": str(gid), "device_id": str(did)},
            },
        )
        await scripts.commit()
        scripts[sid].users.add(Account, payload={"info": {"name": "account"}})
        await scripts[sid].users.commit()
        sids.append(sid)
    monkeypatch.setattr(
        manager,
        "plugin_expander",
        lambda script, config, *, device=None: Expander(script, config, device=device),
    )
    monkeypatch.setattr(
        Plugin,
        "script_types",
        {
            uuid4(): ScriptTypeDecl(
                script_type=Script, user_type=Account, expander_class=Expander
            )
        },
    )

    for expected_count in (1, 2):
        run_id = await manager.start(
            TaskMode.AUTO_PROXY,
            {
                0: {
                    "uid": "-",
                    "children": {i: {"uid": str(sid)} for i, sid in enumerate(sids)},
                }
            },
        )
        run = manager.task_handler[run_id]
        await asyncio.wait_for(run.accomplish.wait(), timeout=4)
        assert run.task_info.status == "error"
        assert [script.status for script in run.task_info.script_list] == [
            "异常",
            "异常",
        ]
        assert [
            u.status for script in run.task_info.script_list for u in script.user_list
        ] == ["完成", "完成"]
        assert [
            u.data.successes for sid in sids for u in scripts[sid].users.values()
        ] == [expected_count, expected_count]
        assert not games[gid].is_locked
        assert all(not scripts[sid].is_locked for sid in sids)


async def _plugin_script_world(scheduler, monkeypatch, expander, game):
    """真实调度 + 插件路径：建一个绑定 ``game`` 的插件托管（一位账号），返回托管 uid。"""
    from uuid import uuid4

    from app.config import config_manager
    from app.core import Config, Plugin
    from app.models.config import ScriptEntry, UserEntry
    from app.plugin.base.script import ScriptTypeDecl

    class Script(ScriptEntry):
        pass

    manager, scripts, _, _ = scheduler
    games = ConfigCollection[GameEntry].build([GameEntry])
    monkeypatch.setattr(Config, "GameConfig", games)
    monkeypatch.setitem(config_manager._collections, "games", games)
    await games.activate()
    gid = games.add(
        GameEntry, payload={"info": {"name": "测试游戏", "concurrent_execution": False}}
    )
    await games.commit()

    class Control(ExternalControl):
        fail_restore = False

    _GameManager.create_control(config=games[gid], control_class=Control)
    device_uid = games[gid].devices.add(GameDeviceEntry)
    await games[gid].devices.commit()
    scripts.add_type(Script)
    await scripts.commit()
    binding = (
        game
        if game is not None
        else {"game_id": str(gid), "device_id": str(device_uid)}
    )
    sid = scripts.add(Script, payload={"info": {"name": "plugin"}, "game": binding})
    await scripts.commit()
    scripts[sid].users.add(UserEntry, payload={"info": {"name": "account"}})
    await scripts[sid].users.commit()
    monkeypatch.setattr(
        manager,
        "plugin_expander",
        lambda script, config, *, device=None: expander(script, config, device=device),
    )
    monkeypatch.setattr(
        Plugin, "script_types", {uuid4(): ScriptTypeDecl(Script, UserEntry, expander)}
    )
    return sid, gid


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario",
    ["ready", "account", "inherited", "cancel", "release_error", "prepare_error"],
)
async def test_prefetch_releases_default_device_before_dispatch(
    scheduler, monkeypatch, scenario
):
    """独占设备预更新持托管锁。派发重新订阅，取消时也不能留下设备或锁。"""
    from dataclasses import replace

    from app.core import Config, Plugin
    from app.models.config import PluginRecord
    from app.models.task import TaskMode
    from app.plugin.base.script import ScriptAdapterPlugin
    from app.plugin.calls import CallGate
    from app.task.user_expander import UserExpander

    manager, scripts, _, _ = scheduler
    monkeypatch.setattr("app.core.GameManager", _GameManager())
    ready = asyncio.Event()
    release = asyncio.Event()
    prepared = []
    delivered = []

    async def select_device(script, entry):
        assert entry is scripts[script.script_id] and entry.is_locked
        if scenario in ("account", "inherited"):
            return next(entry.users.values()), lambda device: prepare(script, device)
        return lambda device: prepare(script, device)

    async def prepare(script, device):
        prepared.append(device)
        assert scripts[script.script_id].is_locked
        await device.open()
        ready.set()
        await release.wait()
        if scenario == "release_error":
            device.control.fail_restore = True
        if scenario == "prepare_error":
            raise RuntimeError("无法读取准备配置")
        return device.device_uid

    class Expander(UserExpander):
        async def dispatch_users(self, users):
            with pytest.raises(DeviceSubscribeError):
                await prepared[0].open()
            if scenario == "account":
                assert self.device is None
                assert not Config.GameConfig[gid].is_locked
                delivered.append((self.device_preparation, prepared[0].device_uid))
                for user in users:
                    await user.set_state(status="完成")
                return
            self.device.control.fail_restore = False
            await self.device.open()
            delivered.append((self.device_preparation, self.device.device_uid))
            for user in users:
                await user.set_state(status="完成")

        def build_worker(self, user, config, *, device=None):
            raise AssertionError("本用例只验收到 L3 派发")

    class Adapter(ScriptAdapterPlugin):
        script_type_key = "device_probe"

    sid, gid = await _plugin_script_world(scheduler, monkeypatch, Expander, None)
    if scenario == "inherited":
        account = next(scripts[sid].users.values())
        account.game.game_id = "@parent"
        await account.commit()
    if scenario == "account":
        entry = scripts[sid]
        account = next(entry.users.values())
        account.game.game_id = gid
        account.game.device_id = entry.game.device_id
        await account.commit()
        entry.game.game_id = "-"
        entry.game.device_id = "-"
        await entry.commit()
    record = PluginRecord.build(
        info={"plugin_name": "device_probe", "state": "enabled"}
    )
    record._plugin_cls = Adapter
    decl = replace(Plugin.script_decl(scripts[sid]), device_prefetch=select_device)
    monkeypatch.setattr(Plugin, "script_types", {record.uid: decl})
    monkeypatch.setattr(Plugin, "_calls", {record.uid: CallGate()})
    monkeypatch.setattr(Plugin, "list_plugins", lambda: [record])
    children = {0: {"uid": str(sid)}}
    if scenario == "cancel":
        from app.models.config import UserEntry

        other = scripts.add(
            type(scripts[sid]),
            payload={
                "info": {"name": "排队"},
                "game": {
                    "game_id": str(gid),
                    "device_id": str(scripts[sid].game.device_id),
                },
            },
        )
        await scripts.commit()
        scripts[other].users.add(UserEntry, payload={"info": {"name": "other"}})
        await scripts[other].users.commit()
        children[1] = {"uid": str(other)}
    uid = await manager.start(
        TaskMode.AUTO_PROXY, {0: {"uid": "-", "children": children}}
    )
    run = manager.task_handler[uid]
    try:
        await asyncio.wait_for(ready.wait(), 3)
        assert (
            not delivered
            and scripts[sid].is_locked
            and Config.GameConfig[gid].is_locked
        )
        if scenario == "cancel":
            await asyncio.wait_for(run.stop(), 3)
    finally:
        release.set()
        await asyncio.wait_for(run.accomplish.wait(), 3)
    target = prepared[0].device_uid
    assert len(prepared) == 1
    assert delivered == (
        [] if scenario in ("cancel", "prepare_error") else [(target, target)]
    )
    if scenario == "prepare_error":
        assert run.task_info.script_list[0].user_list[0].status == "异常"
    assert not scripts[sid].is_locked and not Config.GameConfig[gid].is_locked
    with pytest.raises(DeviceSubscribeError):
        await prepared[0].open()


@pytest.mark.asyncio
async def test_account_handle_is_none_inherited_or_independent_until_full_cleanup(
    scheduler, monkeypatch
):
    from app.core import Config
    from app.models.config import UserEntry
    from app.models.task import TaskMode
    from app.task.mode_worker import AutoProxyWorker
    from app.task.user_expander import UserExpander

    seen = {}
    parent = []
    finished = []

    class Worker(AutoProxyWorker):
        async def main_logic(self):
            assert self.script_info.status == "运行" and self.user_info.status == "运行"
            seen[self.user_info.info.name] = self.device
            await self.expander.device.open()
            if self.device is not None:
                await self.device.open()
            await self.user_info.set_state(status="完成")

        async def finish(self):
            if self.device is not None:
                await self.device.open()
            finished.append(self.user_info.info.name)

    class Expander(UserExpander):
        async def prepare(self):
            parent.append(self.device)

        async def finish(self):
            await self.device.open()

        def build_worker(self, user, config, *, device=None):
            return Worker(self, user, config, device=device)

    manager, scripts, _, _ = scheduler
    monkeypatch.setattr("app.core.GameManager", _GameManager())
    sid, gid = await _plugin_script_world(scheduler, monkeypatch, Expander, None)
    game = Config.GameConfig[gid]
    game.info.concurrent_execution = True
    await game.commit()
    other = game.devices.add(GameDeviceEntry, payload={"info": {"index": "other"}})
    await game.devices.commit()
    script = scripts[sid]
    original = next(iter(script.users.values()))
    original.info.name = "none"
    await original.commit()
    script.users.add(
        UserEntry,
        payload={"info": {"name": "inherited"}, "game": {"game_id": "@parent"}},
    )
    script.users.add(
        UserEntry,
        payload={
            "info": {"name": "independent"},
            "game": {"game_id": str(gid), "device_id": str(other)},
        },
    )
    await script.users.commit()
    uid = await manager.start(
        TaskMode.AUTO_PROXY, {0: {"uid": "-", "children": {0: {"uid": str(sid)}}}}
    )
    run = manager.task_handler[uid]
    await asyncio.wait_for(run.accomplish.wait(), 3)
    assert run.task_info.script_list[0].status == "完成"
    assert seen["none"] is None
    assert seen["inherited"] is parent[0]
    assert seen["independent"] is not parent[0]
    assert seen["independent"].device_uid == other
    assert finished == ["none", "inherited", "independent"]
    assert not game.is_locked and not script.is_locked
    with pytest.raises(DeviceSubscribeError):
        await parent[0].open()


@pytest.mark.asyncio
async def test_account_matching_parent_binding_reuses_parent_device_without_releasing_it(
    scheduler, monkeypatch
):
    from unittest.mock import AsyncMock

    from app.core import Config, History
    from app.models.config import UserEntry
    from app.models.task import TaskMode
    from app.task.mode_worker import AutoProxyWorker
    from app.task.user_expander import UserExpander

    entered = []

    class Worker(AutoProxyWorker):
        async def main_logic(self):
            if self.user_info.info.name != "account":
                assert self.device is self.expander.device
            entered.append(self.user_info.info.name)
            if self.device is not None:
                await self.device.open()
            await self.user_info.set_state(status="完成")

    class Expander(UserExpander):
        def build_worker(self, user, config, *, device=None):
            return Worker(self, user, config, device=device)

    manager, scripts, _, _ = scheduler
    monkeypatch.setattr("app.core.GameManager", _GameManager())
    record = AsyncMock()
    monkeypatch.setattr(History, "record", record)
    sid, gid = await _plugin_script_world(scheduler, monkeypatch, Expander, None)
    game = Config.GameConfig[gid]
    game.info.type = "client"
    await game.commit()
    script = scripts[sid]
    script.users.add(
        UserEntry,
        payload={
            "info": {"name": "duplicate"},
            "game": {"game_id": str(gid), "device_id": str(script.game.device_id)},
        },
    )
    script.users.add(
        UserEntry,
        payload={"info": {"name": "inherited"}, "game": {"game_id": "@parent"}},
    )
    await script.users.commit()
    uid = await manager.start(
        TaskMode.AUTO_PROXY, {0: {"uid": "-", "children": {0: {"uid": str(sid)}}}}
    )
    run = manager.task_handler[uid]
    await asyncio.wait_for(run.accomplish.wait(), 3)
    assert entered == ["account", "duplicate", "inherited"]
    assert run.task_info.script_list[0].status == "完成"
    assert not game.is_locked
    record.assert_not_awaited()


@pytest.mark.asyncio
async def test_dispatch_repairs_deleted_account_device_after_script_unlock(
    scheduler, monkeypatch
):
    """其他任务移除已绑定设备时，本轮保留锁，结束后再清理失效选择。"""
    from app.core import Config
    from app.models.config import UserEntry
    from app.models.config.game import DEVICE_DELETED_REASON
    from app.models.task import TaskMode
    from app.task.mode_worker import AutoProxyWorker
    from app.task.user_expander import UserExpander

    entered = asyncio.Event()
    release = asyncio.Event()

    class Worker(AutoProxyWorker):
        async def main_logic(self):
            entered.set()
            await release.wait()
            await self.user_info.set_state(status="完成")

    class Expander(UserExpander):
        def build_worker(self, user, config, *, device=None):
            return Worker(self, user, config, device=device)

    manager, scripts, _, _ = scheduler
    monkeypatch.setattr("app.core.GameManager", _GameManager())
    sid, _ = await _plugin_script_world(scheduler, monkeypatch, Expander, None)
    script = scripts[sid]
    games = Config.GameConfig
    gid = games.add(GameEntry)
    await games.commit()
    other = games[gid]
    did = other.devices.add(GameDeviceEntry)
    await other.devices.commit()
    _GameManager.create_control(config=other, control_class=ExternalControl)
    target = script.users.add(
        UserEntry,
        payload={"game": {"game_id": str(gid), "device_id": str(did)}},
    )
    await script.users.commit()
    uid = await manager.start(
        TaskMode.AUTO_PROXY, {0: {"uid": "-", "children": {0: {"uid": str(sid)}}}}
    )
    run = manager.task_handler[uid]
    try:
        await asyncio.wait_for(entered.wait(), 3)
        other.devices.remove(did)
        await other.devices.commit()
        assert script.is_locked and script.users[target].game.device_id == did
    finally:
        release.set()
        await asyncio.wait_for(run.accomplish.wait(), 3)
    assert not script.is_locked
    assert script.users[target].game.device_id == "-"
    assert script.users[target].game.unavailable_reason == DEVICE_DELETED_REASON


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["different_game", "different_expect"])
async def test_account_conflicting_binding_reports_history_without_releasing_parent_device(
    scheduler, monkeypatch, scenario
):
    from unittest.mock import AsyncMock

    from app.core import Config, History
    from app.models.config import UserEntry
    from app.models.task import TaskMode
    from app.task.mode_worker import AutoProxyWorker
    from app.task.user_expander import UserExpander

    entered = []

    class Worker(AutoProxyWorker):
        async def main_logic(self):
            entered.append(self.user_info.info.name)
            if self.device is not None:
                await self.device.open()
            await self.user_info.set_state(status="完成")

    class Expander(UserExpander):
        def build_worker(self, user, config, *, device=None):
            return Worker(self, user, config, device=device)

    manager, scripts, _, _ = scheduler
    monkeypatch.setattr("app.core.GameManager", _GameManager())
    record = AsyncMock()
    monkeypatch.setattr(History, "record", record)
    sid, gid = await _plugin_script_world(scheduler, monkeypatch, Expander, None)
    game = Config.GameConfig[gid]
    game.info.type = "client"
    await game.commit()
    script = scripts[sid]
    device = script.game.device_id
    if scenario == "different_game":
        games = Config.GameConfig
        gid = games.add(GameEntry, payload={"info": {"concurrent_execution": False}})
        await games.commit()
        _GameManager.create_control(
            config=games[gid], control_class=type(game._control)
        )
        device = games[gid].devices.add(GameDeviceEntry)
        await games[gid].devices.commit()
    else:
        monkeypatch.setattr(UserEntry, "_get_game_expect", lambda self: {"width": 1920})
    script.users.add(
        UserEntry,
        payload={
            "info": {"name": "conflict"},
            "game": {"game_id": str(gid), "device_id": str(device)},
        },
    )
    script.users.add(
        UserEntry,
        payload={"info": {"name": "inherited"}, "game": {"game_id": "@parent"}},
    )
    await script.users.commit()
    uid = await manager.start(
        TaskMode.AUTO_PROXY, {0: {"uid": "-", "children": {0: {"uid": str(sid)}}}}
    )
    run = manager.task_handler[uid]
    await asyncio.wait_for(run.accomplish.wait(), 3)
    if scenario == "different_expect":
        assert entered == ["account", "conflict", "inherited"]
        record.assert_not_awaited()
        assert not game.is_locked
        return
    assert entered == ["account", "inherited"]
    assert [user.status for user in run.task_info.script_list[0].user_list] == [
        "完成",
        "异常",
        "完成",
    ]
    assert record.await_count == 1
    history = record.call_args.args[0]
    assert history.username == "conflict" and history.status == "error"
    assert (
        "账号游戏资源准备失败" in history.message and "串行设备冲突" in history.message
    )
    assert not history.attachments and not game.is_locked


@pytest.mark.asyncio
async def test_migrated_explicit_same_target_uses_parent_settings_without_rewriting(
    scheduler, monkeypatch, tmp_path
):
    from unittest.mock import AsyncMock

    from app.core import Config, History
    from app.core.config.upgrade import migrate_game_parent_bindings
    from app.models.config import UserEntry
    from app.models.task import TaskMode
    from app.task.mode_worker import AutoProxyWorker
    from app.task.user_expander import UserExpander
    from app.utils import io

    entered = []

    class Worker(AutoProxyWorker):
        async def main_logic(self):
            if self.user_info.info.name in (
                "same_ok",
                "same_diff_expect",
                "legacy_inherit",
            ):
                assert self.device is self.expander.device
            entered.append(self.user_info.info.name)
            if self.device is not None:
                await self.device.open()
            await self.user_info.set_state(status="完成")

    class Expander(UserExpander):
        def build_worker(self, user, config, *, device=None):
            return Worker(self, user, config, device=device)

    manager, scripts, _, _ = scheduler
    monkeypatch.setattr("app.core.GameManager", _GameManager())
    record = AsyncMock()
    monkeypatch.setattr(History, "record", record)
    sid, gid = await _plugin_script_world(scheduler, monkeypatch, Expander, None)
    game = Config.GameConfig[gid]
    game.info.type = "client"
    await game.commit()
    script = scripts[sid]
    device = str(script.game.device_id)
    same_binding = {"game_id": str(gid), "device_id": device}
    io.write_file(
        tmp_path / "games.yaml",
        Config.GameConfig.model_dump(mode="json", context={"audience": "persist"}),
    )
    io.write_file(
        tmp_path / "scripts.yaml",
        {
            "order": [{"uid": str(sid), "type": "ScriptEntry"}],
            "data": {
                str(sid): {
                    "game": same_binding,
                    "users": {
                        "order": [
                            {"uid": name, "type": "UserEntry"}
                            for name in (
                                "same_ok",
                                "same_diff_expect",
                                "legacy_inherit",
                            )
                        ],
                        "data": {
                            "same_ok": {"game": dict(same_binding)},
                            "same_diff_expect": {"game": dict(same_binding)},
                            "legacy_inherit": {"game": {"game_id": "-"}},
                        },
                    },
                }
            },
        },
    )
    migrate_game_parent_bindings(tmp_path)
    migrated = io.read_dict_file(tmp_path / "scripts.yaml")["data"][str(sid)]["users"][
        "data"
    ]
    assert migrated["same_ok"]["game"] == same_binding
    assert migrated["same_diff_expect"]["game"] == same_binding
    assert migrated["legacy_inherit"]["game"]["game_id"] == "@parent"

    monkeypatch.setattr(
        UserEntry,
        "_get_game_expect",
        lambda self: {"width": 1920} if self.info.name == "same_diff_expect" else None,
    )
    for name in ("same_ok", "same_diff_expect", "legacy_inherit"):
        script.users.add(
            UserEntry,
            payload={"info": {"name": name}, "game": migrated[name]["game"]},
        )
    await script.users.commit()
    uid = await manager.start(
        TaskMode.AUTO_PROXY, {0: {"uid": "-", "children": {0: {"uid": str(sid)}}}}
    )
    run = manager.task_handler[uid]
    await asyncio.wait_for(run.accomplish.wait(), 3)
    assert entered == ["account", "same_ok", "same_diff_expect", "legacy_inherit"]
    assert all(user.status == "完成" for user in run.task_info.script_list[0].user_list)
    record.assert_not_awaited()
    assert not game.is_locked


@pytest.mark.asyncio
async def test_l3_waits_for_account_device_without_entering_l4_and_releases_on_stop(
    scheduler, monkeypatch
):
    from app.core import Config
    from app.models.task import TaskMode
    from app.task.mode_worker import AutoProxyWorker
    from app.task.user_expander import UserExpander

    entered = []

    class Worker(AutoProxyWorker):
        async def main_logic(self):
            entered.append(True)

    class Expander(UserExpander):
        def build_worker(self, user, config, *, device=None):
            return Worker(self, user, config, device=device)

    manager, scripts, _, _ = scheduler
    games = _GameManager()
    monkeypatch.setattr("app.core.GameManager", games)
    sid, gid = await _plugin_script_world(scheduler, monkeypatch, Expander, None)
    game = Config.GameConfig[gid]
    game.info.concurrent_execution = True
    await game.commit()
    other_device = game.devices.add(
        GameDeviceEntry, payload={"info": {"index": "other"}}
    )
    await game.devices.commit()
    account = next(iter(scripts[sid].users.values()))
    account.game.game_id = gid
    account.game.device_id = other_device
    await account.commit()
    control, held = await games.subscribe(gid, subscriber_id=uuid4())
    external = await control.subscribe_device(held, other_device, "outside task")
    uid = await manager.start(
        TaskMode.AUTO_PROXY, {0: {"uid": "-", "children": {0: {"uid": str(sid)}}}}
    )
    run = manager.task_handler[uid]
    try:
        async with asyncio.timeout(2):
            while not account.is_locked:
                await asyncio.sleep(0)
        script = run.task_info.script_list[0]
        assert script.status == "运行"
        assert script.user_list[0].status == "等待"
        assert not entered
        await asyncio.wait_for(manager.stop(str(uid)), timeout=3)
        assert not scripts[sid].is_locked and not account.is_locked
        await external.open()
        _, next_ticket = await games.subscribe(gid, subscriber_id=uuid4())
        try:
            parent = await control.subscribe_device(
                next_ticket, scripts[sid].game.device_id, "next task"
            )
            await parent.open()
        finally:
            await games.unsubscribe(next_ticket)
    finally:
        await games.unsubscribe(held)
        await asyncio.wait_for(run.accomplish.wait(), timeout=3)


@pytest.mark.asyncio
async def test_l2_subscription_preparation_stays_waiting_and_cancellation_releases_locks(
    scheduler, monkeypatch
):
    from app.core import Config
    from app.models.task import TaskMode
    from app.task.user_expander import UserExpander

    prepared = asyncio.Event()
    release = asyncio.Event()
    entered = []

    class Expander(UserExpander):
        async def main_task(self):
            entered.append(True)

        def build_worker(self, user, config, *, device=None):
            raise NotImplementedError

    manager, scripts, _, _ = scheduler
    monkeypatch.setattr("app.core.GameManager", _GameManager())
    sid, gid = await _plugin_script_world(scheduler, monkeypatch, Expander, None)

    async def prepare_vendor(_device_uid, _expect):
        prepared.set()
        await release.wait()

    monkeypatch.setattr(
        Config.GameConfig[gid]._control, "_on_device_subscribed", prepare_vendor
    )
    uid = await manager.start(
        TaskMode.AUTO_PROXY, {0: {"uid": "-", "children": {0: {"uid": str(sid)}}}}
    )
    run = manager.task_handler[uid]
    try:
        await asyncio.wait_for(prepared.wait(), timeout=2)
        assert run.task_info.script_list[0].status == "等待"
        assert not entered
        await asyncio.wait_for(manager.stop(str(uid)), timeout=3)
        assert not Config.GameConfig[gid].is_locked and not scripts[sid].is_locked
        assert run.task_info.status == "cancelled"
    finally:
        release.set()
        await asyncio.wait_for(run.accomplish.wait(), timeout=3)


@pytest.mark.asyncio
@pytest.mark.parametrize("execution_mode", ["AutoProxy", "ScriptConfig", "ScriptView"])
@pytest.mark.parametrize("complete", [False, True])
async def test_l2_passes_prepared_device_to_l3_only_for_complete_auto_binding(
    scheduler, monkeypatch, execution_mode, complete
):
    from app.core import Config
    from app.models.task import TaskMode
    from app.task.mode_worker import ModeWorker
    from app.task.user_expander import UserExpander

    seen = []

    class Worker(ModeWorker):
        mode = TaskMode(execution_mode)

        async def main_logic(self):
            await self.user_info.set_state(status="完成")

    class Expander(UserExpander):
        async def prepare(self):
            seen.append(self.device)

        def build_worker(self, user, config, *, device=None):
            return Worker(self, user, config, device=device)

    manager = scheduler[0]
    sid, gid = await _plugin_script_world(scheduler, monkeypatch, Expander, None)
    if not complete:
        Config.ScriptConfig[sid].game.device_id = "-"
        await Config.ScriptConfig[sid].commit()
    selected_mode = TaskMode(execution_mode)
    selection = (
        {0: {"uid": "-", "children": {0: {"uid": str(sid)}}}}
        if selected_mode == TaskMode.AUTO_PROXY
        else {0: {"uid": str(sid), "children": {0: {"uid": "default"}}}}
    )
    uid = await manager.start(selected_mode, selection)
    run = manager.task_handler[uid]
    await asyncio.wait_for(run.accomplish.wait(), 3)
    script = run.task_info.script_list[0]
    assert script.status == "完成"
    assert len(seen) == 1
    assert (seen[0] is not None) == (complete and selected_mode == TaskMode.AUTO_PROXY)
    assert not Config.GameConfig[gid].is_locked


@pytest.mark.asyncio
async def test_incomplete_binding_is_checked_by_receiving_prepare(
    scheduler, monkeypatch
):
    """插件托管选定游戏失败：账号与内置专项一样记「异常」，不留在「等待」。"""
    from app.models.task import TaskMode
    from app.task.user_expander import UserExpander

    entered = []

    class Expander(UserExpander):
        async def prepare(self):
            entered.append(self.device)
            raise ValueError(self.script_config.game.unavailable_reason)

        def build_worker(self, user, config, *, device=None):
            raise NotImplementedError

    manager = scheduler[0]
    reason = "所选游戏的适配插件已停用"
    sid, _ = await _plugin_script_world(
        scheduler,
        monkeypatch,
        Expander,
        {"game_id": "-", "device_id": "-", "unavailable_reason": reason},
    )
    uid = await manager.start(
        TaskMode.AUTO_PROXY, {0: {"uid": "-", "children": {0: {"uid": str(sid)}}}}
    )
    run = manager.task_handler[uid]
    await asyncio.wait_for(run.accomplish.wait(), 3)
    script = run.task_info.script_list[0]
    assert entered == [None]
    assert script.status == "异常" and reason in script.log
    assert [u.status for u in script.user_list] == ["异常"]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["precheck", "no_declaration"])
async def test_plugin_pre_dispatch_failure_marks_waiting_accounts_failed(
    scheduler, monkeypatch, failure
):
    """排队期间插件被停用：派发 L3 之前就失败时，账号记「异常」、托管写明原因，不留在「等待」。"""
    from app.core import Plugin
    from app.models.task import TaskMode
    from app.plugin.errors import PluginPrecheckError
    from app.task.user_expander import UserExpander

    entered = []

    class Expander(UserExpander):
        async def main_task(self):
            entered.append(True)

        def build_worker(self, user, config, *, device=None):
            raise NotImplementedError

    manager = scheduler[0]
    sid, _ = await _plugin_script_world(
        scheduler, monkeypatch, Expander, {"game_id": "-", "device_id": "-"}
    )
    reason = "托管所属插件当前不可用"
    if failure == "precheck":

        def unavailable(script, config, *, device=None):
            raise PluginPrecheckError(reason)

        monkeypatch.setattr(manager, "plugin_expander", unavailable)
    else:
        # 执行对象已建好，类型声明在准备期间被摘掉。
        monkeypatch.setattr(Plugin, "script_types", {})
    uid = await manager.start(
        TaskMode.AUTO_PROXY, {0: {"uid": "-", "children": {0: {"uid": str(sid)}}}}
    )
    run = manager.task_handler[uid]
    await asyncio.wait_for(run.accomplish.wait(), 3)
    script = run.task_info.script_list[0]
    assert not entered
    assert script.status == "异常" and reason in script.log
    assert [u.status for u in script.user_list] == ["异常"]


@pytest.mark.asyncio
async def test_legacy_factory_failure_keeps_waiting_accounts(scheduler, monkeypatch):
    """插件解析器不接手、改走旧工厂后失败：账号照内置口径留在「等待」，不跟插件路径记「异常」。"""
    from app.models.config import GeneralConfig
    from app.models.task import TaskMode

    manager, _, _, sid = scheduler
    monkeypatch.setattr(
        manager, "plugin_expander", lambda script, config, *, device=None: None
    )
    monkeypatch.setattr(
        manager, "manager_factories", {GeneralConfig: lambda script: None}
    )
    uid = await manager.start(
        TaskMode.AUTO_PROXY, {0: {"uid": "-", "children": {0: {"uid": str(sid)}}}}
    )
    run = manager.task_handler[uid]
    await asyncio.wait_for(run.accomplish.wait(), 3)
    script = run.task_info.script_list[0]
    assert script.status == "异常" and "该托管没有内建执行能力" in script.log
    assert [u.status for u in script.user_list] == ["等待", "等待"]


@pytest.mark.asyncio
async def test_plugin_unconfirmed_writer_stops_following_scripts(
    scheduler, monkeypatch
):
    """插件 L3 无法确认停写时与内置专项一样中止整个队列，后面的托管不再运行。"""
    from app.models.config import UserEntry
    from app.models.task import TaskMode
    from app.task.user_expander import UserExpander
    from app.utils.common.fluxdown_cli import FluxdownCancelUnconfirmed

    entered = []

    class Expander(UserExpander):
        async def main_task(self):
            entered.append(self.script_info.info.name)
            if self.script_info.info.name == "plugin":
                raise FluxdownCancelUnconfirmed("daemon may still write")
            self._entered = True

        def build_worker(self, user, config, *, device=None):
            raise NotImplementedError

    manager, scripts, _, _ = scheduler
    binding = {"game_id": "-", "device_id": "-"}
    sid, _ = await _plugin_script_world(scheduler, monkeypatch, Expander, binding)
    following = scripts.add(
        type(scripts[sid]), payload={"info": {"name": "following"}, "game": binding}
    )
    await scripts.commit()
    scripts[following].users.add(UserEntry, payload={"info": {"name": "account"}})
    await scripts[following].users.commit()
    uid = await manager.start(
        TaskMode.AUTO_PROXY,
        {
            0: {
                "uid": "-",
                "children": {0: {"uid": str(sid)}, 1: {"uid": str(following)}},
            }
        },
    )
    run = manager.task_handler[uid]
    await asyncio.wait_for(run.accomplish.wait(), 3)
    assert isinstance(run.error, FluxdownCancelUnconfirmed)
    assert run.task_info.status == "error"
    assert entered == ["plugin"]
    assert run.task_info.script_list[0].status == "异常"


@pytest.mark.asyncio
async def test_failed_preparation_and_restore_do_not_leave_device_occupied(monkeypatch):
    """准备和补偿恢复都失败时，下一轮仍可取得同台设备。"""
    from app.core import Config

    class PreparationControl(ExternalControl):
        fail_prepare = True

        async def _on_device_subscribed(self, device_uid, expect):
            if self.fail_prepare:
                raise ValueError("vendor preparation failed")

    games = ConfigCollection.build(GameEntry)
    await games.activate()
    game_uid = games.add(GameEntry, payload={"info": {"concurrent_execution": True}})
    await games.commit()
    game = games[game_uid]
    uid = game.devices.add(GameDeviceEntry)
    await game.devices.commit()
    _GameManager.create_control(config=game, control_class=PreparationControl)
    monkeypatch.setattr(Config, "GameConfig", games)
    manager = _GameManager()
    control, first = await manager.subscribe(game_uid, subscriber_id=uuid4())
    with pytest.raises(ValueError):
        await control.subscribe_device(first, uid, "first run")
    await manager.unsubscribe(first)
    control.fail_prepare = False
    assert isinstance(control, ExternalControl)
    control.fail_restore = False
    _, second = await manager.subscribe(game_uid, subscriber_id=uuid4())
    handle = await control.subscribe_device(second, uid, "next run")
    await handle.open()
    await manager.unsubscribe(second)
