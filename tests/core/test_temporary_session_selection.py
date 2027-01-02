"""临时派发只接受当前可执行且已经预览的任务范围。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from app.api.desktop_session import TemporaryStart, View, attach, temporary_start
from app.models.config import QueueConfig, QueueItem
from app.utils.contracts.power import PowerSignal
from tests.support.scheduler import scheduler as scheduler
from tests.support.script_adapter import SampleConfig
from tests.support.session_admission import (
    mock_adapter_capability,
    mock_session_catalog,
)


@pytest.mark.asyncio
async def test_local_preview_ignores_off_day_and_deleted_scope_then_rechecks(
    scheduler, monkeypatch
):
    manager, scripts, queues, sid = scheduler
    mock_session_catalog(monkeypatch)
    start = AsyncMock(return_value=uuid4())
    monkeypatch.setattr("app.core.TaskManager", manager)
    monkeypatch.setattr(manager, "start", start)
    bad_sid = scripts.add(SampleConfig)
    await scripts.commit()
    qid = queues.add(QueueConfig)
    await queues.commit()
    items = queues[qid].QueueItem
    allowed = items.add(QueueItem, payload={"Info": {"ScriptId": sid}})
    off = items.add(
        QueueItem, payload={"Info": {"ScriptId": bad_sid}, "Schedule": {"Days": []}}
    )
    items.add(QueueItem, payload={"Info": {"ScriptId": bad_sid, "UserIds": [uuid4()]}})
    again = items.add(QueueItem, payload={"Info": {"ScriptId": sid}})
    await items.commit()
    check = Mock(
        side_effect=lambda script, _: (
            None if script.uid == sid else "unsupported_config"
        )
    )
    monkeypatch.setattr("app.task.runtime.temporary.query_task_reason", check)

    def body(**kw):
        return TemporaryStart(targets=[qid], channelId="a", **kw)

    async def first(req):
        return (await temporary_start(req))["results"][0]

    plan = await first(body(preview=True))
    assert [r["itemId"] for r in plan["items"]] == [str(allowed), str(again)]
    assert [call.args[0].uid for call in check.call_args_list] == [sid, sid]
    expected = {qid: plan["planRevision"]}
    assert (await first(body(expectedRevisions=expected)))["taskId"]
    assert list(start.await_args.kwargs["temporary_sessions"]) == [allowed, again]
    start.reset_mock()

    items[off].Schedule.Days = items[allowed].Schedule.Days
    await items[off].commit()
    changed = await first(body(expectedRevisions=expected))
    assert changed["code"] == "temporary_plan_changed" and not changed["taskId"]
    mixed = await first(body(preview=True))
    assert (await first(body(expectedRevisions={qid: mixed["planRevision"]})))[
        "code"
    ] == "unsupported_target"
    forged = await first(
        body(
            expectedRevisions={qid: mixed["planRevision"]},
            confirmedMain={(off, bad_sid)},
        )
    )
    assert forged["code"] == "unsupported_target" and not forged["taskId"]
    start.assert_not_awaited()


@pytest.mark.asyncio
async def test_filtered_empty_preview_never_becomes_run_all(scheduler, monkeypatch):
    manager, _, queues, sid = scheduler
    start = AsyncMock()
    monkeypatch.setattr("app.core.TaskManager", manager)
    monkeypatch.setattr(manager, "start", start)
    qid = queues.add(QueueConfig)
    await queues.commit()
    items = queues[qid].QueueItem
    items.add(QueueItem, payload={"Info": {"ScriptId": sid}, "Schedule": {"Days": []}})
    items.add(QueueItem, payload={"Info": {"ScriptId": sid, "UserIds": [uuid4()]}})
    await items.commit()
    check = Mock()
    monkeypatch.setattr("app.task.runtime.temporary.query_task_reason", check)
    plan = (await temporary_start(TemporaryStart(targets=[qid], preview=True)))[
        "results"
    ][0]
    assert (plan["items"], plan["code"]) == ([], "no_runnable_tasks")
    for expected, code in (
        ({}, "temporary_plan_changed"),
        ({qid: plan["planRevision"]}, "unsupported_target"),
    ):
        row = (
            await temporary_start(
                TemporaryStart(targets=[qid], expectedRevisions=expected)
            )
        )["results"][0]
        assert row["taskId"] == "" and row["code"] == code
    check.assert_not_called()
    start.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change", ["account", "power", "delay", "before", "after", "mode"]
)
async def test_main_confirmation_expires_when_plan_changes(
    scheduler, monkeypatch, change, tmp_path
):
    manager, scripts, queues, sid = scheduler
    catalog = mock_session_catalog(monkeypatch)
    mock_adapter_capability(monkeypatch).unsupported_execution_sessions = (
        "child_session",
    )
    monkeypatch.setattr("app.core.TaskManager", manager)
    start = AsyncMock()
    monkeypatch.setattr(manager, "start", start)
    u1, u2 = scripts[sid].users.keys()
    qid = queues.add(QueueConfig)
    await queues.commit()
    items = queues[qid].QueueItem
    item = items.add(QueueItem, payload={"Info": {"ScriptId": sid, "UserIds": [u1]}})
    await items.commit()
    queue = queues[qid]
    if change == "delay":
        queue.Info.AfterAccomplish = PowerSignal.SHUTDOWN
        await queue.commit()
    plan = (await temporary_start(TemporaryStart(targets=[qid], preview=True)))[
        "results"
    ][0]
    assert plan["items"][0]["reason"] == "plugin_unsupported"
    if change == "account":
        items[item].Info.UserIds = [u2]
        await items[item].commit()
    elif change == "mode":
        monkeypatch.setattr(catalog, "local_mode", lambda: "local-rdp")
    else:
        path = tmp_path / "hook.bat"
        path.touch()
        if change == "power":
            queue.Info.AfterAccomplish = PowerSignal.SHUTDOWN
        elif change == "delay":
            queue.Info.AfterAccomplishDelay = 5
        elif change == "before":
            queue.Info.ScriptBeforeTask = path
            queue.Info.IfScriptBeforeTask = True
        else:
            queue.Info.ScriptAfterTask = path
            queue.Info.IfScriptAfterTask = True
        await queue.commit()
    row = (
        await temporary_start(
            TemporaryStart(
                targets=[qid],
                expectedRevisions={qid: plan["planRevision"]},
                confirmedMain={(item, sid)},
                mainOnly=True,
            )
        )
    )["results"][0]
    assert row["code"] == "temporary_plan_changed" and not row["taskId"]
    start.assert_not_awaited()


@pytest.mark.asyncio
async def test_main_only_mode_change_during_l1_does_not_register(
    scheduler, monkeypatch
):
    manager, _, _, sid = scheduler
    catalog = mock_session_catalog(monkeypatch)
    mock_adapter_capability(monkeypatch).unsupported_execution_sessions = (
        "child_session",
    )
    monkeypatch.setattr("app.core.TaskManager", manager)
    row = (await temporary_start(TemporaryStart(targets=[sid], preview=True)))[
        "results"
    ][0]

    def switch_during_check(*args):
        # 模拟 L1 最后一项复核仍然不兼容，但等待期间用户切换了会话模式。
        monkeypatch.setattr(catalog, "local_mode", lambda: "local-rdp")
        return "plugin_unsupported"

    monkeypatch.setattr(
        "app.task.runtime.admission.query_task_reason", switch_during_check
    )
    result = await temporary_start(
        TemporaryStart(
            targets=[sid],
            confirmedMain={(sid, sid)},
            mainOnly=True,
            expectedRevisions={sid: row["planRevision"]},
        )
    )
    assert result["results"][0]["code"] == "temporary_plan_changed"
    assert manager.idle and not manager.task_handler and not manager.task_info


@pytest.mark.asyncio
@pytest.mark.parametrize("later_target", [False, True])
async def test_preview_discards_candidates_lost_during_probe(
    scheduler, monkeypatch, later_target
):
    _, _, queues, sid = scheduler
    qid = queues.add(QueueConfig)
    await queues.commit()
    items = queues[qid].QueueItem
    uid = items.add(QueueItem, payload={"Info": {"ScriptId": sid}})
    await items.commit()
    probing, release = asyncio.Event(), asyncio.Event()
    calls = 0

    from app.task.runtime.temporary import preview

    async def checked_preview(*args):
        rows = await preview(*args)
        nonlocal calls
        calls += 1
        if calls == (2 if later_target else 1):
            probing.set()
            await release.wait()
        return rows

    monkeypatch.setattr("app.api.desktop_session.preview", checked_preview)
    targets = [qid, sid] if later_target else [qid]
    task = asyncio.create_task(
        temporary_start(TemporaryStart(targets=targets, preview=True))
    )
    try:
        await asyncio.wait_for(probing.wait(), 2)
        items[uid].Schedule.Days = []
        await items[uid].commit()
    finally:
        release.set()
    rows = (await task)["results"]
    assert rows[0]["code"] == "temporary_plan_changed"
    assert not rows[0]["items"] and "planRevision" not in rows[0]
    if later_target:
        assert not rows[1]["code"] and rows[1]["planRevision"]


@pytest.mark.asyncio
async def test_empty_after_preview_does_not_acquire_session(scheduler, monkeypatch):
    _, _, queues, sid = scheduler
    catalog = mock_session_catalog(monkeypatch)
    acquire = AsyncMock(side_effect=AssertionError("must not connect"))
    monkeypatch.setattr(catalog, "acquire_session_lease", acquire)
    monkeypatch.setattr(
        "app.task.runtime.temporary.query_task_reason",
        Mock(return_value=None),
    )
    qid = queues.add(QueueConfig)
    await queues.commit()
    items = queues[qid].QueueItem
    uid = items.add(QueueItem, payload={"Info": {"ScriptId": sid}})
    await items.commit()
    row = (await temporary_start(TemporaryStart(targets=[qid], preview=True)))[
        "results"
    ][0]
    items[uid].Schedule.Days = []
    await items[uid].commit()
    view = View(
        attachmentId=uuid4().hex,
        owner=1,
        bounds=(0, 0, 100, 100),
        resolution="primary",
        forTask=True,
        expectedRevisions={qid: row["planRevision"]},
    )
    request = SimpleNamespace(
        receive=AsyncMock(return_value={"type": "http.disconnect"})
    )
    assert await attach(view, request) == {"code": "temporary_plan_changed"}
    acquire.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["plugin_unavailable", "invalid_device"])
async def test_unavailable_target_is_not_a_main_desktop_grant(
    scheduler, monkeypatch, reason
):
    manager, _, _, sid = scheduler
    monkeypatch.setattr("app.core.TaskManager", manager)
    start = AsyncMock()
    monkeypatch.setattr(manager, "start", start)
    monkeypatch.setattr(
        "app.task.runtime.temporary.query_task_reason",
        Mock(return_value=reason),
    )
    plan = (await temporary_start(TemporaryStart(targets=[sid], preview=True)))[
        "results"
    ][0]
    assert (plan["code"], plan["reason"]) == (
        "unsupported_target",
        reason,
    )
    out = await temporary_start(
        TemporaryStart(
            targets=[sid],
            expectedRevisions={sid: plan["planRevision"]},
            confirmedMain={(sid, sid)},
            mainOnly=True,
        )
    )
    assert out["results"][0]["taskId"] == ""
    start.assert_not_awaited()


@pytest.mark.asyncio
async def test_l1_rejects_account_swap_after_launch_preflight_before_allocating_task(
    scheduler, monkeypatch
):
    from unittest.mock import Mock

    from app.models.task import TaskItem

    manager, scripts, queues, sid = scheduler
    mock_adapter_capability(monkeypatch).unsupported_execution_sessions = (
        "child_session",
    )
    monkeypatch.setattr("app.core.TaskManager", manager)
    u1, u2 = scripts[sid].users.keys()
    qid = queues.add(QueueConfig)
    await queues.commit()
    items = queues[qid].QueueItem
    item = items.add(QueueItem, payload={"Info": {"ScriptId": sid, "UserIds": [u1]}})
    await items.commit()

    request = TemporaryStart(targets=[qid], preview=True)
    previewed = (await temporary_start(request))["results"][0]
    start = manager.start

    async def change_then_start(*args, **kwargs):
        # 模拟弹窗确认后的第二个窗口：launch 已重算，但 L1 尚未取得配置事务。
        items[item].Info.UserIds = [u2]
        await items[item].commit()
        return await start(*args, **kwargs)

    monkeypatch.setattr(manager, "start", change_then_start)
    build = Mock(wraps=TaskItem.build)
    monkeypatch.setattr(TaskItem, "build", build)

    out = await temporary_start(
        TemporaryStart(
            targets=[qid],
            confirmedMain={(item, sid)},
            mainOnly=True,
            expectedRevisions={qid: previewed["planRevision"]},
        )
    )
    row = out["results"][0]
    assert (row["code"], row["taskId"]) == ("temporary_plan_changed", "")
    build.assert_not_called()
    assert not manager.task_handler


@pytest.mark.asyncio
@pytest.mark.parametrize("modern", [False, True], ids=["legacy", "sdk"])
async def test_main_confirmation_expires_when_same_account_is_enabled(
    scheduler, monkeypatch, modern
):
    from app.config import ConfigCollection, config_manager
    from app.core import Config
    from app.models.config import ScriptEntry, UserEntry

    manager, scripts, _, sid = scheduler
    mock_adapter_capability(monkeypatch).unsupported_execution_sessions = (
        "child_session",
    )
    monkeypatch.setattr("app.core.TaskManager", manager)
    start = AsyncMock()
    monkeypatch.setattr(manager, "start", start)
    if modern:
        scripts = ConfigCollection.build([ScriptEntry])
        monkeypatch.setattr(Config, "ScriptConfig", scripts)
        monkeypatch.setitem(config_manager._collections, "ScriptConfig", scripts)
        await scripts.activate()
        sid = scripts.add(ScriptEntry)
        await scripts.commit()
        users = scripts[sid].users
        account = users.add(UserEntry, payload={"info": {"enabled": False}})
        await users.commit()
    else:
        users = scripts[sid].users
        account = next(users.keys())
        users[account].info.enabled = False
        await users[account].commit()
    out = await temporary_start(TemporaryStart(targets=[sid], preview=True))
    plan = out["results"][0]
    assert plan["items"][0]["reason"] == "plugin_unsupported"
    users[account].info.enabled = True
    await users[account].commit()
    out = await temporary_start(
        TemporaryStart(
            targets=[sid],
            confirmedMain={(sid, sid)},
            mainOnly=True,
            expectedRevisions={sid: plan["planRevision"]},
        )
    )
    row = out["results"][0]
    assert (row["code"], row["taskId"]) == ("temporary_plan_changed", "")
    start.assert_not_awaited()
