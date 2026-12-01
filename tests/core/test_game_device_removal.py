"""按原生编号保留设备身份，删除时解除绑定，恢复编号时不接回旧引用。"""

import asyncio
from dataclasses import dataclass
from uuid import uuid4

import pytest
import pytest_asyncio

from app.config import ConfigCollection, config_manager
from app.config.errors import ConfigAggregateError, DeletedNodeError
from app.core import Config, GameManager, Plugin
from app.core.config.game_upgrade import migrate_game_documents
from app.core.game_manager import _GameManager
from app.models.config import GeneralConfig, GeneralUserConfig
from app.models.config.game import DEVICE_DELETED_REASON
from app.models.emulator import DeviceInfo, DeviceStatus
from app.models.task import TaskScriptItem
from app.task.game import GameSession
from app.task.general.registration import build_config_handler
from app.utils import io
from tests.config_support import activate_config

control_module = pytest.importorskip("ldplayer_adapter.control")
from ldplayer_adapter.config import LDPlayerDevice, LDPlayerGame  # noqa: E402


class VendorBoundary:
    """替换雷电控制台进程边界，其余走真实适配插件。"""

    def __init__(self):
        self.deleted: list[str] = []
        self.fail_delete = False
        self.fail_query = False
        self.instances = {"0": "kept", "1": "removed"}

    async def delete_instance(self, index):
        if self.fail_delete:
            raise RuntimeError("ldconsole remove failed")
        self.deleted.append(index)
        self.instances.pop(index, None)

    async def create_instance(self, name):
        """与厂商控制台一样取最小的空闲原生编号。"""
        index = next(
            str(i)
            for i in range(len(self.instances) + 1)
            if str(i) not in self.instances
        )
        self.instances[index] = name or "new"
        return index

    async def getInfo(self, index):
        if self.fail_query:
            raise RuntimeError("device enumeration failed")
        return {
            key: DeviceInfo(title, DeviceStatus.OFFLINE, "")
            for key, title in self.instances.items()
        }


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
    class Adapter(control_module.Control):
        async def set_block_ad(self, enabled):
            pass

        async def build_backend(self, policy):
            return vendor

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
    """由真实适配插件刷新发现设备，编号登记后保持同一 UUID。"""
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
    script_id = scripts.add(GeneralConfig, payload=binding)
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


async def run_trigger(entry, field_name):
    """经真实配置触发器执行，与界面按钮走同一条路径。"""
    from app.config.core.manager import ConfigManager
    from app.core.background_tasks import BackgroundTaskRegistry

    background = BackgroundTaskRegistry()
    dispatcher = ConfigManager()
    dispatcher.initialize_triggers(background, max_running=2)
    try:
        task = dispatcher.submit_trigger(
            entry, group="action", field=field_name, value=True
        )
        assert task is not None
        group = background.get_group("config-triggers")
        assert group is not None
        assert await group.drain(2)
        return dispatcher.trigger_result(task)
    finally:
        await dispatcher.shutdown_triggers()
        await background.shutdown(timeout=2)


def assert_cleared(owner, game):
    assert owner.game.game_id == game.uid
    assert owner.game.device_id == "-"
    assert owner.game.unavailable_reason == DEVICE_DELETED_REASON


@pytest.mark.asyncio
async def test_deleting_instance_keeps_tombstone_and_clears_bindings(world):
    from app.api.plugin import PluginGameDevicesIn, plugin_device_options

    game, removed_uid = world.game, world.removed.uid

    result = await run_trigger(world.removed, "delete_instance")

    assert result is not None and result.state == "succeeded", result
    assert world.vendor.deleted == ["1"]
    # 条目留作墓碑占住槽位，但不再列出
    assert set(game.devices.keys()) == {world.kept.uid}
    assert (await game.devices.to_dict())["data"][str(removed_uid)]["info"]["tombstone"]
    options = await plugin_device_options(PluginGameDevicesIn(gameId=game.uid))
    assert [item.value for item in options.data] == [str(world.kept.uid)]
    assert str(world.kept.uid) in game.info.baselines
    # 托管级与账号级绑定保留所选目标，只清空设备并写明原因
    assert_cleared(world.script, game)
    assert_cleared(world.user, game)

    # 重新选定设备即视为已处理，原因随之消失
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
async def test_failed_vendor_delete_keeps_device_and_bindings(world):
    world.vendor.fail_delete = True

    result = await run_trigger(world.removed, "delete_instance")

    assert result is not None and result.state == "failed", result
    removed = world.game.devices[world.removed.uid]
    assert not removed.info.tombstone
    assert set(world.game.info.baselines) == {
        str(world.kept.uid),
        str(world.removed.uid),
    }
    for owner in (world.script, world.user):
        assert owner.game.device_id == world.removed.uid
        assert owner.game.unavailable_reason == ""


