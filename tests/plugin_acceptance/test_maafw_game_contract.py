"""MFW 三个专项的真实账号循环借用父句柄，独立订阅覆盖账号必要收尾。"""

import asyncio
import importlib
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.config import ConfigCollection, config_manager
from app.core import Config, History
from app.core.game_manager import _GameManager
from app.models.config.game import GameDeviceEntry, GameEntry
from app.models.config.plugin_emulator import EmulatorDeviceEntry, EmulatorEntry
from app.models.emulator import DeviceInfo, DeviceRef, DeviceStatus
from app.models.task import TaskItem, TaskScriptItem, TaskUserItem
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
async def test_worker_builds_adb_config_from_explicit_account_handle(
    isolated_app_paths, monkeypatch, tmp_path
):
    from maafw_adapter.account_run import MaaFWPluginAutoProxyTask
    from maafw_adapter.config import MaaFWConfig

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
    try:
        info = await control.device_info(device_uid)
        worker = SimpleNamespace(
            device=device,
            script_config=MaaFWConfig.build(),
            _adb_state=SimpleNamespace(adb_path=None, profile=None),
            _resolve_adb_address=AsyncMock(return_value=("localhost:5555", info)),
            _append_log=lambda *args, **kwargs: None,
        )
        configured = await MaaFWPluginAutoProxyTask._build_device_config(
            worker, SimpleNamespace(controllerType="Adb"), None
        )
        assert configured["adbPath"] == str(adb_path)
        assert worker._adb_state.profile.emulator_type == "ldplayer"
        assert configured["adbReadyTimeout"] == 73
        assert configured["config"]["command"]["InputText"][3] == "7"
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
@pytest.mark.parametrize(
    ("cancel", "different_expect"),
    [
        pytest.param(False, False, id="same-parent"),
        pytest.param(False, True, id="parent-expect-conflict"),
        pytest.param(True, False, id="cancel"),
    ],
)
async def test_manager_account_loop_preserves_explicit_device_ownership(
    isolated_app_paths,
    monkeypatch,
    tmp_path,
    package,
    manager_name,
    inner_name,
    cancel,
    different_expect,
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
    # 显式同设备且期望一致时应复用父句柄；期望不同才走互斥拒绝。
    if different_expect:
        original_expect = plugin.decl.user_type._get_game_expect
        monkeypatch.setattr(
            plugin.decl.user_type,
            "_get_game_expect",
            lambda self: (
                {"width": 1920} if self.info.name == "2" else original_expect(self)
            ),
        )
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
            payload={
                "info": {"name": str(index), "enabled": True, "remained_day": 1},
                "game": binding,
            },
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
    await node.set_users(
        [
            TaskUserItem(user_id=str(u.uid), name=u.info.name)
            for u in config.users.values()
        ]
    )
    manager = getattr(module, manager_name)(node, config)
    manager.history = TaskHistorySession(task)
    manager._check = AsyncMock(return_value="Pass")
    manager.before_run = AsyncMock()
    manager._runtime = SimpleNamespace(root=tmp_path, pool_id="test")
    manager._post_run_view_maintenance = AsyncMock()
    manager._push_proxy_report = AsyncMock()
    manager.archive_user = lambda *args: None
    history = AsyncMock()
    monkeypatch.setattr(History, "record", history)
    observed = []
    closed = []
    entered = asyncio.Event()

    async def close(control, uid, *, ticket):
        control.check_subscription(uid, ticket)
        closed.append(uid)
        if not cancel and len(closed) == 1:
            raise RuntimeError("首次关闭失败")

    monkeypatch.setattr(DeviceBoundary, "close", close)

    async def run_account(worker):
        assert worker.user_config.is_locked
        observed.append(worker.device)
        if worker.device is not None:
            await worker.device.open()
            worker._desktop_opened = True
        if cancel and worker.device is not manager.device:
            entered.set()
            await asyncio.Future()
        worker.run_complete = True

    worker_type = getattr(account_module, inner_name)
    monkeypatch.setattr(worker_type, "check_account", AsyncMock(return_value="Pass"))
    monkeypatch.setattr(worker_type, "prepare_account", AsyncMock())
    monkeypatch.setattr(worker_type, "run_account", run_account)
    monkeypatch.setattr(worker_type, "_send_success_notify", AsyncMock())
    game_manager = _GameManager()
    monkeypatch.setattr("app.core.GameManager", game_manager)
    control, ticket = await game_manager.subscribe(
        parent_game.uid, subscriber_id=task.uid
    )
    parent = await control.subscribe_device(ticket, parent_uid, "parent")
    manager.device = parent
    script_ticket = await config.lock_x(cascade=False)
    try:
        running = asyncio.create_task(manager.run())
        if cancel:
            await asyncio.wait_for(entered.wait(), timeout=3)
            running.cancel()
            with pytest.raises(asyncio.CancelledError):
                await running
        else:
            await running
            assert len(observed) == (4 if different_expect else 5)
            assert observed[0] is parent and observed[-1] is parent
            assert observed[1].device_uid == own_uid
            assert observed[-2] is None
            if different_expect:
                assert history.await_count == 1
                assert "同一订阅者" in history.call_args.args[0].message
                assert history.call_args.args[0].username == "2"
                assert history.call_args.args[0].status == "error"
                assert history.call_args.args[0].attachments == []
                assert [user.status for user in node.user_list] == [
                    "完成",
                    "完成",
                    "异常",
                    "完成",
                    "完成",
                ]
            else:
                assert observed[2] is parent
                assert history.await_count == 0
                assert [user.status for user in node.user_list] == ["完成"] * 5
        assert manager.error is None
        first = next(iter(config.users.values()))
        assert node.user_list[0].status == "完成"
        assert first.Data.LastProxyStatus == "成功"
        assert first.Data.ProxyTimes == 1
        assert first.info.remained_day == 0
        # 首次关闭失败留待父设备复用前补关；独立设备不碰父句柄。
        expected_closed = [parent_uid, own_uid]
        if not cancel:
            expected_closed += [parent_uid, parent_uid]
            if not different_expect:
                expected_closed.append(parent_uid)
        assert closed == expected_closed
        assert not any(account.is_locked for account in config.users.values())
        assert own_game._control.device_usage(own_uid) is None
        assert parent_game._control.device_usage(parent_uid) == "parent"
    finally:
        await config.unlock(script_ticket)
        await game_manager.unsubscribe(ticket)


@pytest.mark.asyncio
async def test_first_unity_launch_without_registry_keeps_original_resolution(
    tmp_path, monkeypatch
):
    from threading import get_ident

    from maafw_interface.host import desktop

    from app.utils.common.game_resolution import UnityGameResolutionOverride

    exe = tmp_path / "NewGame.exe"
    exe.touch()
    device = SimpleNamespace(
        control=SimpleNamespace(config=SimpleNamespace(info=SimpleNamespace(path=exe)))
    )
    event_thread = get_ident()
    warnings = []

    def open_missing(*args):
        assert get_ident() != event_thread
        raise FileNotFoundError

    registry = SimpleNamespace(HKEY_CURRENT_USER=0, OpenKey=open_missing)
    override = UnityGameResolutionOverride("Test", 1280, 720, registry, tmp_path)
    monkeypatch.setattr(
        UnityGameResolutionOverride, "for_executable", lambda *_: override
    )
    monkeypatch.setattr(desktop, "_running", lambda _: False)
    assert await desktop.prepare_display(device, "1280x720", warnings.append) is None
    assert len(warnings) == 1 and "沿用原值" in warnings[0]
