"""设备按原生编号恢复绑定，删除整个游戏时成对清空显式选择。"""

import asyncio
from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

import pytest
import pytest_asyncio

from app.config import ConfigCollection, DualKeyCollection, collection, config_manager
from app.config.errors import ConfigAggregateError, DeletedNodeError
from app.core import Config, GameManager, Plugin
from app.core.config.upgrade import migrate_game_documents
from app.core.game_manager import _GameManager
from app.models.config import GeneralConfig, GeneralUserConfig
from app.models.config.managed_emulator import (
    ManagedEmulatorDevice,
    ManagedEmulatorEntry,
)
from app.task.game import acquire_configured_device
from app.task.general.registration import build_config_handler
from app.utils import UTC4, io
from tests.config_support import activate_config
from tests.support.emulator import ProbeControl, VendorBoundary, run_trigger
from tests.support.history import store as store
from tests.support.scheduler import create_runtime_tree


# 旧存档按配置类名定位游戏与设备，保留这两个序列化名称。
class LDPlayerDevice(ManagedEmulatorDevice):
    pass


class LDPlayerGame(ManagedEmulatorEntry):
    devices: DualKeyCollection[LDPlayerDevice] = collection(
        LDPlayerDevice, collection_type=DualKeyCollection
    )


@LDPlayerGame.connect(phase="runtime", group="info", field="path")
async def rebuild_on_path_change(sender, event):
    await GameManager.rebuild_control(sender)


@dataclass
class World:
    games: ConfigCollection
    game: LDPlayerGame
    kept: object
    removed: object
    script: GeneralConfig
    user: GeneralUserConfig
    vendor: VendorBoundary


def adapter_for(vendor):
    class Adapter(ProbeControl):
        async def refresh(self):
            # 通过公开集合操作同步设备，墓碑、通知及回滚均由框架执行。
            current = await vendor.getInfo(None)
            devices = self.config.devices
            async with config_manager.transaction():
                for device in list(devices.values()):
                    if device.info.index not in current:
                        devices.remove(device.uid)
                for index, info in current.items():
                    if devices.get(index) is None:
                        devices.add(
                            LDPlayerDevice,
                            payload={"info": {"index": index, "name": info.title}},
                        )
                await devices.commit()

        async def create_instance(self, name=None):
            index = await vendor.create_instance(name)
            await self.refresh()
            return self.config.devices[index].uid

        async def delete_instance(self, device_uid, *, ticket):
            self.check_subscription(device_uid, ticket)
            await vendor.delete_instance(self.config.devices[device_uid].info.index)
            await self.refresh()

    return Adapter


def install_collections(monkeypatch):
    games = ConfigCollection.build([LDPlayerGame])
    scripts = ConfigCollection.build([GeneralConfig])
    monkeypatch.setitem(config_manager._collections, "games", games)
    monkeypatch.setattr(Config, "GameConfig", games)
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    monkeypatch.setattr(Config, "PlanConfig", ConfigCollection.build())
    monkeypatch.setattr(
        Config, "_script_config_handlers", {GeneralConfig: build_config_handler()}
    )
    monkeypatch.setattr(Plugin, "script_types", {})
    return games, scripts


async def discovered_game(monkeypatch, tmp_path, vendor):
    """由控制器刷新发现设备，编号登记后保持同一 UUID。"""
    games, _ = install_collections(monkeypatch)
    await games.activate()
    executable = tmp_path / "ldconsole.exe"
    executable.touch()
    game_uid = games.add(LDPlayerGame, payload={"info": {"path": str(executable)}})
    await games.commit()
    game = games[game_uid]
    _GameManager.create_control(config=game, control_class=adapter_for(vendor))
    await game._control.refresh()
    return game


