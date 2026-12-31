import asyncio
from datetime import datetime
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio

from app.config import ConfigCollection, config_manager
from app.core.config import universal_plan
from app.core.history import HistoryStore
from app.models.config import GeneralConfig, UniversalPlanConfig
from app.models.task import TaskMode
from app.task.general import AutoProxy
from app.task.general.manager import GeneralManager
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
    pending_save = None

    async def replay():
        events.append("replay")
        if outcome == "stop_during_replay":
            replay_started.set()
            await asyncio.Event().wait()

    async def stop(*args, **kwargs):
        nonlocal pending_save
        pending_save = None
        events.append("stop")

    from app.core import Plugin

    services = {"obs.save_replay": replay}
    monkeypatch.setattr(Plugin.services, "get", services.get)

    async def launch(*args, **kwargs):
        nonlocal pending_save
        observed.append(native.read_text())
        clock.now.return_value = datetime(2026, 11, 3, 4, 1)
        events.append("launch")
        lines = ["FAIL"] if len(observed) == 1 else ["running", "DONE"]
        if len(observed) == 2 and outcome != "success":
            lines = ["retry started", "FAIL"]
        if lines[-1] == "DONE":
            pending_save = f"{observed[-1]} edited"
        else:
            native.write_text(f"{observed[-1]} edited")
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")
        log.write_text("".join(f"{stamp} {line}\n" for line in lines))

    # 成功日志出现在脚本退出前；用可控时钟模拟最后一次配置写入，强制停止会丢掉它。
    async def advance(delay):
        nonlocal pending_save
        if pending_save is not None and delay:
            native.write_text(pending_save)
            pending_save = None
        await asyncio.sleep(delay)

    monkeypatch.chdir(isolated_app_paths.work_path)
    monkeypatch.setattr(AutoProxy, "asyncio", Mock(wraps=asyncio, sleep=advance))
    monkeypatch.setattr(
        AutoProxy.ProcessManager,
        "is_running",
        AsyncMock(side_effect=lambda: pending_save is not None),
    )
    monkeypatch.setattr(AutoProxy.ProcessManager, "open_process", launch)
    monkeypatch.setattr(AutoProxy.ProcessManager, "kill", stop)
    monkeypatch.setattr(AutoProxy.process, "kill_process", AsyncMock())
    monkeypatch.setattr(AutoProxy, "Notify", AsyncMock())
    monkeypatch.setattr("app.task.general.manager.Notify", AsyncMock())
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda delay: sleep(min(delay, 0.01)))
    monkeypatch.setattr(manager, "manager_factories", {GeneralConfig: GeneralManager})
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
    await AutoProxy.AutoProxyTask(info, script, script.UserData, None).execution.run()
    assert user.status == "跳过"
    assert "计划表尚未配置" in user.result
    assert first.Data.ProxyTimes == 0
