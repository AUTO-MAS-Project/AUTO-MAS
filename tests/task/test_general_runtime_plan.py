import asyncio
from datetime import datetime
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio

from app.config import ConfigCollection, config_manager
from app.core.config import universal_plan
from app.core.history import HistoryStore
from app.models.config import UniversalPlanConfig
from app.models.task import TaskMode
from app.task.general import AutoProxy
from app.task.general.manager import GeneralExpander
from app.utils import UTC4
from tests.support.retry_notifications import notification as notification
from tests.support.retry_notifications import set_enabled
from tests.support.scheduler import create_runtime_tree
from tests.support.scheduler import scheduler as scheduler


@pytest_asyncio.fixture
async def plan(scheduler, isolated_app_paths, monkeypatch):
    _, scripts, _, sid = scheduler
    plans = ConfigCollection.build([UniversalPlanConfig])
    await plans.activate()
    monkeypatch.setitem(config_manager._collections, "PlanConfig", plans)
    monkeypatch.setattr(isolated_app_paths, "PlanConfig", plans)
    pid, plan = await isolated_app_paths.add_plan("UniversalPlan", script_id=str(sid))
    first = next(iter(scripts[sid].users.values()))
    await isolated_app_paths.update_user(
        str(sid), str(first.uid), {"Info": {"PlanMode": str(pid), "Base": "native"}}
    )
    assert first.Info.PlanMode == pid and first.Info.Base == "native"
    history = HistoryStore()
    await history.initialize(video_limit_bytes=0)
    monkeypatch.setattr("app.task.general.AutoProxy.History", history)
    try:
        yield plan
    finally:
        await history.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode, outcome",
    [
        ("File", "success"),
        ("Folder", "success"),
        ("File", "error"),
        ("File", "stop_during_replay"),
    ],
)
async def test_plan_retry_and_next_account_read_their_own_config(
    scheduler,
    isolated_app_paths,
    plan,
    tmp_path,
    tmp_path_factory,
    monkeypatch,
    mode,
    outcome,
    notification,
):
    manager, scripts, _, sid = scheduler
    # 为按账号嵌套的计划运行副本预留 Windows 路径长度。
    monkeypatch.setattr(
        isolated_app_paths, "data_path", tmp_path_factory.mktemp("plan")
    )
    script = scripts[sid]
    native = tmp_path / "external" / "settings.ini"
    native.parent.mkdir()
    native.write_text("native")
    exe = tmp_path / "script.exe"
    exe.touch()
    # 日志可位于独立目录；选中旧日期的文件时仍应监控本轮生成的同目录日志。
    log_dir = tmp_path / "redirected-local" / "logs"
    log_dir.mkdir(parents=True)
    daily = mode == "Folder"
    log = log_dir / (datetime.now().strftime("%Y-%m-%d.log") if daily else "script.log")
    selected_log = log_dir / "2000-01-01.log" if daily else log
    selected_log.touch()
    script.Script.ScriptPath = exe
    script.Script.ConfigPathMode = mode
    script.Script.ConfigPath = native if mode == "File" else native.parent
    script.Script.LogPath = selected_log
    script.Script.LogPathFormat = "%Y-%m-%d" if daily else ""
    script.Script.LogTimeFormat = "%Y-%m-%d %H:%M:%S.%f"
    script.Script.LogTimeEnd = 26
    script.Script.SuccessLog = "DONE"
    script.Script.ErrorLog = "FAIL"
    script.Script.UpdateConfigMode = "Always"
    script.Run.RunTimesLimit = 2
    await script.commit()

    data = isolated_app_paths.data_path / str(sid)
    first, second = script.users.keys()
    if outcome == "stop_during_replay":
        script.users[first].Info.IfScriptAfterTask = True
        await script.users[first].commit()
        monkeypatch.setattr(
            AutoProxy,
            "execute_script_task",
            AsyncMock(side_effect=RuntimeError("post hook failed")),
        )
    fixed = data / str(first) / "ConfigFile" / native.name
    fixed.parent.mkdir(parents=True)
    fixed.write_text("first fixed")
    template = (
        universal_plan.plan_directory(
            data_path=isolated_app_paths.data_path,
            plan=plan,
            script_id=str(sid),
            day="Monday",
        )
        / native.name
    )
    template.parent.mkdir(parents=True)
    template.write_text("Monday")
    clock = Mock()
    clock.now.return_value = datetime(2026, 11, 3, 3, 59)
    monkeypatch.setattr(universal_plan, "datetime", clock)
    observed = []
    events = []
    replay_started = asyncio.Event()

    async def replay():
        events.append("replay")
        if outcome == "stop_during_replay":
            replay_started.set()
            await asyncio.Event().wait()

    async def stop(*args, **kwargs):
        events.append("stop")

    from app.core import Plugin

    services = {"obs.save_replay": replay}
    monkeypatch.setattr(Plugin.services, "get", services.get)

    async def launch(*args, **kwargs):
        observed.append(native.read_text())
        native.write_text(f"{observed[-1]} edited")
        clock.now.return_value = datetime(2026, 11, 3, 4, 1)
        events.append("launch")
        lines = ["FAIL"] if len(observed) == 1 else ["running", "DONE"]
        if len(observed) == 2 and outcome != "success":
            lines = ["retry started", "FAIL"]
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")
        log.write_text("".join(f"{stamp} {line}\n" for line in lines))

    monkeypatch.chdir(isolated_app_paths.work_path)
    monkeypatch.setattr(AutoProxy.ProcessManager, "open_process", launch)
    monkeypatch.setattr(AutoProxy.ProcessManager, "kill", stop)
    monkeypatch.setattr(AutoProxy.process, "kill_process", AsyncMock())
    monkeypatch.setattr(AutoProxy, "Notify", AsyncMock())
    monkeypatch.setattr("app.task.general.manager.Notify", AsyncMock())
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda delay: sleep(min(delay, 0.01)))
    monkeypatch.setattr(manager, "plugin_expander", Plugin.resolve_script_expander)
    client, relay = notification
    send_retry = mode == "File" and outcome == "success"
    if send_retry:
        from app.core import Notify
        from app.task import script_expander

        await set_enabled(client, True)
        monkeypatch.setattr(script_expander, "Notify", Notify)
    start_day = datetime.now(UTC4).date()
    uid = await manager.start(
        TaskMode.AUTO_PROXY, {0: {"uid": "-", "children": {0: {"uid": str(sid)}}}}
    )
    run = manager.task_handler[uid]
    if outcome == "stop_during_replay":
        await asyncio.wait_for(replay_started.wait(), timeout=10)
        await asyncio.wait_for(manager.stop(uid), timeout=5)
    await asyncio.wait_for(run.accomplish.wait(), timeout=10)
    if send_retry:
        assert await Notify.tasks.drain_notifications(2)
        assert len(relay.sent) == 1
        assert relay.sent[0]["title"] == "任务重试"
        assert "script · first" in relay.sent[0]["message"]
        assert "第 2/2 次尝试" in relay.sent[0]["message"]
    else:
        assert relay.sent == []

    if outcome != "success":
        assert events.count("replay") == 1
        second_launch = events.index("launch", events.index("launch") + 1)
        assert events[second_launch + 1] == "replay"
    else:
        assert "replay" not in events
    if outcome == "stop_during_replay":
        assert observed == ["Monday", "Monday"]
        days = await AutoProxy.History.search(
            start_date=start_day, end_date=datetime.now(UTC4).date(), mode="DAILY"
        )
        records = [item for day in days.values() for item in day["first"].index]
        assert len(records) == 2
        details = [await AutoProxy.History.get_detail(record_id=r.id) for r in records]
        assert all(r.status == "error" and not r.attachments for r in details)
        assert all("FAIL" in r.log_content for r in details)
        assert sum("post hook failed" in r.log_content for r in details) == 1
        assert sum("retry started" in r.log_content for r in details) == 1
        return
    assert observed == ["Monday", "Monday", "native"]
    assert native.read_text() == "native"
    assert template.read_text() == "Monday"
    assert fixed.read_text() == "first fixed"
    assert (
        data / str(second) / "ConfigFile" / native.name
    ).read_text() == "native edited"


