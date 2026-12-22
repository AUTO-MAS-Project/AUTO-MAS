"""临时派发只接受当前可执行且已经预览的任务范围。"""

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.api.desktop_session import TemporaryStart, temporary_start
from app.models.config import GeneralConfig, QueueConfig, QueueItem
from tests.support.scheduler import scheduler as scheduler
from tests.support.session_admission import mock_session_catalog


@pytest.mark.asyncio
async def test_local_preview_ignores_off_day_and_deleted_scope_then_rechecks(
    scheduler, monkeypatch
):
    manager, scripts, queues, sid = scheduler
    mock_session_catalog(monkeypatch)
    start = AsyncMock(return_value=uuid4())
    monkeypatch.setattr("app.core.TaskManager", manager)
    monkeypatch.setattr(manager, "start", start)
    bad_sid = scripts.add(GeneralConfig)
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
    check = AsyncMock(
        side_effect=lambda script, _: (
            None if script.uid == sid else "unsupported_config"
        )
    )
    monkeypatch.setattr("app.execution_session.temporary.query_task_reason", check)

    def body(**kw):
        return TemporaryStart(targets=[qid], channelId="a", **kw)

    async def first(req):
        return (await temporary_start(req))["results"][0]

    plan = await first(body(preview=True))
    assert [r["itemId"] for r in plan["items"]] == [str(allowed), str(again)]
    assert [call.args[0].uid for call in check.await_args_list] == [sid, sid]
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
    check = AsyncMock()
    monkeypatch.setattr("app.execution_session.temporary.query_task_reason", check)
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
    check.assert_not_awaited()
    start.assert_not_awaited()


@pytest.mark.asyncio
async def test_main_confirmation_expires_when_item_account_scope_changes(
    scheduler, monkeypatch
):
    manager, scripts, queues, sid = scheduler
    monkeypatch.setattr("app.core.TaskManager", manager)
    start = AsyncMock()
    monkeypatch.setattr(manager, "start", start)
    u1, u2 = scripts[sid].UserData.keys()
    qid = queues.add(QueueConfig)
    await queues.commit()
    items = queues[qid].QueueItem
    item = items.add(QueueItem, payload={"Info": {"ScriptId": sid, "UserIds": [u1]}})
    await items.commit()
    # GeneralConfig 是既有、不声明分身能力的托管，触发真实的明确主桌面确认。
    plan = (await temporary_start(TemporaryStart(targets=[qid], preview=True)))[
        "results"
    ][0]
    assert plan["items"][0]["reason"] == "unsupported_config"
    items[item].Info.UserIds = [u2]
    await items[item].commit()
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
async def test_unavailable_plugin_is_not_a_main_desktop_grant(scheduler, monkeypatch):
    manager, _, _, sid = scheduler
    monkeypatch.setattr("app.core.TaskManager", manager)
    start = AsyncMock()
    monkeypatch.setattr(manager, "start", start)
    monkeypatch.setattr(
        "app.execution_session.temporary.query_task_reason",
        AsyncMock(return_value="plugin_unavailable"),
    )
    plan = (await temporary_start(TemporaryStart(targets=[sid], preview=True)))[
        "results"
    ][0]
    assert (plan["code"], plan["reason"]) == (
        "unsupported_target",
        "plugin_unavailable",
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
    monkeypatch.setattr("app.core.TaskManager", manager)
    u1, u2 = scripts[sid].UserData.keys()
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
        monkeypatch.setattr(
            "app.execution_session.temporary.query_task_reason",
            AsyncMock(return_value="unsupported_config"),
        )
    else:
        users = scripts[sid].UserData
        account = next(users.keys())
        users[account].Info.Status = False
        await users[account].commit()
    out = await temporary_start(TemporaryStart(targets=[sid], preview=True))
    plan = out["results"][0]
    assert plan["items"][0]["reason"] == "unsupported_config"
    if modern:
        users[account].info.enabled = True
    else:
        users[account].Info.Status = True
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
