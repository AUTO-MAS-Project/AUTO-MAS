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
    first = next(iter(scripts[sid].UserData.values()))
    first.Info.PlanMode = pid
    first.Info.Base = "native"
    await first.commit()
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
    log = tmp_path / "script.log"
    script.Script.ScriptPath = exe
    script.Script.ConfigPathMode = mode
    script.Script.ConfigPath = native if mode == "File" else native.parent
    script.Script.LogPath = log
    script.Script.LogPathFormat = ""
    script.Script.LogTimeFormat = "%Y-%m-%d %H:%M:%S.%f"
    script.Script.LogTimeEnd = 26
    script.Script.SuccessLog = "DONE"
    script.Script.ErrorLog = "FAIL"
    script.Script.UpdateConfigMode = "Always"
    script.Run.RunTimesLimit = 2
    await script.commit()

    data = isolated_app_paths.data_path / str(sid)
    first, second = script.UserData.keys()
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
    start_day = datetime.now(UTC4).date()
    uid = await manager.start(
        TaskMode.AUTO_PROXY, {0: {"uid": "-", "children": {0: {"uid": str(sid)}}}}
    )
    run = manager.task_handler[uid]
    if outcome == "stop_during_replay":
        await asyncio.wait_for(replay_started.wait(), timeout=10)
        await asyncio.wait_for(manager.stop(uid), timeout=5)
    await asyncio.wait_for(run.accomplish.wait(), timeout=10)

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
    first = next(iter(script.UserData.values()))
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
    ],
)
async def test_general_native_session_restores_external_config(
    scheduler, isolated_app_paths, tmp_path_factory, monkeypatch, mode, action, expected
):
    from app.core import Plugin

    manager, scripts, _, sid = scheduler
    script = scripts[sid]
    uid = next(iter(script.users.keys()))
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
        assert native.read_text() == "account"
        native.write_text("edited")
        launched.set()

    monkeypatch.setattr(AutoProxy.ProcessManager, "open_process", launch)
    monkeypatch.setattr(AutoProxy.ProcessManager, "kill", AsyncMock())
    monkeypatch.setattr(AutoProxy.process, "kill_process", AsyncMock())
    monkeypatch.setattr(manager, "plugin_expander", Plugin.resolve_script_expander)
    task = await manager.start(
        mode, {0: {"uid": str(sid), "children": {0: {"uid": str(uid)}}}}
    )
    await asyncio.wait_for(launched.wait(), 4)
    await asyncio.wait_for(manager.stop(task, native_config_action=action), 4)
    assert native.read_text() == "original"
    assert saved.read_text() == expected
    assert not script.is_locked and not script.users[uid].is_locked