@pytest.mark.asyncio
async def test_missing_plan_day_explains_skip_in_account_report(
    scheduler, plan, tmp_path
):
    _, scripts, _, sid = scheduler
    script = scripts[sid]
    first = next(iter(script.users.values()))
    script.Script.ConfigPath = tmp_path / "settings.ini"
    await script.commit()
    root, info, user = await create_runtime_tree(
        script_id=str(sid), user_id=str(first.uid)
    )
    await info.set_current_index(0)
    await AutoProxy.AutoProxyTask(GeneralExpander(info, script), user, first).run()
    assert user.status == "跳过"
    assert "计划表尚未配置" in user.result
    assert first.Data.ProxyTimes == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode, action, expected",
    [
        (TaskMode.SCRIPT_CONFIG, "save", "edited"),
        (TaskMode.SCRIPT_CONFIG, "close", "account"),
        (TaskMode.SCRIPT_CONFIG, "timeout", "account"),
        (TaskMode.SCRIPT_VIEW, "save", "account"),
        (TaskMode.SCRIPT_VIEW, "close", "account"),
        (TaskMode.SCRIPT_VIEW, "timeout", "account"),
    ],
)
@pytest.mark.parametrize("base", ["native", "independent"])
async def test_general_native_session_restores_external_config(
    scheduler,
    isolated_app_paths,
    tmp_path_factory,
    monkeypatch,
    mode,
    action,
    expected,
    base,
):
    from app.core import Plugin

    manager, scripts, _, sid = scheduler
    script = scripts[sid]
    uid = next(iter(script.users.keys()))
    script.users[uid].Info.Base = base
    await script.users[uid].commit()
    native_source = base == "native" and mode == TaskMode.SCRIPT_CONFIG
    monkeypatch.chdir(isolated_app_paths.work_path)
    external = tmp_path_factory.mktemp("external")
    exe = external / "settings.exe"
    exe.touch()
    native = external / "settings.ini"
    native.write_text("original")
    script.Script.ScriptPath = exe
    script.Script.ConfigPath = native
    script.Script.LogPath = external / "run.log"
    await script.commit()
    saved = (
        isolated_app_paths.data_path / str(sid) / str(uid) / "ConfigFile" / native.name
    )
    saved.parent.mkdir(parents=True)
    saved.write_text("account")
    launched = asyncio.Event()

    async def launch(*args, **kwargs):
        assert native.read_text() == ("original" if native_source else "account")
        native.write_text("edited")
        launched.set()

    monkeypatch.setattr(AutoProxy.ProcessManager, "open_process", launch)
    monkeypatch.setattr(AutoProxy.ProcessManager, "kill", AsyncMock())
    monkeypatch.setattr(AutoProxy.process, "kill_process", AsyncMock())
    monkeypatch.setattr(manager, "plugin_expander", Plugin.resolve_script_expander)
    task = await manager.start(
        mode, {0: {"uid": str(sid), "children": {0: {"uid": str(uid)}}}}
    )
    run = manager.task_handler[task]
    await asyncio.wait_for(launched.wait(), 4)
    await asyncio.wait_for(manager.stop(task, native_config_action=action), 4)
    assert native.read_text() == (
        "edited" if native_source and action == "save" else "original"
    )
    assert saved.read_text() == ("account" if native_source else expected)
    assert run.task_info.script_list[0].user_list[0].status == (
        "已取消" if action == "timeout" else "完成"
    )
    assert not script.is_locked and not script.users[uid].is_locked


