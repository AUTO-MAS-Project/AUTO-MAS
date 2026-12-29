"""已引用的设备拒绝删除，未引用的设备按原生编号保留身份。"""

import asyncio
from dataclasses import dataclass
from uuid import uuid4

import pytest
import pytest_asyncio

from app.config import ConfigCollection, DualKeyCollection, collection, config_manager
from app.config.errors import ConfigAggregateError, DeletedNodeError
from app.core import Config, GameManager, Plugin
from app.core.config.upgrade import migrate_game_documents
from app.core.game_manager import _GameManager
from app.models.config import GeneralConfig, GeneralUserConfig
from app.models.config.game import DEVICE_DELETED_REASON
from app.models.config.managed_emulator import (
    ManagedEmulatorDevice,
    ManagedEmulatorEntry,
)
from app.task.game import acquire_configured_device
from app.task.general.registration import build_config_handler
from app.utils import io
from tests.config_support import activate_config
from tests.support.emulator import ProbeControl, VendorBoundary, run_trigger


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


def assert_cleared(owner, game):
    assert owner.game.game_id == game.uid
    assert owner.game.device_id == "-"
    assert owner.game.unavailable_reason == DEVICE_DELETED_REASON


@pytest.mark.asyncio
async def test_worker_does_not_clear_bindings_for_unmounted_games(world, monkeypatch):
    """分身归还设备时，本轮尚未挂载的其他渠道仍须保留原选择。"""
    from app.core import Config

    monkeypatch.setattr("app.core.game_manager.is_worker", lambda: True)
    monkeypatch.setattr(Config, "GameConfig", {})
    await _GameManager().repair_dangling_bindings()
    for owner in (world.script, world.user):
        assert owner.game.game_id == world.game.uid
        assert owner.game.device_id == world.removed.uid


async def unbind(world):
    for owner in (world.script, world.user):
        owner.game.device_id = "-"
        await owner.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["script", "account"])
async def test_referenced_instance_blocks_delete_and_refresh(world, source):
    """即使托管空闲，任意一级的引用也应阻止厂商删除与刷新移除。"""
    game, uid = world.game, world.removed.uid
    owner, other = (
        (world.script, world.user) if source == "script" else (world.user, world.script)
    )
    other.game.device_id = world.kept.uid
    await other.commit()
    before = await game.devices.to_dict()
    result = await run_trigger(world.removed, "delete_instance")
    assert result is not None and result.state == "failed", result
    assert "引用" in (result.message or "")
    assert "1" in world.vendor.instances

    # 厂商已移除两台实例。第一台没有引用也要随整笔刷新回滚。
    other.game.device_id = "-"
    await other.commit()
    world.vendor.instances.clear()
    with pytest.raises(ConfigAggregateError, match="引用"):
        await game._control.refresh()
    result = await run_trigger(game, "refresh")
    assert result is not None and result.state == "failed", result
    assert "引用" in (result.message or "")
    assert await game.devices.to_dict() == before
    assert set(game.info.baselines) == {str(world.kept.uid), str(uid)}
    assert owner.game.device_id == uid and owner.game.unavailable_reason == ""
    await unbind(world)
    await game._control.refresh()
    assert not len(game.devices) and not game.info.baselines


@pytest.mark.asyncio
async def test_game_removal_rejects_target_only_reference(world):
    from app.api.games import GameIdIn, delete_game

    await unbind(world)
    game = world.game
    with pytest.raises((ValueError, ConfigAggregateError), match="引用"):
        await delete_game(GameIdIn(gameId=game.uid))
    world.games.remove(game.uid)
    with pytest.raises(ConfigAggregateError, match="引用"):
        await world.games.commit()
    assert world.games[game.uid] is game
    for owner in (world.script, world.user):
        assert owner.game.game_id == game.uid
        owner.game.game_id = "-"
        await owner.commit()
    await delete_game(GameIdIn(gameId=game.uid))
    assert game.uid not in world.games


