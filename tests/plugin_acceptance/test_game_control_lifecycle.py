"""用真实游戏适配包验证控制器的资源归属、操作提示和设备身份。"""

import importlib
from contextlib import AsyncExitStack, asynccontextmanager
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from app.api.games import GameGetIn, get_games
from app.config import ConfigCollection, config_manager
from app.core import Config, Plugin
from app.core.background_tasks import BackgroundTaskRegistry
from app.core.game_manager import GameManager
from app.core.plugin.extensions import GameAdapterRuntime
from app.models.config.plugin import PluginRecord
from app.models.emulator import DeviceStatus
from app.plugin.types import LifecycleContext, PluginState
from tests.support.emulator import VendorBoundary, run_trigger

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("isolated_app_paths")]


@asynccontextmanager
async def enabled_adapter(package, monkeypatch):
    """由宿主登记真实插件声明，新增配置时通过信号装配控制器。"""
    record = PluginRecord.build(info={"plugin_name": package})
    plugin = importlib.import_module(package).PLUGIN(record=record)
    games = ConfigCollection.build()
    monkeypatch.setitem(config_manager._collections, "games", games)
    monkeypatch.setattr(Config, "GameConfig", games)
    monkeypatch.setattr(Config, "ScriptConfig", ConfigCollection.build())
    monkeypatch.setattr(Config, "PlanConfig", ConfigCollection.build())
    monkeypatch.setattr(Plugin, "game_types", {})

    async with AsyncExitStack() as cleanup:
        background = BackgroundTaskRegistry()
        cleanup.push_async_callback(background.shutdown, timeout=2)
        group = background.register_group(package, max_running=2, max_retained=2)
        plugin.bind_background_tasks(group)
        plugin.bind_runtime(GameAdapterRuntime(plugin))
        await plugin.system_enable()
        await games.activate()
        games.connect(GameManager.on_add, phase="runtime", kind="add")
        cleanup.push_async_callback(plugin.on_teardown)
        await plugin.on_enable()
        yield plugin


async def add_game(plugin, path=None):
    games = Config.GameConfig
    payload = {"info": {"path": str(path)}} if path else None
    uid = games.add(plugin.game_class, payload=payload)
    await games.commit()
    return games[uid]


@asynccontextmanager
async def rolled_back():
    with pytest.raises(RuntimeError, match="^abort transaction$"):
        async with config_manager.transaction():
            yield
            raise RuntimeError("abort transaction")


@pytest_asyncio.fixture
async def game_resources(package, monkeypatch):
    """只替换设备 I/O，释放资源时保留接管记录，以便检查重复接管。"""
    active = set()
    restores = []

    async def restore(control):
        active.add(control)
        restores.append((control, control.config.is_locked))

    async def close(control):
        active.discard(control)

    async with enabled_adapter(package, monkeypatch) as plugin:
        hook = (
            "ensure_devices"
            if package == "win_process_adapter"
            else "restore_resources"
        )
        monkeypatch.setattr(plugin.control_class, "refresh", AsyncMock())
        monkeypatch.setattr(plugin.control_class, hook, restore)
        monkeypatch.setattr(plugin.control_class, "close_resources", close)
        yield plugin, active, restores
    assert not active


@pytest.mark.parametrize(
    "package",
    [
        "mumu_adapter",
        "ldplayer_adapter",
        "mod_avd_adapter",
        "general_emulator_adapter",
        "win_process_adapter",
    ],
)
async def test_signal_owned_resources_follow_commits_and_plugin_cleanup(
    game_resources, tmp_path
):
    plugin, active, restores = game_resources
    games = Config.GameConfig
    executable = tmp_path / "manager.exe"
    executable.touch()
    game = await add_game(plugin, executable)
    previous = game._control
    assert active == {previous}

    async with rolled_back():
        await add_game(plugin, executable)
    assert len(games) == 1
    assert active == {previous}

    async with rolled_back():
        await GameManager.rebuild_control(game)
    assert game._control is previous
    assert active == {previous}
    assert not game.is_locked

    restores.clear()
    replacement = await GameManager.rebuild_control(game)
    assert game._control is replacement
    assert active == {replacement}
    assert restores == [(replacement, True)]
    assert not game.is_locked

    async with rolled_back():
        games.remove(game.uid)
        await games.commit()
    assert games[game.uid] is game
    assert active == {replacement}

    games.remove(game.uid)
    await games.commit()
    assert not active

    remaining = await add_game(plugin, executable)
    assert active == {remaining._control}
    await plugin.on_disable()
    assert not active

    await plugin.on_enable()
    assert active == {remaining._control}
    await plugin.on_fail_cleanup(
        PluginState.ENABLING, LifecycleContext.NORMAL, RuntimeError("enable failed")
    )
    assert not active
    await plugin.on_enable()
    assert active == {remaining._control}
    await plugin.on_teardown()
    assert not active


@pytest.mark.parametrize("package", ["general_emulator_adapter", "mod_avd_adapter"])
async def test_plugin_config_keeps_unsupported_actions_hidden(game_resources, package):
    plugin, *_ = game_resources
    game = await add_game(plugin)
    uid = game.devices.add(plugin.device_class)
    await game.devices.commit()
    device = game.devices[uid]
    device.info.status = DeviceStatus.ONLINE
    await device.commit()
    assert device.info.status == DeviceStatus.ONLINE

    def actions(entry):
        return {hint["field"] for hint in entry["ui"]["hints"]["action"]}

    response = await get_games(GameGetIn(gameId=game.uid))
    snapshot = response.model_dump()["data"][str(game.uid)]
    device_actions = actions(snapshot["devices"]["data"][str(uid)])
    if package == "general_emulator_adapter":
        assert "settings" not in device_actions
        assert "capture" not in actions(snapshot)
    else:
        assert device_actions.isdisjoint({"minimize", "maximize", "open_store"})
        assert "settings" in device_actions


async def test_ldplayer_reuses_device_identity_after_console_recreation(
    tmp_path, monkeypatch
):
    """仅替换厂商进程，保留插件对增删结果的重新枚举和宿主触发器。"""
    from auto_mas_core.utils import ProcessResult, ProcessRunner

    executable = tmp_path / "ldconsole.exe"
    executable.touch()
    vendor = VendorBoundary()

    async def console(program, *args, **kwargs):
        assert program == executable
        if args == ("list2",):
            rows = (
                f"{i},{name},0,0,0,-1,-1,1280,720,240"
                for i, name in vendor.instances.items()
            )
            return ProcessResult("\n".join(rows), "", 0)
        if args == ("remove", "--index", "1"):
            await vendor.delete_instance("1")
        elif args and args[0] == "add":
            await vendor.create_instance(None)
        else:
            pytest.fail(f"意外的雷电命令 {args}")
        return ProcessResult("", "", 0)

    monkeypatch.setattr(ProcessRunner, "run_process", console)
    async with enabled_adapter("ldplayer_adapter", monkeypatch) as plugin:
        game = await add_game(plugin, executable)
        device = game.devices["1"]
        # 雷电命令返回后还会等待列表更新，保留真实的确认流程。
        vendor.fail_delete = True
        failed = await run_trigger(device, "delete_instance", timeout=10)
        assert failed.state == "failed", failed
        assert game.devices["1"].uid == device.uid

        vendor.fail_delete = False
        removed = await run_trigger(device, "delete_instance", timeout=10)
        assert removed.state == "succeeded", removed
        assert device.uid not in game.devices.keys()
        created = await run_trigger(game, "create_instance", timeout=10)
        assert created.state == "succeeded", created
        assert game.devices["1"].uid == device.uid