@pytest.mark.asyncio
@pytest.mark.parametrize("retry", [False, True])
async def test_general_child_session_data_paths(
    scheduler,
    plan,
    isolated_app_paths,
    tmp_path_factory,
    monkeypatch,
    retry,
    notification,
):
    """真实 L2、RPC、子执行器和账号租约，Windows 登录由本地 stdio 进程替代。"""
    import os
    import sys
    from contextlib import nullcontext
    from types import SimpleNamespace

    from app.core import Notify, Plugin
    from app.execution_session import ExecutionSessionSpec
    from app.models.task import TaskUserItem
    from app.task.script_expander import ScriptExpander

    manager, scripts, _, sid = scheduler
    script = scripts[sid]
    first, second = script.users.keys()
    monkeypatch.setattr(
        isolated_app_paths, "data_path", tmp_path_factory.mktemp("data")
    )
    plan.Info.Mode = "ALL"
    await plan.commit()
    external = tmp_path_factory.mktemp("remote")
    exe = external / "script.exe"
    exe.touch()
    native = external / "settings.ini"
    native.write_text("original")
    script.Script.ScriptPath = exe
    script.Script.ConfigPath = native
    script.Script.LogPath = external / "run.log"
    script.Script.LogPathFormat = ""
    script.Script.LogTimeFormat = "%Y-%m-%d %H:%M:%S.%f"
    script.Script.LogTimeEnd = 26
    script.Script.SuccessLog = "DONE"
    script.Script.ErrorLog = "FAIL"
    script.Script.UpdateConfigMode = "Always"
    script.Run.RunTimesLimit = 2 if retry else 1
    if retry:
        (external / "retry-once").touch()
    await script.commit()
    data = isolated_app_paths.data_path / str(sid)
    template = data / "Plans" / str(plan.uid) / "ALL" / "ConfigFile" / native.name
    fixed = data / str(second) / "ConfigFile" / native.name
    for file, value in ((template, "daily"), (fixed, "fixed")):
        file.parent.mkdir(parents=True)
        file.write_text(value)
    root, row, _ = await create_runtime_tree(script_id=str(sid), user_id=str(first))
    row.info.script_type = "General"
    row.info.execution_session = ExecutionSessionSpec(kind="child_session")
    await row.commit()
    row.users.add(
        TaskUserItem, payload={"info": {"user_id": str(second), "name": "second"}}
    )
    await row.users.commit()
    session = SimpleNamespace(target=row.info.execution_session)

    async def spawn(spec):
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "tests.support.general_worker",
            "--execution-worker",
            cwd=spec.cwd,
            env={
                **os.environ,
                "PYTHONPATH": os.pathsep.join(
                    os.path.abspath(p) for p in sys.path if p
                ),
            },
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )
        return SimpleNamespace(
            pid=proc.pid,
            stdin=proc.stdin,
            stdout=proc.stdout,
            session=session,
            wait=proc.wait,
            terminate=AsyncMock(side_effect=proc.kill),
        )

    lease = SimpleNamespace(session=session, spawn_worker=spawn, release=Mock())
    monkeypatch.setattr(
        "app.task.script_expander.sessions.acquire_session_lease",
        AsyncMock(return_value=lease),
    )
    monkeypatch.setattr(manager, "plugin_expander", Plugin.resolve_script_expander)
    monkeypatch.setattr("app.core.History", AutoProxy.History)
    from app.models.notification.channel import DispatchResult

    client, relay = notification
    if retry:
        await set_enabled(client, True)
        monkeypatch.setattr(
            Notify, "push_proxy_result", AsyncMock(return_value=DispatchResult())
        )
        monkeypatch.setattr(
            Notify, "push_statistics_report", AsyncMock(return_value=DispatchResult())
        )
        batch = Notify.task_notification_batch(task_id=root.task_id)
    else:
        notify = AsyncMock()
        notify.push_proxy_result.return_value = DispatchResult()
        notify.push_statistics_report.return_value = DispatchResult()
        monkeypatch.setattr("app.core.Notify", notify)
        batch = nullcontext()
    run = ScriptExpander(root, manager)
    try:
        with batch:
            await asyncio.wait_for(run._run_script(row), 40)
    finally:
        await run._prefetch.close()
    if retry:
        assert await Notify.tasks.drain_notifications(2)
        assert len(relay.sent) == 1
        assert relay.sent[0]["title"] == "任务重试"
        assert "Script · User" in relay.sent[0]["message"]
        assert "第 2/2 次尝试" in relay.sent[0]["message"]
    else:
        assert relay.sent == []
    assert [u.status for u in row.user_list] == ["完成", "完成"], (
        row.log,
        [u.result for u in row.user_list],
    )
    expected = ["daily", "daily", "fixed"] if retry else ["daily", "fixed"]
    assert (external / "observed").read_text().splitlines() == expected
    assert fixed.read_text() == "fixed edited"
    assert template.read_text() == "daily"
    assert (
        template.parent.parent / "Users" / str(first) / "ConfigFile" / native.name
    ).read_text() == "daily"
    assert native.read_text() == "original"
    assert not (data / str(sid)).exists()
    assert (data / "GeneralBackups").is_dir()
    assert not (isolated_app_paths.work_path / "data" / str(sid)).exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [TaskMode.AUTO_PROXY, TaskMode.SCRIPT_CONFIG])