@pytest.mark.asyncio
async def test_recreated_native_number_reuses_identity_after_deletion(world):
    """真实删除与创建入口复用同一原生编号的 UUID，旧绑定保持清空。"""
    from app.api.plugin import PluginGameDevicesIn, plugin_device_options

    game, removed_uid = world.game, world.removed.uid
    result = await run_trigger(world.removed, "delete_instance")

    assert result is not None and result.state == "succeeded", result
    assert world.vendor.deleted == ["1"]
    assert (await game.devices.to_dict())["data"][str(removed_uid)]["info"]["tombstone"]
    assert_cleared(world.script, game)
    assert_cleared(world.user, game)

    result = await run_trigger(game, "create_instance")
    assert result is not None and result.state == "succeeded", result
    (new_uid,) = (
        device.uid for device in game.devices.values() if device.info.index == "1"
    )
    assert new_uid == removed_uid
    assert_cleared(world.script, game)
    assert_cleared(world.user, game)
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
async def test_existing_tombstone_stays_hidden(world):
    from app.api.plugin import PluginGameDevicesIn, plugin_device_options

    game = world.game
    # 旧版适配或升级迁移留下的墓碑：厂商侧实例已不在
    world.vendor.instances.pop("1")
    game.devices.remove(world.removed.uid)
    await game.devices.commit()

    manager = _GameManager()
    _, ticket = await manager.subscribe(game.uid)
    try:
        # 目标正被会话订阅：不在运行中途改设备与绑定，只是不再当作可用设备
        assert world.removed.uid not in game.devices
        assert_cleared(world.script, game)
        options = await plugin_device_options(PluginGameDevicesIn(gameId=game.uid))
        assert [item.value for item in options.data] == [str(world.kept.uid)]
        with pytest.raises(ConfigAggregateError):
            await world.script.update(
                GeneralConfig.model_validate(
                    {"game": {"device_id": str(world.removed.uid)}}
                )
            )
    finally:
        await manager.unsubscribe(ticket)

    await GameManager.startup_maintenance()

    assert (await game.devices.to_dict())["data"][str(world.removed.uid)]["info"][
        "tombstone"
    ]
    assert_cleared(world.script, game)
    assert_cleared(world.user, game)
    # 再次刷新不再改动任何东西，墓碑仍在
    result = await run_trigger(game, "refresh")
    assert result is not None and result.state == "succeeded", result
    assert (await game.devices.to_dict())["data"][str(world.removed.uid)]["info"][
        "tombstone"
    ]
    assert len(game.devices) == 1
    assert_cleared(world.user, game)


@pytest.mark.asyncio
async def test_running_script_clears_deleted_binding_when_its_session_ends(world):
    """运行期间不越过托管锁，订阅收尾后由持锁的执行者安全解除旧引用。"""
    game = world.game
    world.vendor.instances.pop("1")
    locked, finish = asyncio.Event(), asyncio.Event()

    async def running_script():
        ticket = await world.script.lock_x(cascade=False)
        _, game_ticket = await GameManager.subscribe(game.uid)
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

    assert_cleared(world.script, game)
    assert_cleared(world.user, game)
    await GameManager.startup_maintenance()
    assert (await game.devices.to_dict())["data"][str(world.removed.uid)]["info"][
        "tombstone"
    ]
    assert_cleared(world.script, game)
    assert_cleared(world.user, game)


@pytest.mark.asyncio
async def test_delete_while_target_subscribed_marks_tombstone_and_clears_idle_bindings(
    world,
):
    """同一安装下别的实例在跑时删除实例：留下墓碑，空闲托管的绑定立即改为「设备已删除」。"""
    game = world.game
    _, ticket = await GameManager.subscribe(game.uid)
    try:
        result = await run_trigger(world.removed, "delete_instance")

        assert result is not None and result.state == "succeeded", result
        assert world.vendor.deleted == ["1"]
        assert (await game.devices.to_dict())["data"][str(world.removed.uid)]["info"][
            "tombstone"
        ]
        assert_cleared(world.script, game)
        assert_cleared(world.user, game)
    finally:
        await GameManager.unsubscribe(ticket)
    assert (await game.devices.to_dict())["data"][str(world.removed.uid)]["info"][
        "tombstone"
    ]


@pytest.mark.asyncio
async def test_run_refuses_deleted_device(world):
    """运行前检查：墓碑设备报「设备实例已删除」，规整后继承托管的账号同样如此。"""
    script, game = world.script, world.game
    await script.update(GeneralConfig.model_validate({"Game": {"Enabled": True}}))
    inherited_id = script.UserData.add(GeneralUserConfig)
    await script.UserData.commit()
    inherited = script.UserData[inherited_id]
    world.vendor.instances.pop("1")
    game.devices.remove(world.removed.uid)
    await game.devices.commit()

    session = GameSession(TaskScriptItem.build(), script)
    try:
        with pytest.raises(ValueError, match=DEVICE_DELETED_REASON):
            await session.select()
    finally:
        await session.release()
    await GameManager.startup_maintenance()

    assert (await game.devices.to_dict())["data"][str(world.removed.uid)]["info"][
        "tombstone"
    ]
    assert_cleared(script, game)
    assert inherited.game.game_id == "-"
    for owner in (inherited, world.user):
        session = GameSession(TaskScriptItem.build(), script)
        try:
            with pytest.raises(ValueError, match=DEVICE_DELETED_REASON):
                await session.select(owner)
        finally:
            await session.release()
        assert session.game_uid is None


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