@pytest.mark.asyncio
async def test_plugin_narrowed_game_ref_still_prevents_removal(world):
    """专项重声明 ref 收窄候选时，不能回退为删除时清空选择的默认行为。"""
    from typing import Annotated, Literal
    from uuid import UUID

    from pydantic import Field

    from app.config import ref
    from app.models.config import ScriptEntry
    from app.models.config.game_binding import GameBinding

    class Target(GameBinding):
        game_id: Annotated[
            UUID | Literal["-"], ref("games", default="-", entry_types=(LDPlayerGame,))
        ] = Field(default="-")

    class Adapter(ScriptEntry):
        game: Target = Field(default_factory=Target)

    for owner in (world.script, world.user):
        owner.game.game_id = owner.game.device_id = "-"
        await owner.commit()
    scripts = Config.ScriptConfig
    scripts.add_type(Adapter)
    await scripts.commit()
    uid = scripts.add(Adapter, payload={"game": {"game_id": str(world.game.uid)}})
    await scripts.commit()
    world.games.remove(world.game.uid)
    with pytest.raises(ConfigAggregateError, match="引用"):
        await world.games.commit()
    assert scripts[uid].game.game_id == world.game.uid
    assert world.games[world.game.uid] is world.game


@pytest.mark.asyncio
async def test_deleting_unreferenced_instance_keeps_tombstone(world):
    from app.api.plugin import PluginGameDevicesIn, plugin_device_options

    game, removed_uid = world.game, world.removed.uid
    await unbind(world)
    world.script.game.device_id = world.kept.uid
    await world.script.commit()
    result = await run_trigger(world.removed, "delete_instance")
    assert result is not None and result.state == "succeeded", result
    assert set(game.devices.keys()) == {world.kept.uid}
    assert (await game.devices.to_dict())["data"][str(removed_uid)]["info"]["tombstone"]
    options = await plugin_device_options(PluginGameDevicesIn(gameId=game.uid))
    assert [item.value for item in options.data] == [str(world.kept.uid)]
    assert set(game.info.baselines) == {str(world.kept.uid)}
    assert world.script.game.device_id == world.kept.uid
    assert world.user.game.game_id == game.uid and world.user.game.device_id == "-"
    with pytest.raises(ConfigAggregateError):
        await world.user.update(
            GeneralUserConfig.model_validate({"game": {"device_id": str(removed_uid)}})
        )


@pytest.mark.asyncio
async def test_failed_delete_trigger_keeps_baselines_and_allows_binding_again(world):
    await unbind(world)
    world.vendor.fail_delete = True
    result = await run_trigger(world.removed, "delete_instance")
    assert result is not None and result.state == "failed", result
    assert result.error_code == "RuntimeError"
    assert set(world.game.info.baselines) == {
        str(world.kept.uid),
        str(world.removed.uid),
    }
    world.user.game.device_id = world.removed.uid
    await world.user.commit()
    assert world.user.game.device_id == world.removed.uid


@pytest.mark.asyncio
async def test_recreated_native_number_reuses_identity_after_deletion(world):
    """真实删除与创建入口复用同一原生编号的 UUID，旧绑定保持清空。"""
    from app.api.plugin import PluginGameDevicesIn, plugin_device_options

    game, removed_uid = world.game, world.removed.uid
    await unbind(world)
    result = await run_trigger(world.removed, "delete_instance")

    assert result is not None and result.state == "succeeded", result

    result = await run_trigger(game, "create_instance")
    assert result is not None and result.state == "succeeded", result
    (new_uid,) = (
        device.uid for device in game.devices.values() if device.info.index == "1"
    )
    assert new_uid == removed_uid
    assert world.script.game.device_id == world.user.game.device_id == "-"
    assert (
        not world.script.game.unavailable_reason
        and not world.user.game.unavailable_reason
    )
    options = await plugin_device_options(PluginGameDevicesIn(gameId=game.uid))
    assert sorted(
        item.value for item in options.data if item.value is not None
    ) == sorted([str(world.kept.uid), str(new_uid)])


@pytest.mark.asyncio
async def test_tombstone_with_leftover_backup_is_not_recovery_pending(world):
    """墓碑带着恢复失败留下的备份时不报「待恢复」：列表里没有这一行可恢复。"""
    from app.api.games import GameGetIn, get_games

    game = world.game
    await unbind(world)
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
@pytest.mark.parametrize("key", ["handle", "uuid", "index"])
async def test_subscription_cannot_delete_referenced_device(world, key):
    """从任务凭证发起删除同样不得调用厂商，退订也不能改写引用。"""
    control, ticket = await GameManager.subscribe(world.game.uid, subscriber_id=uuid4())
    try:
        device = await control.subscribe_device(ticket, world.removed.uid, "测试")
        with pytest.raises(ValueError, match="引用"):
            if key == "handle":
                await device.delete_instance()
            else:
                uid = device.device_uid if key == "uuid" else world.removed.info.index
                await control.delete_instance(uid, ticket=ticket)
    finally:
        await GameManager.unsubscribe(ticket)
    assert "1" in world.vendor.instances
    assert world.script.game.device_id == world.user.game.device_id == world.removed.uid