@pytest.mark.parametrize(
    "failure", ["error", "cancel", "restore_failed", "cancel_restore_failed"]
)
async def test_interrupted_native_account_keeps_original_config(
    scheduler, isolated_app_paths, tmp_path_factory, monkeypatch, mode, failure
):
    from app.task.general.ScriptConfig import ScriptConfigTask

    _, scripts, _, sid = scheduler
    script = scripts[sid]
    account = next(iter(script.users.values()))
    account.Info.Base = "native"
    await account.commit()
    native = tmp_path_factory.mktemp("native") / "original.ini"
    native.write_text("original")
    script.Script.ConfigPath = native
    script.Script.ScriptPath = native
    await script.commit()
    root, row, user = await create_runtime_tree(
        script_id=str(sid), user_id=str(account.uid)
    )
    root.info.mode = mode
    await root.commit()
    expander = GeneralExpander(row, script)
    await expander.prepare()
    snapshot = expander.temp_path / "config.temp"
    assert snapshot.read_text() == "original"
    worker = expander.build_worker(user, account, device=None)

    cancelled = failure in ("cancel", "cancel_restore_failed")
    restore_failed = failure in ("restore_failed", "cancel_restore_failed")

    async def interrupt():
        native.write_text("partial")
        if cancelled:
            raise asyncio.CancelledError
        raise RuntimeError("interrupted")

    monkeypatch.setattr(
        worker,
        "prepare" if isinstance(worker, ScriptConfigTask) else "main_logic",
        interrupt,
    )
    monkeypatch.setattr("app.task.general.manager.Notify", AsyncMock())
    with monkeypatch.context() as busy:
        if restore_failed:
            busy.setattr(
                "app.task.general.manager._utils_io.restore_native_file",
                Mock(side_effect=OSError("busy")),
            )
        if cancelled:
            with pytest.raises(asyncio.CancelledError):
                await expander.spawn(worker)
        elif restore_failed:
            with pytest.raises(RuntimeError, match="interrupted") as caught:
                await expander.spawn(worker)
            assert isinstance(caught.value.__cause__, OSError)
            await expander.on_crash(caught.value)
            assert "interrupted" in row.log
        else:
            await expander.spawn(worker)
    assert snapshot.read_text() == "original"
    if not cancelled:
        assert str(worker.error) == "interrupted"
    await expander.finish()
    if restore_failed:
        assert row.log.count("快照已保留") == 1
        assert expander.restore_pending and snapshot.read_text() == "original"
        retry = GeneralExpander(row, script)
        await retry.prepare()
        assert native.read_text() == snapshot.read_text() == "original"
        await retry.finish()
    else:
        assert native.read_text() == "original"
        assert not snapshot.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("parent", ["Client", "Emulator"])
