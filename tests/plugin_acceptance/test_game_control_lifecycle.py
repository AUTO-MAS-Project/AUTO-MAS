"""游戏插件通过配置信号拥有资源，事务撤销和插件收尾均不遗留资源。"""

import importlib

import pytest

from app.config import ConfigCollection, config_manager
from app.core import Config, Plugin
from app.core.game_manager import GameManager
from app.core.plugin.adapters import GameAdapterRuntime
from app.models.config.plugin import PluginRecord
from app.plugin.types import LifecycleContext, PluginState


@pytest.mark.asyncio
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
    isolated_app_paths, tmp_path, monkeypatch, package
):
    plugin_class = importlib.import_module(package).PLUGIN
    record = PluginRecord.build(info={"plugin_name": package})
    plugin = plugin_class(record=record)
    plugin.bind_runtime(GameAdapterRuntime(plugin))
    games = ConfigCollection.build([plugin.game_class])
    monkeypatch.setattr(Config, "GameConfig", games)
    monkeypatch.setattr(Plugin, "game_types", {record.uid: plugin.decl})
    monkeypatch.setattr(Config, "ScriptConfig", ConfigCollection.build())
    monkeypatch.setattr(Config, "PlanConfig", ConfigCollection.build())
    active = set()
    check_rebuild_lock = False
    rebuild_locks = []

    async def refresh(control):
        pass

    async def restore(control):
        if check_rebuild_lock:
            rebuild_locks.append(control.config.is_locked)
        active.add(control)

    async def close(control):
        active.discard(control)

    monkeypatch.setattr(plugin.control_class, "refresh", refresh)
    monkeypatch.setattr(
        plugin.control_class,
        "ensure_devices" if package == "win_process_adapter" else "restore_resources",
        restore,
    )
    monkeypatch.setattr(plugin.control_class, "close_resources", close)
    await games.activate()
    games.connect(GameManager.on_add, phase="runtime", kind="add")
    executable = tmp_path / "manager.exe"
    executable.touch()

    async def create_game():
        uid = games.add(plugin.game_class, payload={"info": {"path": str(executable)}})
        await games.commit()
        return games[uid]

    await plugin.on_enable()
    try:
        game = await create_game()
        previous = game._control
        assert active == {previous}

        with pytest.raises(RuntimeError, match="abort create"):
            async with config_manager.transaction():
                await create_game()
                raise RuntimeError("abort create")
        assert len(games) == 1
        assert active == {previous}

        with pytest.raises(RuntimeError, match="abort rebuild"):
            async with config_manager.transaction():
                await GameManager.rebuild_control(game)
                raise RuntimeError("abort rebuild")
        assert game._control is previous
        assert active == {previous}
        assert not game.is_locked

        check_rebuild_lock = True
        replacement = await GameManager.rebuild_control(game)
        check_rebuild_lock = False
        assert game._control is replacement
        assert active == {replacement}
        assert rebuild_locks == [True]
        assert not game.is_locked

        with pytest.raises(RuntimeError, match="abort remove"):
            async with config_manager.transaction():
                games.remove(game.uid)
                await games.commit()
                raise RuntimeError("abort remove")
        assert games[game.uid] is game
        assert active == {replacement}

        games.remove(game.uid)
        await games.commit()
        assert not active

        await create_game()
        assert len(active) == 1
        await plugin.on_disable()
        assert not active

        await plugin.on_enable()
        assert len(active) == 1
        await plugin.on_fail_cleanup(
            PluginState.ENABLING, LifecycleContext.NORMAL, RuntimeError("enable failed")
        )
        assert not active
        await plugin.on_enable()
        assert len(active) == 1
        await plugin.on_teardown()
        assert not active
    finally:
        await plugin.on_teardown()


@pytest.mark.asyncio
async def test_ldplayer_reuses_device_identity_after_console_recreation(
    isolated_app_paths, tmp_path, monkeypatch
):
    """穿过真实雷电适配器，只替换厂商控制台。"""
    from ldplayer_adapter.config import LDPlayerGame
    from ldplayer_adapter.control import Control

    from app.core.game_manager import _GameManager
    from tests.support.emulator import VendorBoundary, run_trigger

    vendor = VendorBoundary()

    class Adapter(Control):
        async def set_block_ad(self, enabled):
            pass

        async def build_backend(self, policy):
            return vendor

    games = ConfigCollection.build([LDPlayerGame])
    monkeypatch.setattr(Config, "GameConfig", games)
    monkeypatch.setitem(config_manager._collections, "games", games)
    await games.activate()
    executable = tmp_path / "ldconsole.exe"
    executable.touch()
    uid = games.add(LDPlayerGame, payload={"info": {"path": str(executable)}})
    await games.commit()
    game = games[uid]
    _GameManager.create_control(config=game, control_class=Adapter)
    await game._control.refresh()
    device = game.devices["1"]
    vendor.fail_delete = True
    failed = await run_trigger(device, "delete_instance")
    assert failed.state == "failed"
    assert game.devices["1"].uid == device.uid
    vendor.fail_delete = False
    assert (await run_trigger(device, "delete_instance")).state == "succeeded"
    assert device.uid not in game.devices.keys()
    assert (await run_trigger(game, "create_instance")).state == "succeeded"
    assert game.devices["1"].uid == device.uid