@pytest_asyncio.fixture
async def world(isolated_app_paths, tmp_path, monkeypatch):
    vendor = VendorBoundary()
    Adapter = adapter_for(vendor)
    games, scripts = install_collections(monkeypatch)
    executable = tmp_path / "ldconsole.exe"
    executable.touch()
    await games.activate()
    game_uid = games.add(LDPlayerGame, payload={"info": {"path": str(executable)}})
    await games.commit()
    game = games[game_uid]
    kept = game.devices.add(LDPlayerDevice, payload={"info": {"index": "0"}})
    removed = game.devices.add(
        LDPlayerDevice, payload={"info": {"index": "1", "slot": 1}}
    )
    await game.devices.commit()
    game.info.baselines = {
        str(kept): {"width": 1920, "height": 1080},
        str(removed): {"width": 1280, "height": 720},
    }
    await game.commit()
    _GameManager.create_control(config=game, control_class=Adapter)

    await scripts.activate()
    binding = {"game": {"game_id": str(game_uid), "device_id": str(removed)}}
    script_id = scripts.add(
        GeneralConfig, payload={**binding, "Game": {"Enabled": True}}
    )
    await scripts.commit()
    script = scripts[script_id]
    user_id = script.UserData.add(GeneralUserConfig, payload=binding)
    await script.UserData.commit()

    yield World(
        games,
        game,
        game.devices[kept],
        game.devices[removed],
        script,
        script.UserData[user_id],
        vendor,
    )


def assert_retained(owner, game, uid):
    assert owner.game.game_id == game.uid
    assert owner.game.device_id == uid
    assert owner.game.unavailable_reason == ""


@pytest.mark.asyncio
async def test_game_removal_clears_explicit_choices_atomically(world):
    from app.api.games import GameIdIn, delete_game

    script = world.script
    inherited = script.UserData.add(
        GeneralUserConfig, payload={"game": {"game_id": "@parent"}}
    )
    await script.UserData.commit()
    body = GameIdIn(gameId=world.game.uid)
    ticket = await world.user.lock_s()
    try:
        with pytest.raises(ConfigAggregateError):
            await delete_game(body)
        assert world.games.get(world.game.uid) is world.game
        for owner in (script, world.user):
            assert_retained(owner, world.game, world.removed.uid)
    finally:
        await world.user.unlock(ticket)
    await delete_game(body)
    assert world.game.uid not in world.games
    for owner in (script, world.user):
        assert owner.game.game_id == owner.game.device_id == "-"
    assert script.UserData[inherited].game.game_id == "@parent"