async def test_general_account_uses_subscribed_emulator(
    scheduler, tmp_path, parent, monkeypatch
):
    from app.core import Config, GameManager
    from app.models.config.game import GameDeviceEntry, GameEntry
    from app.plugin.base.emulator import EmulatorControl
    from app.plugin.base.game import DeviceHandle

    _, scripts, _, sid = scheduler
    script = scripts[sid]
    account = next(iter(script.users.values()))
    games = ConfigCollection.build([GameEntry])
    await games.activate()
    owner = games.add(GameEntry, payload={"info": {"type": parent.lower()}})
    target = games.add(GameEntry)
    await games.commit()
    uid = games[target].devices.add(GameDeviceEntry)
    await games[target].devices.commit()
    monkeypatch.setitem(config_manager._collections, "games", games)
    monkeypatch.setattr(Config, "GameConfig", games)
    owner_device = games[owner].devices.add(GameDeviceEntry)
    await games[owner].devices.commit()
    script.game.game_id = owner
    script.game.device_id = owner_device
    script.Script.ConfigPath = tmp_path / "config"
    script.Game.Enabled = True
    script.Game.Type = parent
    await script.commit()
    _, row, user = await create_runtime_tree(
        script_id=str(sid), user_id=str(account.uid)
    )
    unbound = AutoProxy.AutoProxyTask(GeneralExpander(row, script), user, account)
    assert account.game.game_id == "-"
    await unbound.prepare()
    assert unbound.game_manager is None and unbound.game_path is None

    account.game.game_id = target
    account.game.device_id = uid
    await account.commit()
    with pytest.raises(ValueError, match="未取得游戏设备"):
        await AutoProxy.AutoProxyTask(
            GeneralExpander(row, script), user, account
        ).prepare()
    control = Mock(spec=EmulatorControl)
    control.config = games[target]
    control.resolve_device = Mock(return_value=Mock(emulator_type="test"))
    control.device_info = AsyncMock(return_value=Mock(status="stopped"))
    device = DeviceHandle(control=control, ticket=Mock(), device_uid=uid)

    monkeypatch.setattr(
        GameManager, "subscribe", AsyncMock(return_value=(control, device.ticket))
    )
    monkeypatch.setattr(GameManager, "unsubscribe", AsyncMock())
    control.subscribe_device.return_value = device

    async def run_device(worker):
        await worker.game_manager.open(worker.game_manager.device_uid)
        await worker.game_manager.close(worker.game_manager.device_uid)

    monkeypatch.setattr(AutoProxy.AutoProxyTask, "main_logic", run_device)
    await GeneralExpander(row, script).dispatch_users((user,))
    assert GameManager.subscribe.await_args.args[0] == target
    assert control.subscribe_device.await_args.args[1] == uid
    control.open.assert_awaited_once_with(uid, None, ticket=device.ticket)
    control.close.assert_awaited_once_with(uid, ticket=device.ticket)
    GameManager.unsubscribe.assert_awaited_once_with(device.ticket)


