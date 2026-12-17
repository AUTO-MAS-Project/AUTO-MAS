"""MFW 三个专项的真实账号循环借用父句柄，独立订阅覆盖账号必要收尾。"""

import asyncio
import importlib
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from app.config import ConfigCollection, config_manager
from app.core import Config, History
from app.core.game_manager import _GameManager
from app.models.config.game import GameDeviceEntry, GameEntry
from app.models.config.plugin_emulator import EmulatorDeviceEntry, EmulatorEntry
from app.models.emulator import DeviceInfo, DeviceRef, DeviceStatus
from app.models.task import TaskExecuteBase, TaskItem, TaskScriptItem
from app.plugin.base.emulator import EmulatorControl
from app.plugin.base.game import GameControl
from app.task.history_core import TaskHistorySession


class DeviceBoundary(GameControl):
    async def refresh(self):
        pass

    async def open(self, uid, *, ticket):
        self.check_subscription(uid, ticket)

    close = show = hide = minimize = maximize = open


@pytest.mark.asyncio
async def test_runner_device_services_use_explicit_account_handle(
    isolated_app_paths, monkeypatch, tmp_path
):
    from maafw_adapter_kit.services import (
        RUNNER_DEVICE_ADB_CONFIG,
        RUNNER_DEVICE_ADB_PATH,
        ServiceClient,
    )
    from maafw_runner.host.services import RunnerServices

    from app.plugin.services import ServiceRegistry

    manager_path = tmp_path / "ldconsole.exe"
    adb_path = tmp_path / "adb.exe"
    manager_path.touch()
    adb_path.touch()

    class EmulatorQueries(EmulatorControl):
        async def refresh(self):
            pass

        async def open(self, *args, **kwargs):
            raise AssertionError("设备配置查询不应操作设备")

        close = show = hide = minimize = maximize = open
        launch_app = open_store = create_instance = delete_instance = install_app = open

        def resolve_device(self, uid):
            return DeviceRef("ldplayer", str(self.config.info.path), "7")

        def get_adb_path(self):
            return adb_path

        async def device_info(self, uid):
            return DeviceInfo(
                "账号设备", DeviceStatus.ONLINE, "localhost:5555", process_id=321
            )

    games = ConfigCollection.build(EmulatorEntry)
    monkeypatch.setattr(Config, "GameConfig", games)
    await games.activate()
    uid = games.add(
        EmulatorEntry,
        payload={"info": {"path": str(manager_path), "max_wait_time": 73}},
    )
    await games.commit()
    game = games[uid]
    game.devices.add(EmulatorDeviceEntry)
    await game.devices.commit()
    control = _GameManager.create_control(config=game, control_class=EmulatorQueries)
    manager = _GameManager()
    _, ticket = await manager.subscribe(game.uid, subscriber_id=uuid4())
    device_uid = next(iter(game.devices.keys()))
    device = await control.subscribe_device(ticket, device_uid, "账号设备")
    registry = ServiceRegistry()
    service = RunnerServices()
    registry.register(RUNNER_DEVICE_ADB_PATH, service.device_adb_path, owner="runner")
    registry.register(
        RUNNER_DEVICE_ADB_CONFIG, service.device_adb_config, owner="runner"
    )
    client = ServiceClient(registry)
    request = {
        "emulator_id": str(game.uid),
        "target_id": str(game.uid),
        "device_uid": str(device_uid),
        "address": "localhost:5555",
    }
    try:
        paths = await client.call(RUNNER_DEVICE_ADB_PATH, request, device=device)
        assert paths["adb_path"] == str(adb_path)
        configured = await client.call(RUNNER_DEVICE_ADB_CONFIG, request, device=device)
        assert configured["profile"]["emulator_type"] == "ldplayer"
        assert configured["device_config"]["adbReadyTimeout"] == 73
        assert configured["device_config"]["config"]["command"]["InputText"][3] == "7"
        assert control.device_usage(device_uid) == "账号设备"
    finally:
        await manager.unsubscribe(ticket)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "package, manager_name, inner_name",
    [
        ("maafw_adapter", "MaaFWEmbeddedManager", "MaaFWPluginAutoProxyTask"),
        ("m9a_adapter", "M9AManager", "M9AAccountRun"),
        ("mss_adapter", "MSSManager", "MSSAccountRun"),
    ],
)
@pytest.mark.parametrize("cancel", [False, True])
async def test_manager_account_loop_preserves_explicit_device_ownership(
    isolated_app_paths, monkeypatch, tmp_path, package, manager_name, inner_name, cancel
):
    plugin = importlib.import_module(package).PLUGIN
    module = importlib.import_module(package + ".manager")
    account_module = importlib.import_module(package + ".account_run")
    games = ConfigCollection.build(GameEntry)
    monkeypatch.setattr(Config, "GameConfig", games)
    monkeypatch.setitem(config_manager._collections, "games", games)
    await games.activate()
    for _ in range(2):
        games.add(GameEntry, payload={"info": {"concurrent_execution": True}})
    await games.commit()
    for game in games.values():
        game.devices.add(GameDeviceEntry)
        await game.devices.commit()
        _GameManager.create_control(config=game, control_class=DeviceBoundary)
    parent_game, own_game = games.values()
    parent_uid = next(iter(parent_game.devices.keys()))
    own_uid = next(iter(own_game.devices.keys()))
    scripts = ConfigCollection.build(plugin.decl.script_type)
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    await scripts.activate()
    script_uid = scripts.add(plugin.decl.script_type)
    await scripts.commit()
    config = scripts[script_uid]
    config.game.game_id = parent_game.uid
    config.game.device_id = parent_uid
    await config.commit()
    bindings = [
        {"game_id": "@parent"},
        {"game_id": str(own_game.uid), "device_id": str(own_uid)},
        {"game_id": str(parent_game.uid), "device_id": str(parent_uid)},
        {"game_id": "-"},
        {"game_id": "@parent"},
    ]
    for index, binding in enumerate(bindings):
        config.users.add(
            plugin.decl.user_type,
            payload={"Info": {"Name": str(index)}, "game": binding},
        )
    await config.users.commit()
    task = TaskItem.build()
    await task.activate()
    node_uid = task.scripts.add(
        TaskScriptItem,
        payload={"info": {"script_id": str(script_uid), "name": package}},
    )
    await task.scripts.commit()
    node = task.scripts[node_uid]
    manager = getattr(module, manager_name)(node, host_locked_config=config)
    manager.script_config = config
    manager.user_config = config.users
    manager.runnable_user_uids = list(config.users.keys())
    manager.history = TaskHistorySession(task)
    manager.check = AsyncMock(return_value="Pass")
    manager._resolve_auto_update_mode = AsyncMock(return_value="Off")
    manager._record_project_run = AsyncMock()
    manager._runtime_pool_route = AsyncMock(
        return_value=SimpleNamespace(root=tmp_path, pool_id="test")
    )
    manager.final_task = AsyncMock()
    monkeypatch.setattr(module, "archive_native_backup", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        module, "archive_mas_runtime_backup", lambda *args, **kwargs: None
    )
    history = AsyncMock()
    monkeypatch.setattr(History, "record", history)
    observed = []
    finished = []
    entered = asyncio.Event()

    class ExternalWorker(TaskExecuteBase):
        def __init__(self, script, script_config, accounts, emulator, **kwargs):
            super().__init__()
            self.script_info = script
            self.user_info = script.user_list[script.current_index]
            self.account = accounts[UUID(self.user_info.info.user_id)]
            self.task_info = script.task_info

        async def main_task(self):
            assert self.account.is_locked
            observed.append(self.device)
            if self.device is not None:
                await self.device.open()
            if cancel and self.device is not manager._parent_device:
                entered.set()
                await asyncio.Future()
            await self.user_info.set_state(status="完成")

        async def final_task(self):
            assert self.account.is_locked
            if self.device is not None:
                await self.device.close()
            finished.append(self.device)

        async def on_crash(self, error):
            raise error

    monkeypatch.setattr(account_module, inner_name, ExternalWorker)
    game_manager = _GameManager()
    monkeypatch.setattr("app.core.GameManager", game_manager)
    control, ticket = await game_manager.subscribe(
        parent_game.uid, subscriber_id=task.uid
    )
    parent = await control.subscribe_device(ticket, parent_uid, "parent")
    manager.device = manager._parent_device = parent
    script_ticket = await config.lock_x(cascade=False)
    try:
        running = asyncio.create_task(manager.main_task())
        if cancel:
            await asyncio.wait_for(entered.wait(), timeout=3)
            running.cancel()
            with pytest.raises(asyncio.CancelledError):
                await running
        else:
            await running
            assert len(observed) == 4
            assert observed[0] is parent and observed[-1] is parent
            assert observed[1].device_uid == own_uid
            assert observed[2] is None
            assert history.await_count == 1
            assert "同一订阅者" in history.call_args.args[0].message
            assert history.call_args.args[0].username == "2"
            assert history.call_args.args[0].status == "error"
            assert history.call_args.args[0].attachments == []
        assert finished == observed
        assert not any(account.is_locked for account in config.users.values())
        assert own_game._control.device_usage(own_uid) is None
        assert parent_game._control.device_usage(parent_uid) == "parent"
    finally:
        await config.unlock(script_ticket)
        await game_manager.unsubscribe(ticket)
        await manager.callbacks.close()
        await manager.history.close()
