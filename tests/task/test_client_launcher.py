"""客户端兼容包装显式借用设备；配置不齐不推断唯一设备。"""

import asyncio
import sys
import time
from pathlib import Path
from uuid import uuid4

import psutil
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
        (True, True, False, "", "normal_unowned"),
        (True, True, True, "", "cancel_reused"),
        (False, True, False, "--direct argument", "normal"),
        (True, False, False, "", "normal"),
        (False, True, False, r"--direct  C:\Games\test.exe", "normal"),
        (True, True, True, "", "normal"),
        (True, True, False, "", "cancel"),
        (True, True, False, "", "cancel_delayed"),
        (True, True, False, "", "cancel_unknown"),
        (True, True, False, "", "cancel_ambiguous"),
        (True, True, False, "", "cancel_budget"),
        (True, True, False, "", "cancel_window"),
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
    from app.models.task import TaskMode
    from app.task import client
    from app.task.general import AutoProxy, GeneralManager
    from app.utils.common.process import operations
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

    dispatcher, scripts, _, script_uid = scheduler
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
    game = games[game_uid]
    control = _GameManager.create_control(config=game, control_class=_LocalClient)
    device_uid = game.devices.add(GameDeviceEntry)
    await game.devices.commit()
    monkeypatch.setattr("app.core.GameManager", _GameManager())
    monkeypatch.setitem(config_manager._collections, "games", games)
    monkeypatch.setattr(Config, "GameConfig", games)

    script.game.game_id = game_uid
    script.game.device_id = device_uid
    script.Game.Enabled = True
    script.Game.Type = "Client"
    script.Game.WaitTime = 60 if scenario == "cancel_budget" else 7
    script.Game.Arguments = direct_args
    script.Game.IfForceClose = True
    script.Script.ScriptPath = script_exe
    script.Script.ConfigPath = tmp_path / "config.ini"
    script.Script.ConfigPathMode = "File"
    script.Script.LogPath = tmp_path / "script.log"
    await script.commit()

    class Process:
        def __init__(self, pid, executable, created, env=None, *, session=1):
            self.pid = pid
            self.executable = str(executable)
            self.created = created
            self.env = env
            self.session = session
            self.alive = True

        def as_dict(self, *, attrs):
            assert attrs == ["exe", "create_time"]
            return {"exe": self.executable, "create_time": self.created}

        def is_running(self):
            return self.alive

        def environ(self):
            if self.env is None:
                raise psutil.AccessDenied(self.pid)
            return self.env

        def kill(self):
            self.alive = False
            stopped.append(self.pid)

        def wait(self, *, timeout):
            assert not self.alive
            return 0

    launches, windows, stopped, progress = [], [], [], []
    offset = 0.0
    started = time.monotonic()
    fake_time = SimpleNamespace(
        time=lambda: 1000.0,
        monotonic=lambda: 100 + time.monotonic() - started + offset,
    )
    monkeypatch.setattr(client, "time", fake_time)
    monkeypatch.setattr(AutoProxy, "time", fake_time)
    launcher_started = asyncio.Event()
    window_pending = asyncio.Event()
    old_game = Process(11, game_exe, 999.0)
    manual_game = Process(12, game_exe, 1001.0, {})
    unreadable_game = Process(13, game_exe, 1001.0)
    shared_launcher = Process(33, launcher, 999.0)
    candidates = [old_game, manual_game, unreadable_game, shared_launcher]
    if scenario == "normal_unowned":
        candidates = [old_game, shared_launcher]
    warnings = []
    monkeypatch.setattr(client.logger, "warning", warnings.append)

    def add_game(pid, *, env=None, session=1):
        candidate = Process(pid, game_exe, 1001.0, env, session=session)
        candidates.append(candidate)
        return candidate

    async def open_process(self, program, *args, **kwargs):
        if program == script_exe:
            raise ScriptStarted
        launches.append((self, program, args, kwargs))
        if program == launcher:
            env = kwargs["env"]
            add_game(44 + len(launches), env=env, session=2)
            if scenario not in {"cancel_delayed", "cancel_unknown", "cancel_budget"}:
                add_game(
                    20 + len(launches), env={} if scenario == "normal_unowned" else env
                )
            if scenario == "cancel_ambiguous":
                add_game(24, env=env)
            launcher_started.set()

    def process_iter():
        nonlocal offset
        if scenario == "deadline":
            offset = 7
        elif not scenario.startswith("cancel"):
            offset = 5
        return iter(candidates)

    def matches_session(pid, session):
        return any(proc.pid == pid and proc.session == session for proc in candidates)

    async def has_process_window(name):
        assert name == game_exe.name
        return game_running

    async def wait_process_window_ready(target, seconds):
        windows.append((target.pid, target.exe or target.name, seconds))
        if scenario in {"cancel_window", "cancel_reused"}:
            window_pending.set()
            await asyncio.Future()

    async def kill_process(path, **kwargs):
        assert path == script_exe

    monkeypatch.setattr(ProcessManager, "open_process", open_process)
    monkeypatch.setattr(operations.psutil, "process_iter", process_iter)
    monkeypatch.setattr(operations, "restricted_session", lambda: 1)
    monkeypatch.setattr(operations, "matches_session", matches_session)
    monkeypatch.setattr(
        operations, "process_in_scope", lambda pid: matches_session(pid, 1)
    )
    monkeypatch.setattr(AutoProxy, "has_process_window", has_process_window)
    monkeypatch.setattr(
        AutoProxy, "wait_process_window_ready", wait_process_window_ready
    )
    monkeypatch.setattr(AutoProxy.process, "kill_process", kill_process)

    if scenario.startswith("cancel"):
        monkeypatch.setattr(
            dispatcher, "manager_factories", {GeneralConfig: GeneralManager}
        )
        selection = {
            0: {
                "uid": "-",
                "children": {
                    0: {"uid": str(script_uid), "children": {0: {"uid": str(user_uid)}}}
                },
            }
        }
        task_id = await dispatcher.start(TaskMode.AUTO_PROXY, selection)
        if scenario == "cancel_reused":
            await asyncio.wait_for(window_pending.wait(), timeout=3)
        else:
            await asyncio.wait_for(launcher_started.wait(), timeout=3)
        assert control.device_usage(device_uid) is not None
        if scenario == "cancel_window":
            await asyncio.wait_for(window_pending.wait(), timeout=1)
        stop = asyncio.create_task(dispatcher.stop(task_id))
        repeated_stop = asyncio.create_task(dispatcher.stop(task_id))

        if scenario == "cancel_delayed":
            await asyncio.sleep(3.5)
            assert task_id in dispatcher.task_handler
            assert control.device_usage(device_uid) is not None
            add_game(21, env=launches[-1][3]["env"])
        elif scenario in {"cancel_unknown", "cancel_ambiguous", "cancel_budget"}:
            await asyncio.sleep(0.2)
            assert control.device_usage(device_uid) is not None
            offset = 10 if scenario == "cancel_budget" else 7

        await asyncio.wait_for(asyncio.gather(stop, repeated_stop), timeout=4)
        assert task_id not in dispatcher.task_handler
        assert control.device_usage(device_uid) is None
        should_stop_client = scenario in {"cancel", "cancel_delayed", "cancel_window"}
        assert stopped == ([21] if should_stop_client else [])
        if scenario == "cancel_reused":
            assert any(
                "已运行" in message and "强制关闭" in message for message in warnings
            )
        assert all(
            process.alive for process in candidates if process.pid not in stopped
        )
        if scenario == "cancel_delayed":
            # 重启使用独立环境，旧轮标记即使出现在新进程上也不能被新轮接管。
            old_env = launches[-1][3]["env"]
            launcher_started.clear()
            next_id = await dispatcher.start(TaskMode.AUTO_PROXY, selection)
            await asyncio.wait_for(launcher_started.wait(), timeout=3)
            stop = asyncio.create_task(dispatcher.stop(next_id))
            stale_client = add_game(23, env=old_env)
            add_game(22, env=launches[-1][3]["env"])
            await asyncio.wait_for(stop, timeout=4)
            assert stopped == [21, 22]
            assert stale_client.alive
            assert next_id not in dispatcher.task_handler
        return

    _, info, _ = await create_runtime_tree(
        script_id=str(script_uid), user_id=str(user_uid)
    )
    await info.set_current_index(0)
    manager = ClientProcess()
    task = AutoProxy.AutoProxyTask(info, script, script.UserData, manager)
    original_set_log = type(info).set_log

    async def capture_log(self, value):
        progress.append(value)
        await original_set_log(self, value)

    monkeypatch.setattr(type(info), "set_log", capture_log)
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
        assert windows == [(None, game_exe.name, 7)]
    elif launcher_enabled and has_launcher:
        [(launcher_manager, program, args, options)] = launches
        assert launcher_manager is not manager
        assert program == launcher
        assert args == tuple(game_args)
        assert options["cwd"] == tmp_path
        assert options["owned"] is False
        [(pid, executable, remaining)] = windows
        assert (pid, executable) == (21, str(game_exe))
        assert remaining == pytest.approx(2, abs=0.25)
        assert "正在等待游戏完成启动\n最多等待2秒" in progress
    else:
        assert launches == [
            (manager, game_exe, tuple(direct_args.split()), {"breakaway": True})
        ]
        assert windows == [(None, game_exe.name, 7)]

    if launcher_enabled and has_launcher:
        # 正常完成也使用同一收尾入口，强制关闭开关仍开启。
        await task.kill_managed_process()
        await task.kill_managed_process()
        if game_running:
            assert old_game.alive and stopped == []
            assert (
                sum(
                    "已运行" in message and "强制关闭" in message
                    for message in warnings
                )
                == 1
            )
        elif scenario == "normal_unowned":
            assert stopped == [] and all(item.alive for item in candidates)
            assert (
                sum(
                    "归属" in message
                    and "保留游戏" in message
                    and "强制关闭" in message
                    for message in warnings
                )
                == 1
            )
        else:
            assert stopped == [21]
            assert old_game.alive and shared_launcher.alive
