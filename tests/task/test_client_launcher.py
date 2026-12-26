"""客户端兼容包装显式借用设备；配置不齐不推断唯一设备。"""

import asyncio
import sys
from pathlib import Path
from uuid import uuid4

import pytest

from app.config import ConfigCollection, config_manager
from app.core import Config
from app.core.game_manager import _GameManager
from app.models.config import ScriptEntry
from app.models.config.game import GameDeviceEntry, GameEntry
from app.plugin.base.client import ClientControl
from app.task.client import ClientProcess, client_executable_path, client_launcher_path
from app.task.game import acquire_configured_device
from app.utils import ProcessManager
from tests.support.scheduler import scheduler as scheduler


class _LocalClient(ClientControl[GameEntry, GameDeviceEntry]):
    @property
    def executable_path(self) -> Path:
        return Path(sys.executable)

    @property
    def launcher_path(self) -> Path:
        return self.executable_path

    async def refresh(self):
        if not self.config.devices:
            self.config.devices.add(GameDeviceEntry)
            await self.config.devices.commit()

    def checked_process(self, uid, *, ticket):
        self.check_subscription(uid, ticket)
        return ProcessManager()

    async def open(self, device_uid, *, ticket):
        self.check_subscription(device_uid, ticket)

    close = show = hide = minimize = maximize = open

    async def process_operation(self, uid, *args, ticket, **kwargs):
        self.check_subscription(uid, ticket)

    start_process = track_process = stop_process = start_protocol = process_operation


async def _open_test_launcher(marker: Path, device=None) -> None:
    await ClientProcess(device).open_launcher(
        Path(sys.executable),
        "-c",
        "from pathlib import Path; import sys; Path(sys.argv[1]).touch()",
        str(marker),
    )
    async with asyncio.timeout(5):
        while not marker.exists():
            await asyncio.sleep(0.05)


@pytest.mark.asyncio
async def test_unbound_client_can_open_launcher(tmp_path):
    await _open_test_launcher(tmp_path / "launcher-started")


@pytest.mark.asyncio
async def test_client_path_queries_do_not_read_an_emulator_as_a_client():
    from app.models.config.game import TRIGGER_TICKET
    from app.plugin.base.game import DeviceHandle

    game = GameEntry.build(payload={"info": {"type": "emulator"}})
    await game.activate()
    control = _GameManager.create_control(config=game, control_class=_LocalClient)
    handle = DeviceHandle(control=control, ticket=TRIGGER_TICKET, device_uid=uuid4())
    config = ScriptEntry.build()
    assert client_executable_path(config, device=handle) is None
    assert client_launcher_path(config, device=handle) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("device_count", [1, 2])
async def test_client_without_explicit_device_does_not_subscribe(
    monkeypatch, tmp_path, device_count
):
    games = ConfigCollection[GameEntry].build([GameEntry])
    await games.activate()
    uid = games.add(GameEntry, payload={"info": {"type": "client"}})
    await games.commit()
    game = games[uid]
    control = _GameManager.create_control(config=game, control_class=_LocalClient)
    for index in range(device_count):
        game.devices.add(GameDeviceEntry, payload={"info": {"index": str(index)}})
    await game.devices.commit()
    monkeypatch.setitem(config_manager._collections, "games", games)
    monkeypatch.setattr(Config, "GameConfig", games)
    config = ScriptEntry.build(payload={"game": {"game_id": str(uid)}})
    await config.activate()
    ticket, device = await acquire_configured_device(
        config, subscriber_id=uuid4(), usage="test"
    )
    assert ticket is None and device is None
    assert all(control.device_usage(key) is None for key in game.devices.keys())
    assert not game.is_locked
    await _open_test_launcher(tmp_path / "launcher-started")