@pytest.mark.asyncio
async def test_native_unsuccessful_run_keeps_progress(
    scheduler, isolated_app_paths, tmp_path, monkeypatch
):
    _, scripts, _, sid = scheduler
    script = scripts[sid]
    user = next(iter(script.users.values()))
    user.Info.Base = "native"
    await user.commit()
    live = tmp_path / "settings.ini"
    live.write_text("original")
    script.Script.ConfigPath = live
    await script.commit()
    _, row, account = await create_runtime_tree(
        script_id=str(sid), user_id=str(user.uid)
    )
    expander = GeneralExpander(row, script)
    await expander.prepare()
    worker = expander.build_worker(account, user, device=None)

    async def failed_attempt():
        live.write_text("progress")
        await account.set_state(status="异常")

    monkeypatch.setattr(worker, "_run_attempts", failed_attempt)
    monkeypatch.setattr("app.task.general.manager.Notify", AsyncMock())
    await expander.spawn(worker)
    await expander.finish()
    assert account.status == "异常" and live.read_text() == "progress"


def test_file_snapshot_survives_failed_refresh_and_manual_edit(tmp_path, monkeypatch):
    from app.utils import io

    live = tmp_path / "settings.ini"
    snapshot = tmp_path / "Temp"
    live.write_text("original")
    io.commit_native_file_snapshot(snapshot, live, script_id="s")
    live.write_text("injected")
    io.mark_native_config_injected(snapshot, live, script_id="s")
    with monkeypatch.context() as full:
        full.setattr(io, "_replace_file", Mock(side_effect=OSError("disk full")))
        with pytest.raises(OSError):
            io.commit_native_file_snapshot(snapshot, live, script_id="s")
    assert (snapshot / "config.temp").read_text() == "original"
    live.write_text("manual edit")
    assert (
        io.recover_native_config(snapshot, live, expected_script_id="s", file_mode=True)
        == "skipped"
    )
    assert live.read_text() == "manual edit"
    assert (tmp_path / "Temp.unresolved" / "config.temp").read_text() == "original"


@pytest.mark.asyncio
async def test_missing_account_copy_does_not_claim_external_edit(
    scheduler, isolated_app_paths, tmp_path, monkeypatch
):
    _, scripts, _, sid = scheduler
    script = scripts[sid]
    user = next(iter(script.users.values()))
    live = tmp_path / "config.ini"
    live.write_text("original")
    script.Script.ConfigPath = live
    await script.commit()
    _, row, account = await create_runtime_tree(
        script_id=str(sid), user_id=str(user.uid)
    )
    expander = GeneralExpander(row, script)
    await expander.prepare()
    worker = expander.build_worker(account, user, device=None)

    async def external_edit():
        assert not expander.inject_config(tmp_path / "missing")
        live.write_text("manual edit")
        raise RuntimeError("failed before launch")

    monkeypatch.setattr(worker, "main_logic", external_edit)
    monkeypatch.setattr("app.task.general.manager.Notify", AsyncMock())
    await expander.spawn(worker)
    await expander.finish()
    assert live.read_text() == "manual edit"