@pytest.mark.asyncio
async def test_deleting_instance_keeps_tombstone_and_bindings(world):
    from app.api.plugin import PluginGameDevicesIn, plugin_device_options

    game, removed_uid = world.game, world.removed.uid

    result = await run_trigger(world.removed, "delete_instance")

    assert result is not None and result.state == "succeeded", result
    # 条目留作墓碑占住槽位，但不再列出
    assert set(game.devices.keys()) == {world.kept.uid}
    assert (await game.devices.to_dict())["data"][str(removed_uid)]["info"]["tombstone"]
    options = await plugin_device_options(PluginGameDevicesIn(gameId=game.uid))
    assert [item.value for item in options.data] == [str(world.kept.uid)]
    assert str(world.kept.uid) in game.info.baselines
    # 设备消失只影响本次订阅，不改变原有选择。
    assert_retained(world.script, game, world.removed.uid)
    assert_retained(world.user, game, world.removed.uid)

    # 允许改绑到其他设备。
    await world.script.update(
        GeneralConfig.model_validate({"game": {"device_id": str(world.kept.uid)}})
    )
    assert world.script.game.device_id == world.kept.uid
    assert world.script.game.unavailable_reason == ""
    # 删掉的设备不再出现在设备列表里，也不能被选回来
    with pytest.raises(ConfigAggregateError):
        await world.user.update(
            GeneralUserConfig.model_validate({"game": {"device_id": str(removed_uid)}})
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("inherit", [False, True])
async def test_general_account_reports_removed_device_only_for_affected_account(
    world, inherit, tmp_path_factory, monkeypatch, store
):
    from types import SimpleNamespace

    from app.task.general.AutoProxy import AutoProxyTask
    from app.task.general.manager import GeneralManager

    monkeypatch.setattr("app.task.history_core.History", store)
    monkeypatch.setattr("app.task.general.AutoProxy.History", store)
    script = world.script
    external = tmp_path_factory.mktemp("script")
    (external / "script.py").touch()
    script.Script.ScriptPath = external / "script.py"
    script.Script.ConfigPath = external / "settings.json"
    script.Script.LogPath = external / "script.log"
    await script.commit()
    if inherit:
        world.user.game.game_id = "@parent"
        world.user.game.device_id = "-"
        await world.user.commit()
    else:
        script.game.device_id = world.kept.uid
        await script.commit()
    other = script.UserData.add(
        GeneralUserConfig,
        payload={
            "game": {"game_id": str(world.game.uid), "device_id": str(world.kept.uid)}
        },
    )
    await script.UserData.commit()
    world.game.devices.remove(world.removed.uid)
    await world.game.devices.commit()

    manager = SimpleNamespace(
        execution_mode="AutoProxy",
        script_info=SimpleNamespace(script_id=str(script.uid)),
    )
    assert await GeneralManager.check(manager) == "Pass"

    async def check(account, *, queued=False):
        root, info, task = await create_runtime_tree(
            script_id=str(script.uid), user_id=str(account.uid)
        )
        if queued:
            info._run_days = (root._schedule_day,)
        await info.set_current_index(0)
        ticket, handle = (
            await acquire_configured_device(
                account, subscriber_id=uuid4(), usage="通用账号预检"
            )
            if account.game.game_id != "@parent"
            else (None, None)
        )
        try:
            worker = AutoProxyTask(info, script, script.UserData, None)
            worker.device = handle
            if account is world.user:
                await worker.execution.run()
                return worker.check_result, task
            return await worker.check(), task
        finally:
            if handle is not None:
                await handle.release()
            if ticket is not None:
                await GameManager.unsubscribe(ticket)

    start = datetime.now(UTC4).date()
    # 达限的定时任务不需要设备，不得为它写失败历史。手动执行仍应报告设备失效。
    script.Run.ProxyTimesLimit = 1
    await script.commit()
    world.user.Data.ProxyTimes = 1
    world.user.Data.LastProxyDate = datetime.now(UTC4)
    await world.user.commit()
    reason, skipped = await check(world.user, queued=True)
    assert skipped.status == "跳过" and "上限" in reason
    reason, failed = await check(world.user)
    assert failed.status == "异常" and "设备已失效" in reason
    assert reason in failed.result
    accepted, following = await check(script.UserData[other])
    assert accepted == "Pass" and following.status == "等待"
    assert not world.game.is_locked
    days = await store.search(
        start_date=start, end_date=datetime.now(UTC4).date(), mode="DAILY"
    )
    (item,) = [
        i for day in days.values() for bucket in day.values() for i in bucket.index
    ]
    result = await store.get_detail(record_id=item.id)
    assert result.status == "error" and reason in result.message
    assert result.username == failed.info.name and not result.attachments


@pytest.mark.asyncio
async def test_failed_delete_trigger_keeps_bindings_and_baselines(world):
    world.vendor.fail_delete = True

    result = await run_trigger(world.removed, "delete_instance")

    assert result is not None and result.state == "failed", result
    assert set(world.game.info.baselines) == {
        str(world.kept.uid),
        str(world.removed.uid),
    }
    for owner in (world.script, world.user):
        assert owner.game.device_id == world.removed.uid
        assert owner.game.unavailable_reason == ""


@pytest.mark.asyncio
async def test_recreated_native_number_reuses_identity_after_deletion(world):
    """真实删除与创建入口复用同一原生编号的 UUID，原绑定恢复可用。"""
    from app.api.plugin import PluginGameDevicesIn, plugin_device_options

    game, removed_uid = world.game, world.removed.uid
    result = await run_trigger(world.removed, "delete_instance")

    assert result is not None and result.state == "succeeded", result

    result = await run_trigger(game, "create_instance")
    assert result is not None and result.state == "succeeded", result
    (new_uid,) = (
        device.uid for device in game.devices.values() if device.info.index == "1"
    )
    assert new_uid == removed_uid
    ticket, device = await acquire_configured_device(
        world.script, subscriber_id=uuid4(), usage="重新发现"
    )
    assert ticket is not None and device.device_uid == removed_uid
    await GameManager.unsubscribe(ticket)
    assert_retained(world.script, game, world.removed.uid)
    assert_retained(world.user, game, world.removed.uid)
    options = await plugin_device_options(PluginGameDevicesIn(gameId=game.uid))
    assert sorted(
        item.value for item in options.data if item.value is not None
    ) == sorted([str(world.kept.uid), str(new_uid)])


@pytest.mark.asyncio
async def test_tombstone_with_leftover_backup_is_not_recovery_pending(world):
    """墓碑带着恢复失败留下的备份时不报「待恢复」：列表里没有这一行可恢复。"""
    from app.api.games import GameGetIn, get_games

    game = world.game
    world.removed.session.backup = {"cpu": 4}
    game.devices.remove(world.removed.uid)
    await game.devices.commit()
    world.kept.session.backup = {"cpu": 2}
    await world.kept.commit()

    out = await get_games(GameGetIn(gameId=game.uid))

    pending = {
        uid
        for uid, device in out.model_dump()["data"][str(game.uid)]["devices"][
            "data"
        ].items()
        if device["ui"]["recovery_pending"]
    }
    assert str(world.removed.uid) not in pending
    assert str(world.kept.uid) in pending


@pytest.mark.asyncio
async def test_running_script_keeps_missing_device_after_release(world):
    """运行和收尾都保留设备选择。"""
    game = world.game
    world.vendor.instances.pop("1")
    locked, finish = asyncio.Event(), asyncio.Event()

    async def running_script():
        ticket = await world.script.lock_x(cascade=False)
        _, game_ticket = await GameManager.subscribe(game.uid, subscriber_id=uuid4())
        locked.set()
        try:
            await finish.wait()
        finally:
            await GameManager.unsubscribe(game_ticket)
            await world.script.unlock(ticket)

    runner = asyncio.create_task(running_script())
    try:
        await asyncio.wait_for(locked.wait(), timeout=2)
        game.devices.remove(world.removed.uid)
        await game.devices.commit()
        await GameManager.startup_maintenance()
        assert world.removed.uid not in game.devices
        assert world.user.game.device_id == world.removed.uid

        assert world.user.game.unavailable_reason == ""
    finally:
        finish.set()
        await asyncio.wait_for(runner, timeout=2)

    assert_retained(world.script, game, world.removed.uid)
    assert_retained(world.user, game, world.removed.uid)
    await GameManager.startup_maintenance()
    assert (await game.devices.to_dict())["data"][str(world.removed.uid)]["info"][
        "tombstone"
    ]
    assert_retained(world.script, game, world.removed.uid)
    assert_retained(world.user, game, world.removed.uid)


@pytest.mark.asyncio
async def test_delete_while_target_subscribed_keeps_idle_bindings(
    world,
):
    """同一安装下别的实例在跑时删除实例，留下墓碑和原绑定。"""
    game = world.game
    _, ticket = await GameManager.subscribe(game.uid, subscriber_id=uuid4())
    try:
        result = await run_trigger(world.removed, "delete_instance")

        assert result is not None and result.state == "succeeded", result
        assert (await game.devices.to_dict())["data"][str(world.removed.uid)]["info"][
            "tombstone"
        ]
        assert_retained(world.script, game, world.removed.uid)
        assert_retained(world.user, game, world.removed.uid)
    finally:
        await GameManager.unsubscribe(ticket)
    assert (await game.devices.to_dict())["data"][str(world.removed.uid)]["info"][
        "tombstone"
    ]


@pytest.mark.asyncio
async def test_missing_device_yields_no_subscription(world):
    """墓碑设备不申请订阅，用户继承意图不变。"""
    script, game = world.script, world.game
    await script.update(GeneralConfig.model_validate({"Game": {"Enabled": True}}))
    inherited_id = script.UserData.add(
        GeneralUserConfig, payload={"game": {"game_id": "@parent"}}
    )
    await script.UserData.commit()
    inherited = script.UserData[inherited_id]
    world.vendor.instances.pop("1")
    game.devices.remove(world.removed.uid)
    await game.devices.commit()

    ticket, device = await acquire_configured_device(
        script, subscriber_id=uuid4(), usage="test"
    )
    assert ticket is None and device is None
    assert script.game.unavailable_reason == ""
    await GameManager.startup_maintenance()

    assert (await game.devices.to_dict())["data"][str(world.removed.uid)]["info"][
        "tombstone"
    ]
    assert_retained(script, game, world.removed.uid)
    assert inherited.game.game_id == "@parent"
    for owner in (inherited, world.user):
        if owner.game.game_id == "@parent":
            assert script.game.device_id == world.removed.uid
        else:
            ticket, device = await acquire_configured_device(
                owner, subscriber_id=uuid4(), usage="test"
            )
            assert ticket is None and device is None


@pytest.mark.asyncio
async def test_upgraded_tombstone_binding_survives_startup(
    isolated_app_paths, tmp_path, monkeypatch
):
    """旧 Emulator 2.0 墓碑槽位迁移后保留设备编号和绑定。"""
    root = tmp_path / "upgrade"
    root.mkdir()
    console = root / "ldconsole.exe"
    console.touch()
    emulator, script_id, user_id = (str(uuid4()) for _ in range(3))
    slots = [
        {"slot": 1, "pathId": "ld", "nativeIndex": "0", "state": "active"},
        {"slot": 2, "pathId": "ld", "nativeIndex": "1", "state": "tombstone"},
    ]
    path = {"pathId": "ld", "type": "ldplayer", "installPath": str(console)}
    io.write_file(
        root / "emulators.yaml",
        {
            "order": [{"uid": emulator, "type": "EmulatorConfig"}],
            "data": {
                emulator: {
                    "Info": {"Type": "emulator2", "Paths": [path], "Slots": slots}
                }
            },
        },
    )
    io.write_file(
        root / "scripts.yaml",
        {
            "order": [{"uid": script_id, "type": "GeneralConfig"}],
            "data": {
                script_id: {
                    "Game": {"Enabled": True},
                    "Emulator": {"Id": emulator, "Index": "2"},
                    "UserData": {
                        "order": [{"uid": user_id, "type": "GeneralUserConfig"}],
                        "data": {user_id: {}},
                    },
                }
            },
        },
    )
    migrate_game_documents(root)

    games, scripts = install_collections(monkeypatch)
    vendor = VendorBoundary()
    vendor.instances = {"0": "kept"}
    await activate_config(games, root / "games.yaml")
    (game,) = games.values()
    _GameManager.create_control(config=game, control_class=adapter_for(vendor))
    await activate_config(scripts, root / "scripts.yaml")
    script = scripts[script_id]
    deleted = script.game.device_id
    assert script.game.game_id == game.uid
    assert (await game.devices.to_dict())["data"][str(deleted)]["info"]["tombstone"]

    await GameManager.startup_maintenance()

    assert (await game.devices.to_dict())["data"][str(deleted)]["info"]["tombstone"]
    assert len(game.devices) == 1
    assert_retained(script, game, deleted)
    assert script.UserData[user_id].game.game_id == "-"


def write_scripts(path, binding):
    """盘上一条托管：托管与一个账号指向 ``binding``，另一个账号继承托管。"""
    script_id, own_id, inherited_id = (str(uuid4()) for _ in range(3))
    io.write_file(
        path,
        {
            "order": [{"uid": script_id, "type": "GeneralConfig"}],
            "data": {
                script_id: {
                    "Game": {"Enabled": True},
                    "game": binding,
                    "UserData": {
                        "order": [
                            {"uid": own_id, "type": "GeneralUserConfig"},
                            {"uid": inherited_id, "type": "GeneralUserConfig"},
                        ],
                        "data": {own_id: {"game": binding}, inherited_id: {}},
                    },
                }
            },
        },
    )
    return script_id, own_id, inherited_id


async def load_on_startup(monkeypatch, path):
    """与正式启动一样：托管集合完整激活，随后执行启动维护。"""
    scripts = ConfigCollection.build([GeneralConfig])
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    await activate_config(scripts, path)
    await GameManager.startup_maintenance()
    return scripts


async def assert_loaded_with_device_uid(scripts, path, ids, game, uid):
    script_id, own_id, inherited_id = ids
    script = scripts[script_id]
    for owner in (script, script.UserData[own_id]):
        assert_retained(owner, game, uid)
        assert await acquire_configured_device(
            owner, subscriber_id=uuid4(), usage="test"
        ) == (None, None)
    assert script.UserData[inherited_id].game.game_id == "-"
    await config_manager.flush()
    saved = io.read_dict_file(path)["data"][script_id]
    assert saved["game"]["device_id"] == str(uid)
    assert saved["UserData"]["data"][own_id]["game"]["device_id"] == str(uid)
    before = path.read_bytes()
    await GameManager.startup_maintenance()
    await config_manager.flush()
    assert path.read_bytes() == before


@pytest.mark.asyncio
async def test_binding_to_removed_device_survives_reload(world, tmp_path, monkeypatch):
    """盘上托管绑定的实例已经删除：下次启动时托管照常读进来，
    绑定与墓碑都保留。"""
    game, removed_uid = world.game, world.removed.uid
    path = tmp_path / "dangling.yaml"
    ids = write_scripts(path, {"game_id": str(game.uid), "device_id": str(removed_uid)})

    async def delete_instance():
        result = await run_trigger(world.removed, "delete_instance")
        assert result is not None and result.state == "succeeded", result
        assert (await game.devices.to_dict())["data"][str(removed_uid)]["info"][
            "tombstone"
        ]

    await delete_instance()
    scripts = await load_on_startup(monkeypatch, path)

    await assert_loaded_with_device_uid(scripts, path, ids, game, removed_uid)
    assert (await game.devices.to_dict())["data"][str(removed_uid)]["info"]["tombstone"]


@pytest.mark.asyncio
async def test_binding_to_missing_game_target_still_loads_unbound(
    world, tmp_path, monkeypatch
):
    """盘上绑定指向已不存在的游戏目标：照删除整个目标的口径清空绑定，托管照常读进来。"""
    path = tmp_path / "missing-game.yaml"
    script_id, own_id, _ = write_scripts(
        path, {"game_id": str(uuid4()), "device_id": str(uuid4())}
    )

    scripts = await load_on_startup(monkeypatch, path)

    script = scripts[script_id]
    for owner in (script, script.UserData[own_id]):
        assert owner.game.game_id == "-"
        assert owner.game.device_id == "-"
        assert owner.game.unavailable_reason == ""
    await config_manager.flush()
    saved = io.read_dict_file(path)["data"][script_id]["game"]
    assert saved["game_id"] == "-" and saved["device_id"] == "-"


@pytest.mark.asyncio
async def test_user_save_still_rejects_missing_device_or_target(world):
    """加载放行不放松保存：用户选不存在的设备或目标仍被拒绝，原绑定不变。"""
    script, game = world.script, world.game
    with pytest.raises(ConfigAggregateError):
        await script.update(
            GeneralConfig.model_validate(
                {"game": {"game_id": str(game.uid), "device_id": str(uuid4())}}
            )
        )
    assert script.game.game_id == game.uid
    assert script.game.device_id == world.removed.uid
    with pytest.raises(ConfigAggregateError):
        await script.update(
            GeneralConfig.model_validate(
                {"game": {"game_id": str(uuid4()), "device_id": str(world.kept.uid)}}
            )
        )
    assert script.game.device_id == world.removed.uid


@pytest.mark.asyncio
async def test_startup_keeps_missing_device_even_after_unlock(
    world, tmp_path, monkeypatch
):
    """启动维护不能因托管解锁而清除 UID。"""
    game, removed_uid = world.game, world.removed.uid
    result = await run_trigger(world.removed, "delete_instance")
    assert result is not None and result.state == "succeeded", result
    path = tmp_path / "running.yaml"
    script_id, own_id, _ = write_scripts(
        path, {"game_id": str(game.uid), "device_id": str(removed_uid)}
    )
    scripts = ConfigCollection.build([GeneralConfig])
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    await activate_config(scripts, path)
    script = scripts[script_id]
    locked, finish = asyncio.Event(), asyncio.Event()

    async def running_script():
        ticket = await script.lock_x(cascade=False)
        locked.set()
        try:
            await finish.wait()
        finally:
            await script.unlock(ticket)

    runner = asyncio.create_task(running_script())
    try:
        await asyncio.wait_for(locked.wait(), timeout=2)
        await GameManager.startup_maintenance()
        assert script.game.device_id == removed_uid
        assert script.UserData[own_id].game.device_id == removed_uid
    finally:
        finish.set()
        await asyncio.wait_for(runner, timeout=2)

    await GameManager.startup_maintenance()
    assert_retained(script, game, removed_uid)
    assert_retained(script.UserData[own_id], game, removed_uid)


@pytest.mark.asyncio
@pytest.mark.parametrize("fail_refresh", [False, True])
async def test_rebuild_refresh_keeps_target_locked_without_blocking_other_config(
    world, tmp_path, fail_refresh
):
    """慢 CLI 在成功收尾中运行；其它配置可提交，失败也不撤回已保存的路径。"""
    entered, release = asyncio.Event(), asyncio.Event()

    class SlowControl(type(world.game._control)):
        async def refresh(self):
            entered.set()
            await release.wait()
            await super().refresh()

    game = world.game
    previous = _GameManager.create_control(config=game, control_class=SlowControl)
    path = tmp_path / "replacement" / "ldconsole.exe"
    path.parent.mkdir()
    path.touch()
    world.vendor.fail_query = fail_refresh
    saving = asyncio.create_task(
        GameManager.update(game.uid, {"info": {"path": str(path)}})
    )

    async def edit_other():
        world.script.Info.Name = "saved while device discovery waits"
        await world.script.commit()

    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        assert game.info.path == path
        assert game._control is not previous and game.is_locked
        assert not saving.done()
        with pytest.raises(ValueError):
            await _GameManager().subscribe(game.uid, subscriber_id=uuid4())
        await asyncio.wait_for(asyncio.create_task(edit_other()), timeout=2)
        assert world.script.Info.Name == "saved while device discovery waits"
    finally:
        release.set()
        await asyncio.wait_for(saving, timeout=2)
    assert game.info.path == path
    assert game._control is not previous
    assert not game.is_locked


@pytest.mark.asyncio
async def test_same_index_replacement_waits_for_original_device_release(world):
    """即使从未保存基准，同号新实例也不能拿旧票跳过订阅期的设备准备。"""
    game, uid = world.game, world.removed.uid
    game.info.baselines = {}
    await game.commit()
    control, ticket = await GameManager.subscribe(game.uid, subscriber_id=uuid4())
    try:
        await control.subscribe_device(ticket, uid, "正在使用旧实例")
        world.vendor.instances.pop("1")
        await control.refresh()
        assert uid not in game.devices
        world.vendor.instances["1"] = "replacement"
        with pytest.raises(ConfigAggregateError, match="使用"):
            await control.refresh()
        assert uid not in game.devices
        assert world.kept.uid in game.devices
    finally:
        await GameManager.unsubscribe(ticket)

    await control.refresh()
    assert game.devices[uid].info.name == "replacement"
    assert control.device_usage(uid) is None
    assert_retained(world.user, game, uid)


@pytest.mark.asyncio
async def test_complete_refresh_clears_backup_once_and_revives_same_device(world):
    """外部删除首次完整枚举后清理；重复枚举不重复通知，恢复同号保留 UUID 并使用全新配置。"""
    removed = world.removed
    removed.session.backup = {"cpu": 8}
    await removed.commit()
    seen = []

    async def notified(sender, event):
        seen.append(event.uid)

    type(world.game.devices).connect(notified, kind="remove")
    try:
        world.vendor.instances.pop("1")
        await world.game._control.refresh()
        await world.game._control.refresh()
        assert (await world.game.devices.to_dict())["data"][str(removed.uid)] == {
            "info": {"index": "1", "tombstone": True}
        }
        assert seen == [removed.uid]
        assert_retained(world.script, world.game, removed.uid)
        assert_retained(world.user, world.game, removed.uid)
        world.vendor.instances["1"] = "replacement"
        await world.game._control.refresh()
        revived = world.game.devices[removed.uid]
        assert not revived.info.tombstone
        assert revived.session.backup == {}
        assert_retained(world.script, world.game, removed.uid)
    finally:
        type(world.game.devices).disconnect(notified, kind="remove")


@pytest.mark.asyncio
async def test_failed_removal_event_rolls_back_device_and_bindings(world):
    """删除通知失败时同时回退设备标记、绑定和临时材料。"""
    removed = world.removed
    removed.session.backup = {"cpu": 8}
    await removed.commit()
    world.vendor.instances.pop("1")

    async def reject(sender, event):
        raise ValueError("binding cleanup failed")

    type(world.game.devices).connect(reject, kind="remove")
    try:
        with pytest.raises(ConfigAggregateError):
            await world.game._control.refresh()
        assert not removed.info.tombstone
        assert removed.session.backup == {"cpu": 8}
        assert world.script.game.device_id == removed.uid
        assert world.user.game.device_id == removed.uid
    finally:
        type(world.game.devices).disconnect(reject, kind="remove")
    await world.game._control.refresh()
    assert (await world.game.devices.to_dict())["data"][str(removed.uid)] == {
        "info": {"index": "1", "tombstone": True}
    }
    assert_retained(world.user, world.game, removed.uid)


@pytest.mark.asyncio
async def test_managed_base_device_emits_deletion_once_without_affecting_other_game(
    world,
):
    """插件直接使用受控设备基类时，也必须清理临时材料并发出一次删除通知。"""
    from app.models.config.managed_emulator import (
        ManagedEmulatorDevice,
        ManagedEmulatorEntry,
    )

    world.games.add_type(ManagedEmulatorEntry)
    await world.games.commit()
    game_uid = world.games.add(ManagedEmulatorEntry)
    await world.games.commit()
    game = world.games[game_uid]
    uid = game.devices.add(ManagedEmulatorDevice)
    await game.devices.commit()
    device = game.devices[uid]
    device.session.backup = {"cpu": 4}
    await device.commit()
    seen = []

    async def notified(sender, event):
        seen.append((sender.parent.uid, event.uid))

    type(game.devices).connect(notified, kind="remove")
    try:
        game.devices.remove(uid)
        await game.devices.commit()
        with pytest.raises((KeyError, DeletedNodeError)):
            game.devices.remove(uid)
        assert (await game.devices.to_dict())["data"][str(uid)] == {
            "info": {"index": device.info.index, "tombstone": True}
        }
        assert seen == [(game_uid, uid)]
        assert world.script.game.device_id == world.removed.uid
    finally:
        type(game.devices).disconnect(notified, kind="remove")