@pytest.mark.asyncio
async def test_inherited_vendor_delete_still_checks_references(world):
    """兼容删除实现来自混入类的旧插件。"""

    class VendorRemoval:
        async def delete_instance(self, device_uid, *, ticket):
            await world.vendor.delete_instance(
                self.config.devices[device_uid].info.index
            )

    class VendorControl(VendorRemoval, type(world.game._control)):
        pass

    GameManager.create_control(config=world.game, control_class=VendorControl)
    result = await run_trigger(world.removed, "delete_instance")
    assert result is not None and result.state == "failed" and "引用" in result.message
    assert "1" in world.vendor.instances


@pytest.mark.asyncio
async def test_cannot_bind_device_while_vendor_is_deleting(world, monkeypatch):
    """慢速厂商删除期间允许选择别的设备，禁止建立指向正在删除的实例的新引用。"""
    await unbind(world)
    entered, finish = asyncio.Event(), asyncio.Event()
    remove = world.vendor.delete_instance

    async def delayed(index):
        entered.set()
        await finish.wait()
        await remove(index)

    monkeypatch.setattr(world.vendor, "delete_instance", delayed)
    deleting = asyncio.create_task(
        run_trigger(world.removed, "delete_instance", timeout=5)
    )
    try:
        await asyncio.wait_for(entered.wait(), 2)
        async with asyncio.timeout(2):
            world.user.game.device_id = world.removed.uid
            with pytest.raises(ConfigAggregateError, match="正在删除"):
                await world.user.commit()
            world.user.game.device_id = world.kept.uid
            await world.user.commit()
    finally:
        finish.set()
        result = await deleting
    assert result is not None and result.state == "succeeded", result
    assert world.user.game.device_id == world.kept.uid
    assert world.removed.uid not in world.game.devices


@pytest.mark.asyncio
async def test_unbound_sibling_can_be_deleted_during_subscription(world):
    game = world.game
    await unbind(world)
    world.script.game.device_id = world.kept.uid
    await world.script.commit()
    control, ticket = await GameManager.subscribe(game.uid, subscriber_id=uuid4())
    try:
        await control.subscribe_device(ticket, world.kept.uid, "测试")
        result = await run_trigger(world.removed, "delete_instance")
        assert result is not None and result.state == "succeeded", result
        assert world.removed.uid not in game.devices
    finally:
        await GameManager.unsubscribe(ticket)
    assert world.script.game.device_id == world.kept.uid
    assert set(game.info.baselines) == {str(world.kept.uid)}


@pytest.mark.asyncio
async def test_upgraded_tombstone_binding_becomes_device_deleted_on_startup(
    isolated_app_paths, tmp_path, monkeypatch
):
    """旧 Emulator 2.0 墓碑槽位经升级迁移成墓碑设备，启动维护后绑定改为「设备已删除」。"""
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
    assert_cleared(script, game)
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


@pytest.mark.asyncio
async def test_discovery_before_scripts_load_may_add_but_not_remove_devices(
    world, tmp_path, monkeypatch
):
    """冷启动的游戏刷新先于托管载入，尚未读到的引用同样受保护。"""
    path = tmp_path / "scripts.yaml"
    game, device = world.game, world.removed
    sid, uid, _ = write_scripts(
        path, {"game_id": str(game.uid), "device_id": str(device.uid)}
    )
    scripts = ConfigCollection.build([GeneralConfig], file=path)
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    world.vendor.instances["2"] = "new"
    await game._control.refresh()
    assert "2" in game.devices
    result = await run_trigger(device, "delete_instance")
    assert (
        result is not None
        and result.state == "failed"
        and "1" in world.vendor.instances
    )
    world.vendor.instances.pop("1")
    with pytest.raises(ConfigAggregateError, match="加载"):
        await game._control.refresh()
    await scripts.activate(fast_init=True)
    await GameManager.startup_maintenance()
    assert game.devices[device.uid] is device
    assert (
        scripts[sid].game.device_id
        == scripts[sid].UserData[uid].game.device_id
        == device.uid
    )
    with pytest.raises(ConfigAggregateError, match="引用"):
        await game._control.refresh()