async def load_on_startup(monkeypatch, path):
    """与正式启动一样：托管集合完整激活，随后执行启动维护。"""
    scripts = ConfigCollection.build([GeneralConfig])
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    await activate_config(scripts, path)
    await GameManager.startup_maintenance()
    return scripts


async def assert_run_refused(script, owner, reason):
    session = GameSession(TaskScriptItem.build(), script)
    try:
        with pytest.raises(ValueError, match=reason):
            await session.select(owner)
    finally:
        await session.release()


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
async def test_binding_to_unknown_device_still_loads_as_device_deleted(
    world, tmp_path, monkeypatch
):
    """盘上绑定指向目标里根本不存在的设备：同样照常读进来，改为「设备已删除」。"""
    game = world.game
    path = tmp_path / "unknown.yaml"
    ids = write_scripts(path, {"game_id": str(game.uid), "device_id": str(uuid4())})

    scripts = await load_on_startup(monkeypatch, path)

    await assert_loaded_as_device_deleted(scripts, path, ids, game)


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
async def test_dangling_binding_of_running_script_waits(world, tmp_path, monkeypatch):
    """托管正在运行时不改它的绑定，写不进去就留到下次。"""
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
    assert_cleared(script, game)
    assert_cleared(script.UserData[own_id], game)


@pytest.mark.asyncio
async def test_configuration_rebuild_keeps_original_until_transaction_settles(
    world, tmp_path
):
    """真实字段信号连续重建后失败，恢复原对象与设备配置，所有替代资源释放。"""
    import tempfile

    instances = []

    class ResourceControl(type(world.game._control)):
        def __init__(self, config=None):
            super().__init__(config=config)
            self.resource = tempfile.TemporaryFile()
            instances.append(self)

        async def teardown(self):
            self.resource.close()

    game = world.game
    original = _GameManager.create_control(config=game, control_class=ResourceControl)
    assert isinstance(original, ResourceControl)
    initial_path = game.info.path
    new_path = tmp_path / "new" / "ldconsole.exe"
    new_path.parent.mkdir()
    new_path.touch()
    devices = set(game.devices.keys())
    try:
        await GameManager.update(game.uid, {"info": {"name": "renamed"}})
        assert game._control is original
        with pytest.raises(ValueError, match="later failure"):
            async with config_manager.transaction():
                await GameManager.update(game.uid, {"info": {"path": str(new_path)}})
                assert game._control is not original and not original.resource.closed
                with pytest.raises(ValueError):
                    await _GameManager().subscribe(game.uid)
                await GameManager.update(
                    game.uid, {"info": {"path": str(initial_path)}}
                )
                raise ValueError("later failure")
        assert game._control is original
        assert game.info.path == initial_path
        assert not original.resource.closed
        assert all(control.resource.closed for control in instances[1:])
        assert set(game.devices.keys()) == devices

        await GameManager.update(game.uid, {"info": {"path": str(new_path)}})
        assert original.resource.closed
        assert isinstance(game._control, ResourceControl)
        assert not game._control.resource.closed
        assert set(game.devices.keys()) == devices
    finally:
        for control in instances:
            await control.teardown()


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
            await _GameManager().subscribe(game.uid)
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
        assert_cleared(world.script, world.game)
        assert_cleared(world.user, world.game)
        world.vendor.instances["1"] = "replacement"
        await world.game._control.refresh()
        revived = world.game.devices[removed.uid]
        assert revived is not removed
        assert not revived.info.tombstone
        assert revived.info.name == "replacement"
        assert revived.session.backup == {}
        assert_cleared(world.script, world.game)
    finally:
        type(world.game.devices).disconnect(notified, kind="remove")


@pytest.mark.asyncio
async def test_refresh_failure_does_not_delete_or_partially_clear_device(world):
    """枚举失败不能认定删除；删除通知失败则同时回退标记、绑定和临时材料。"""
    removed = world.removed
    removed.session.backup = {"cpu": 8}
    await removed.commit()
    world.vendor.instances.pop("1")
    world.vendor.fail_query = True
    with pytest.raises(RuntimeError, match="enumeration failed"):
        await world.game._control.refresh()
    assert not removed.info.tombstone
    assert world.script.game.device_id == removed.uid
    world.vendor.fail_query = False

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
    assert_cleared(world.user, world.game)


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