@pytest.mark.asyncio
async def test_client_wrapper_rejects_operations_after_its_explicit_ticket_is_released(
    monkeypatch, tmp_path
):
    from app.plugin.base.game import DeviceSubscribeError

    games = ConfigCollection.build(GameEntry)
    await games.activate()
    uid = games.add(GameEntry, payload={"info": {"type": "client"}})
    await games.commit()
    game = games[uid]
    _GameManager.create_control(config=game, control_class=_LocalClient)
    device_uid = game.devices.add(GameDeviceEntry)
    await game.devices.commit()
    monkeypatch.setitem(config_manager._collections, "games", games)
    monkeypatch.setattr(Config, "GameConfig", games)
    manager = _GameManager()
    monkeypatch.setattr("app.core.GameManager", manager)
    config = ScriptEntry.build(
        payload={"game": {"game_id": str(uid), "device_id": str(device_uid)}}
    )
    await config.activate()
    ticket, device = await acquire_configured_device(
        config, subscriber_id=uuid4(), usage="test"
    )
    try:
        await _open_test_launcher(tmp_path / "launcher-started", device)
    finally:
        await manager.unsubscribe(ticket)
    rejected = tmp_path / "must-not-start"
    with pytest.raises(DeviceSubscribeError):
        await _open_test_launcher(rejected, device)
    assert not rejected.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "launcher_enabled, has_launcher, game_running, direct_args, scenario",
    [
        (True, True, False, "--direct argument", "normal"),
        (True, True, False, "--direct argument", "legacy_launcher_args"),
        (False, True, False, "--direct argument", "normal"),
        (True, False, False, "", "normal"),
        (False, True, False, r"--direct  C:\Games\test.exe", "normal"),
        (True, True, True, "", "normal"),
        (True, True, False, "", "cancel"),
        (True, True, False, "", "deadline"),
    ],
)
async def test_general_uses_game_target_launcher(
    scheduler,
    isolated_app_paths,
    monkeypatch,
    tmp_path,
    launcher_enabled,
    has_launcher,
    game_running,
    direct_args,
    scenario,
):
    from types import SimpleNamespace

    from pydantic import Field

    from app.models.config import GeneralConfig
    from app.task import client
    from app.task.general import AutoProxy
    from tests.support.scheduler import create_runtime_tree

    class ConfiguredClient(GameEntry):
        class Info(GameEntry.Info):
            path: Path | None = None
            launch_path: Path | None = None
            launch_with_launcher: bool = True
            arguments: str | list[str] = ""
            working_directory: Path | None = None

        info: Info = Field(default_factory=Info)

    class ScriptStarted(Exception):
        """结束测试用脚本启动，跳过无关的日志监控和通知。"""

    _, scripts, _, script_uid = scheduler
    script = scripts[script_uid]
    assert isinstance(script, GeneralConfig)
    user_uid = next(script.UserData.keys())
    for filename in ("game.exe", "launcher.exe", "script.exe", "config.ini"):
        (tmp_path / filename).touch()
    game_exe = tmp_path / "game.exe"
    launcher = tmp_path / "launcher.exe"
    game_args = ["--launch", r"C:\My Games\game.exe"]
    script_exe = tmp_path / "script.exe"

    games = ConfigCollection.build(ConfiguredClient)
    await games.activate()
    game_uid = games.add(
        ConfiguredClient,
        payload={
            "info": {
                "type": "client",
                "path": game_exe,
                "launch_path": launcher if has_launcher else None,
                "launch_with_launcher": launcher_enabled,
                "arguments": game_args
                if scenario == "legacy_launcher_args"
                else r'--launch "C:\My Games\game.exe"',
                "working_directory": tmp_path,
            }
        },
    )
    await games.commit()
    _GameManager.create_control(config=games[game_uid], control_class=_LocalClient)
    monkeypatch.setitem(config_manager._collections, "games", games)
    monkeypatch.setattr(Config, "GameConfig", games)

    script.game.game_id = game_uid
    script.Game.Enabled = True
    script.Game.Type = "Client"
    script.Game.WaitTime = 7
    script.Game.Arguments = direct_args
    script.Script.ScriptPath = script_exe
    script.Script.ConfigPath = tmp_path / "config.ini"
    script.Script.LogPath = tmp_path / "script.log"
    await script.commit()

    _, info, _ = await create_runtime_tree(
        script_id=str(script_uid), user_id=str(user_uid)
    )
    await info.set_current_index(0)
    manager = ClientProcess()
    launches, tracked, windows = [], [], []
    clock = 100.0
    # Independent fake clock avoids modifying asyncio's own deadline clock.
    fake_time = SimpleNamespace(time=lambda: 1000.0, monotonic=lambda: clock)
    monkeypatch.setattr(client, "time", fake_time)
    monkeypatch.setattr(AutoProxy, "time", fake_time)
    discovering = asyncio.Event()
    stopped = []

    async def open_process(self, program, *args, **kwargs):
        if program == script_exe:
            raise ScriptStarted
        launches.append((self, program, args, kwargs))

    async def search_process(
        self, target, *, timeout_seconds, min_create_time, owned=True
    ):
        nonlocal clock
        assert self is manager
        if target.pid is not None:
            assert scenario == "cancel"
            assert target.pid == 22 and target.exe == str(game_exe)
            assert timeout_seconds == 1 and min_create_time == 1001.0
            stopped.append(target.pid)
            return
        assert timeout_seconds == 7
        assert min_create_time == 1000.0
        tracked.append(target.exe)
        if scenario == "cancel":
            discovering.set()
            await asyncio.Future()
        clock += 7 if scenario == "deadline" else 5

    def iter_scoped_process_info(attrs, *, current_session_only):
        assert current_session_only
        return [
            (SimpleNamespace(pid=11), {"exe": str(game_exe), "create_time": 999.0}),
            (SimpleNamespace(pid=22), {"exe": str(game_exe), "create_time": 1001.0}),
            (SimpleNamespace(pid=33), {"exe": str(launcher), "create_time": 1001.0}),
        ]

    async def kill(self):
        assert self is manager
        stopped.append("kill")

    async def has_process_window(name):
        assert name == game_exe.name
        return game_running

    async def wait_process_window_ready(target, seconds):
        windows.append((target.exe or target.name, seconds))

    async def kill_process(*args, **kwargs):
        pass

    monkeypatch.setattr(ProcessManager, "open_process", open_process)
    monkeypatch.setattr(ProcessManager, "search_process", search_process)
    monkeypatch.setattr(client, "iter_scoped_process_info", iter_scoped_process_info)
    monkeypatch.setattr(ProcessManager, "kill", kill)
    monkeypatch.setattr(AutoProxy, "has_process_window", has_process_window)
    monkeypatch.setattr(
        AutoProxy, "wait_process_window_ready", wait_process_window_ready
    )
    monkeypatch.setattr(AutoProxy.process, "kill_process", kill_process)

    task = AutoProxy.AutoProxyTask(info, script, script.UserData, manager)
    if scenario == "cancel":
        running = asyncio.create_task(task.main_task())
        await asyncio.wait_for(discovering.wait(), timeout=1)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        assert stopped == [22, "kill"]
        assert windows == []
        return
    if scenario == "deadline":

        async def raise_start_error(self, message, error):
            raise error

        monkeypatch.setattr(
            AutoProxy.AutoProxyTask, "handle_pre_script_error", raise_start_error
        )
        with pytest.raises(RuntimeError, match="限定时间"):
            await task.main_task()
        assert windows == []
        return
    with pytest.raises(ScriptStarted):
        await task.main_task()

    if game_running:
        assert launches == []
        assert tracked == []
        assert windows == [(game_exe.name, 7)]
    elif launcher_enabled and has_launcher:
        [(launcher_manager, program, args, options)] = launches
        assert launcher_manager is not manager
        assert program == launcher
        assert args == tuple(game_args)
        assert options["cwd"] == tmp_path
        assert options["owned"] is False
        assert tracked == [str(game_exe)]
        assert windows == [(str(game_exe), 2)]
    else:
        assert launches == [
            (manager, game_exe, tuple(direct_args.split()), {"breakaway": True})
        ]
        assert tracked == []
        assert windows == [(game_exe.name, 7)]