async def load_on_startup(monkeypatch, path):
    """与正式启动一样：托管集合完整激活，随后执行启动维护。"""
    scripts = ConfigCollection.build([GeneralConfig])
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    await activate_config(scripts, path)
    await GameManager.startup_maintenance()
    return scripts


async def assert_run_refused(script, owner, reason):
    selected = script if owner is None or owner.game.game_id == "@parent" else owner
    ticket, device = await acquire_configured_device(
        selected, subscriber_id=uuid4(), usage="test"
    )
    assert ticket is None and device is None
    if selected.game.game_id != "-":
        assert reason in selected.game.unavailable_reason


async def assert_loaded_as_device_deleted(scripts, path, ids, game):
    """托管照常读进来，绑定在内存与盘上都是「设备已删除」，运行被拒；再跑一遍不改动。"""
    script_id, own_id, inherited_id = ids
    script = scripts[script_id]
    own, inherited = script.UserData[own_id], script.UserData[inherited_id]
    assert_cleared(script, game)
    assert_cleared(own, game)
    assert inherited.game.game_id == "-"
    await config_manager.flush()
    saved = io.read_dict_file(path)["data"][script_id]
    assert saved["game"]["device_id"] == "-"
    assert saved["game"]["unavailable_reason"] == DEVICE_DELETED_REASON
    for owner in (None, own, inherited):
        await assert_run_refused(script, owner, DEVICE_DELETED_REASON)

    # 再跑一遍不再改动任何东西
    before = path.read_bytes()
    await GameManager.startup_maintenance()
    await config_manager.flush()
    assert path.read_bytes() == before
    assert_cleared(own, game)


@pytest.mark.asyncio
async def test_binding_to_removed_device_still_loads_as_device_deleted(
    world, tmp_path, monkeypatch
):
    """盘上托管绑定的实例已经删除：下次启动时托管照常读进来，
    绑定改为「设备已删除」，墓碑仍在。"""
    game, removed_uid = world.game, world.removed.uid
    path = tmp_path / "dangling.yaml"
    ids = write_scripts(path, {"game_id": str(game.uid), "device_id": str(removed_uid)})

    async def delete_instance():
        await unbind(world)
        result = await run_trigger(world.removed, "delete_instance")
        assert result is not None and result.state == "succeeded", result
        assert (await game.devices.to_dict())["data"][str(removed_uid)]["info"][
            "tombstone"
        ]

    await delete_instance()
    scripts = await load_on_startup(monkeypatch, path)

    await assert_loaded_as_device_deleted(scripts, path, ids, game)
    assert (await game.devices.to_dict())["data"][str(removed_uid)]["info"]["tombstone"]


@pytest.mark.asyncio
async def test_binding_to_missing_game_target_still_loads_unbound(
    world, tmp_path, monkeypatch
):
    """盘上绑定指向已不存在的游戏目标：修复旧存档悬空引用，托管照常读进来。"""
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
async def test_dangling_binding_of_running_script_waits(world, tmp_path, monkeypatch):
    """托管正在运行时不改它的绑定，写不进去就留到下次。"""
    game, removed_uid = world.game, world.removed.uid
    await unbind(world)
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
    assert_cleared(script, game)
    assert_cleared(script.UserData[own_id], game)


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
async def test_complete_refresh_clears_backup_once_and_revives_same_device(world):
    """无引用时重复枚举不重复通知，恢复同号保留 UUID 并使用全新配置。"""
    await unbind(world)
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
        assert world.user.game.device_id == "-"
        world.vendor.instances["1"] = "replacement"
        await world.game._control.refresh()
        revived = world.game.devices[removed.uid]
        assert not revived.info.tombstone
        assert revived.session.backup == {}
        assert world.script.game.device_id == "-"
    finally:
        type(world.game.devices).disconnect(notified, kind="remove")


@pytest.mark.asyncio
async def test_failed_removal_event_rolls_back_device_and_bindings(world):
    """其他删除通知失败时同时回退设备标记、基准设置和临时材料。"""
    await unbind(world)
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
        assert str(removed.uid) in world.game.info.baselines
    finally:
        type(world.game.devices).disconnect(reject, kind="remove")
    await world.game._control.refresh()
    assert (await world.game.devices.to_dict())["data"][str(removed.uid)] == {
        "info": {"index": "1", "tombstone": True}
    }
    assert str(removed.uid) not in world.game.info.baselines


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
