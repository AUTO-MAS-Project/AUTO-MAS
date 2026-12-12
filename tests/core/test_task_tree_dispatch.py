"""任务创建、信息树身份与内建/插件分流的隔离回归。"""

import asyncio
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from typing import cast
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest

from app.config import ConfigCollection
from app.core import Config, Publisher
from app.core.background_tasks import BackgroundTaskRegistry
from app.core.ws import protocol
from app.models.config import (
    GeneralConfig,
    QueueConfig,
    QueueItem,
)
from app.models.task import TaskMode, TaskTriggerReason
from app.task.general.manager import GeneralManager
from app.utils.contracts.power import PowerSignal
from tests.support.scheduler import Builtin
from tests.support.scheduler import scheduler as scheduler


@pytest.mark.asyncio
async def test_repeated_queue_items_run_in_order_with_independent_identity(
    scheduler, monkeypatch
):
    manager, _, queues, sid = scheduler
    qid = queues.add(QueueConfig, payload={"Info": {"Name": "queue"}})
    await queues.commit()
    children = {}
    for position in range(3):
        item_id = queues[qid].QueueItem.add(
            QueueItem, payload={"Info": {"ScriptId": str(sid)}}
        )
        children[position] = {"uid": str(item_id), "params": {"position": position}}
    await queues[qid].QueueItem.commit()
    calls = []

    class ObservedBuiltin(Builtin):
        async def main_task(self):
            assert self.context is not None
            calls.append(self.context.params["position"])
            await super().main_task()

    monkeypatch.setattr(
        manager,
        "manager_factories",
        {GeneralConfig: lambda script: ObservedBuiltin(script)},
    )
    uid = await manager.start(
        TaskMode.AUTO_PROXY, {0: {"uid": str(qid), "children": children}}
    )
    assert manager.get_runtime_snapshot().tasks[0].targetId == str(qid)
    run = manager.task_handler[uid]
    await asyncio.wait_for(run.accomplish.wait(), 4)
    assert run.task_info.status == "success", (
        run.error,
        [(s.status, s.log) for s in run.task_info.script_list],
    )
    scripts = run.task_info.script_list
    assert calls == [0, 1, 2]
    assert len(scripts) == 3 and len({script.uid for script in scripts}) == 3
    assert {script.info.script_type for script in scripts} == {"General"}


@pytest.mark.asyncio
async def test_queue_account_scope_keeps_valid_accounts_and_accepts_manual_override(
    scheduler,
    monkeypatch,
):
    manager, scripts, queues, sid = scheduler
    first, second = scripts[sid].UserData.keys()
    deleted = uuid4()
    qid = queues.add(
        QueueConfig, payload={"Info": {"AfterAccomplish": PowerSignal.SHUTDOWN}}
    )
    await queues.commit()
    items = queues[qid].QueueItem
    restricted = items.add(
        QueueItem, payload={"Info": {"ScriptId": sid, "UserIds": [first, deleted]}}
    )
    items.add(QueueItem, payload={"Info": {"ScriptId": sid, "UserIds": [deleted]}})
    items.add(QueueItem, payload={"Info": {"ScriptId": sid}})
    await items.commit()

    set_signal = AsyncMock()
    monkeypatch.setattr("app.core.Power.set_signal", set_signal)
    task_id = await manager.start(
        TaskMode.AUTO_PROXY, {0: {"uid": str(qid)}}, trigger=TaskTriggerReason.TIMED
    )
    run = manager.task_handler[task_id]
    await asyncio.wait_for(run.accomplish.wait(), 4)
    set_signal.assert_awaited_once_with(PowerSignal.SHUTDOWN, overwrite=False, delay=60)
    assert run.task_info.status == "success"
    rows = run.task_info.script_list
    assert [[u.user_id for u in row.user_list] for row in rows] == [
        [str(first)],
        [],
        [str(first), str(second)],
    ]
    assert rows[1].status == "跳过"
    assert "指定账号已全部失效" in rows[1].log

    task_id = await manager.start(
        TaskMode.AUTO_PROXY,
        {
            0: {
                "uid": str(qid),
                "children": {
                    0: {"uid": str(restricted), "children": {0: {"uid": str(second)}}}
                },
            }
        },
    )
    run = manager.task_handler[task_id]
    await asyncio.wait_for(run.accomplish.wait(), 4)
    assert [u.user_id for u in run.task_info.script_list[0].user_list] == [str(second)]
    assert items[restricted].Info.UserIds == [first, deleted]


@pytest.mark.asyncio
async def test_queue_with_only_deleted_selected_accounts_skips_shutdown(scheduler):
    manager, scripts, queues, sid = scheduler
    first, _ = scripts[sid].UserData.keys()
    qid = queues.add(
        QueueConfig, payload={"Info": {"AfterAccomplish": PowerSignal.SHUTDOWN}}
    )
    await queues.commit()
    items = queues[qid].QueueItem
    items.add(QueueItem, payload={"Info": {"ScriptId": sid, "UserIds": [first]}})
    await items.commit()
    scripts[sid].UserData.remove(first)
    await scripts[sid].UserData.commit()

    with patch("app.core.Power.set_signal", AsyncMock()) as set_signal:
        task_id = await manager.start(
            TaskMode.AUTO_PROXY, {0: {"uid": str(qid)}}, trigger=TaskTriggerReason.TIMED
        )
        run = manager.task_handler[task_id]
        await asyncio.wait_for(run.accomplish.wait(), 4)

    row = run.task_info.script_list[0]
    assert row.status == "跳过"
    assert not row.users
    set_signal.assert_not_awaited()
    assert any(
        call.kwargs["id"] == str(task_id)
        and call.kwargs["type"] == protocol.TASK_NOTICE
        and call.kwargs["data"].level == "warning"
        and "跳过完成后电源操作" in call.kwargs["data"].message
        for call in cast(AsyncMock, Publisher.send).await_args_list
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("keep_valid_item", [False, True])
async def test_queue_power_after_selected_account_deleted_during_pre_script(
    scheduler, isolated_app_paths, tmp_path, monkeypatch, keep_valid_item
):
    manager, scripts, queues, sid = scheduler
    script = scripts[sid]
    first, second = script.UserData.keys()
    pre_script = tmp_path / "before.py"
    pre_script.touch()
    executable = tmp_path / "script.exe"
    executable.touch()
    script.Script.ScriptPath = executable
    script.Script.ConfigPathMode = "File"
    script.Script.ConfigPath = tmp_path / "settings.ini"
    script.Script.LogPath = tmp_path / "script.log"
    await script.commit()
    qid = queues.add(
        QueueConfig,
        payload={
            "Info": {
                "AfterAccomplish": PowerSignal.SHUTDOWN,
                "IfScriptBeforeTask": True,
                "ScriptBeforeTask": pre_script,
            }
        },
    )
    await queues.commit()
    items = queues[qid].QueueItem
    items.add(QueueItem, payload={"Info": {"ScriptId": sid, "UserIds": [first]}})
    if keep_valid_item:
        items.add(QueueItem, payload={"Info": {"ScriptId": sid, "UserIds": [second]}})
    await items.commit()

    before_started = asyncio.Event()
    before_finished = asyncio.Event()

    async def wait_in_pre_script(path, label):
        assert path == pre_script
        before_started.set()
        await before_finished.wait()

    async def run_script_account(self, user, task):
        await user.set_state(status="完成")

    monkeypatch.chdir(isolated_app_paths.work_path)
    monkeypatch.setattr(manager, "manager_factories", {GeneralConfig: GeneralManager})
    monkeypatch.setattr(GeneralManager, "run_user_task", run_script_account)
    monkeypatch.setattr("app.task.general.manager.Notify", AsyncMock())
    monkeypatch.setattr(
        "app.task.script_expander.execute_script_task", wait_in_pre_script
    )

    with patch("app.core.Power.set_signal", AsyncMock()) as set_signal:
        task_id = await manager.start(
            TaskMode.AUTO_PROXY, {0: {"uid": str(qid)}}, trigger=TaskTriggerReason.TIMED
        )
        run = manager.task_handler[task_id]
        await asyncio.wait_for(before_started.wait(), 4)
        assert [u.user_id for u in run.task_info.script_list[0].user_list] == [
            str(first)
        ]
        script.UserData.remove(first)
        await script.UserData.commit()
        before_finished.set()
        await asyncio.wait_for(run.accomplish.wait(), 4)

    assert run.task_info.status == "success", run.task_info.script_list[0].log
    assert not run.task_info.script_list[0].user_list
    if keep_valid_item:
        (user,) = run.task_info.script_list[1].user_list
        assert user.user_id == str(second)
        assert user.status == "完成"
        set_signal.assert_awaited_once_with(
            PowerSignal.SHUTDOWN, overwrite=False, delay=60
        )
    else:
        set_signal.assert_not_awaited()
        assert any(
            call.kwargs["id"] == str(task_id)
            and call.kwargs["type"] == protocol.TASK_NOTICE
            and call.kwargs["data"].level == "warning"
            and "跳过完成后电源操作" in call.kwargs["data"].message
            for call in cast(AsyncMock, Publisher.send).await_args_list
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("expired", [True, False])
@pytest.mark.parametrize("failure", ["missing_log", "device"])
async def test_general_queue_power_when_preparation_fails(
    scheduler, isolated_app_paths, tmp_path, monkeypatch, expired, failure
):
    manager, scripts, queues, sid = scheduler
    script = scripts[sid]
    first, _ = script.UserData.keys()
    executable = tmp_path / "script.exe"
    executable.touch()
    script.Script.ScriptPath = executable
    script.Script.ConfigPathMode = "File"
    script.Script.ConfigPath = tmp_path / "settings.ini"
    if failure == "device":
        script.Script.LogPath = tmp_path / "script.log"
    await script.commit()
    if expired:
        script.UserData[first].Info.RemainedDay = 0
        await script.UserData[first].commit()

    qid = queues.add(
        QueueConfig, payload={"Info": {"AfterAccomplish": PowerSignal.SHUTDOWN}}
    )
    await queues.commit()
    items = queues[qid].QueueItem
    items.add(QueueItem, payload={"Info": {"ScriptId": sid, "UserIds": [first]}})
    await items.commit()

    subscribe_device = AsyncMock(side_effect=RuntimeError("模拟器已被占用"))
    monkeypatch.chdir(isolated_app_paths.work_path)
    monkeypatch.setattr(manager, "manager_factories", {GeneralConfig: GeneralManager})
    monkeypatch.setattr("app.task.general.manager.Notify", AsyncMock())
    monkeypatch.setattr(
        "app.task.script_expander.acquire_configured_device", subscribe_device
    )

    with patch("app.core.Power.set_signal", AsyncMock()) as set_signal:
        task_id = await manager.start(
            TaskMode.AUTO_PROXY, {0: {"uid": str(qid)}}, trigger=TaskTriggerReason.TIMED
        )
        run = manager.task_handler[task_id]
        await asyncio.wait_for(run.accomplish.wait(), 4)

    (row,) = run.task_info.script_list
    if failure == "device":
        subscribe_device.assert_awaited_once()
    else:
        subscribe_device.assert_not_awaited()
        assert row.status == "异常"
    assert [user.user_id for user in row.user_list] == [str(first)]
    if expired:
        set_signal.assert_not_awaited()
    else:
        set_signal.assert_awaited_once_with(
            PowerSignal.SHUTDOWN, overwrite=False, delay=60
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario", ["display_only", "admitted_then_skipped", "legacy"]
)
async def test_queue_power_distinguishes_displayed_users_from_admission(
    scheduler, monkeypatch, scenario
):
    from app.models.task import TaskUserItem

    manager, scripts, queues, sid = scheduler
    accounts = scripts[sid].UserData
    selected = next(iter(accounts.keys()))
    qid = queues.add(
        QueueConfig, payload={"Info": {"AfterAccomplish": PowerSignal.SHUTDOWN}}
    )
    await queues.commit()
    items = queues[qid].QueueItem
    items.add(QueueItem, payload={"Info": {"ScriptId": sid, "UserIds": [selected]}})
    await items.commit()

    class EmbeddedManager(Builtin):
        async def main_task(self):
            script = self.script_info
            if scenario != "legacy":
                script.report_account_admission(False)
            await script.set_users(
                [TaskUserItem(user_id=str(selected), name="候选账号", status="等待")]
            )
            if scenario == "admitted_then_skipped":
                script.report_account_admission(True)
                script.report_account_admission(False)
            if scenario != "display_only":
                # 准入后配置失效，队列结算不能按最新配置撤销已发生的准入。
                accounts.remove(selected)
                await accounts.commit()
            await script.user_list[0].set_state(status="跳过")
            await script.set_state(status="完成")

    monkeypatch.setattr(manager, "manager_factories", {GeneralConfig: EmbeddedManager})
    with patch("app.core.Power.set_signal", AsyncMock()) as set_signal:
        task_id = await manager.start(
            TaskMode.AUTO_PROXY, {0: {"uid": str(qid)}}, trigger=TaskTriggerReason.TIMED
        )
        run = manager.task_handler[task_id]
        await asyncio.wait_for(run.accomplish.wait(), 4)

    (script,) = run.task_info.script_list
    assert run.task_info.status == "success", script.log
    (user,) = script.user_list
    assert (user.user_id, user.name, user.status) == (str(selected), "候选账号", "跳过")
    if scenario == "display_only":
        set_signal.assert_not_awaited()
    else:
        set_signal.assert_awaited_once_with(
            PowerSignal.SHUTDOWN, overwrite=False, delay=60
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["deleted", "mixed", "failed"])
async def test_plugin_queue_power_uses_locked_account_admission(
    scheduler, tmp_path, monkeypatch, scenario
):
    from app.config import collection
    from app.core import Plugin
    from app.models.config import PluginRecord, ScriptEntry, UserEntry
    from app.plugin.base.script import ScriptTypeDecl
    from app.task import AutoProxyWorker, UserExpander

    manager, scripts, queues, _ = scheduler

    class Account(UserEntry):
        pass

    class AdapterScript(ScriptEntry):
        users: ConfigCollection[Account] = collection(Account)  # pyright: ignore[reportIncompatibleVariableOverride]

    class Worker(AutoProxyWorker):
        async def main_logic(self) -> None:
            if scenario == "failed":
                raise RuntimeError("账号运行失败")
            await self.user_info.set_state(status="完成")

    class Expander(UserExpander[AdapterScript]):
        def build_worker(self, user, config, *, device=None):
            return Worker(self, user, config, device=device)

    scripts.add_type(AdapterScript)
    await scripts.commit()
    sid = scripts.add(AdapterScript)
    await scripts.commit()
    users = scripts[sid].users
    first = users.add(Account, payload={"info": {"name": "账号A"}})
    second = users.add(Account, payload={"info": {"name": "账号B"}})
    await users.commit()
    declaration = ScriptTypeDecl(
        script_type=AdapterScript, user_type=Account, expander_class=Expander
    )
    record = PluginRecord.build(info={"plugin_name": "power_probe", "state": "enabled"})
    monkeypatch.setattr(Plugin, "script_types", {record.uid: declaration})
    monkeypatch.setattr(Plugin, "list_plugins", lambda: [record])
    monkeypatch.setattr(manager, "plugin_expander", Plugin.resolve_script_expander)

    pre_script = tmp_path / "before.py"
    pre_script.touch()
    qid = queues.add(
        QueueConfig,
        payload={
            "Info": {
                "AfterAccomplish": PowerSignal.SHUTDOWN,
                "IfScriptBeforeTask": True,
                "ScriptBeforeTask": pre_script,
            }
        },
    )
    await queues.commit()
    items = queues[qid].QueueItem
    items.add(QueueItem, payload={"Info": {"ScriptId": sid, "UserIds": [first]}})
    if scenario == "mixed":
        items.add(QueueItem, payload={"Info": {"ScriptId": sid, "UserIds": [second]}})
    await items.commit()

    async def run_pre_script(path, label):
        assert path == pre_script
        if scenario != "failed":
            users.remove(first)
            await users.commit()

    monkeypatch.setattr("app.task.script_expander.execute_script_task", run_pre_script)
    with patch("app.core.Power.set_signal", AsyncMock()) as set_signal:
        task_id = await manager.start(
            TaskMode.AUTO_PROXY, {0: {"uid": str(qid)}}, trigger=TaskTriggerReason.TIMED
        )
        run = manager.task_handler[task_id]
        await asyncio.wait_for(run.accomplish.wait(), 4)

    (first_run,) = run.task_info.script_list[0].user_list
    assert first_run.user_id == str(first)
    assert first_run.status == "异常"
    if scenario == "deleted":
        set_signal.assert_not_awaited()
    else:
        if scenario == "mixed":
            (second_run,) = run.task_info.script_list[1].user_list
            assert second_run.status == "完成"
        else:
            assert "账号运行失败" in first_run.result
        set_signal.assert_awaited_once_with(
            PowerSignal.SHUTDOWN, overwrite=False, delay=60
        )


@pytest.mark.asyncio
async def test_queue_item_account_update_preserves_scope_on_unrelated_patches(
    scheduler,
):
    from app.api.queue import QueueItemUpdateIn, update_item

    _, scripts, queues, sid = scheduler
    first = next(iter(scripts[sid].UserData.keys()))
    qid = queues.add(QueueConfig)
    await queues.commit()
    items = queues[qid].QueueItem
    item_id = items.add(QueueItem, payload={"Info": {"ScriptId": sid}})
    await items.commit()
    args = str(qid), str(item_id)

    await Config.update_queue_item(
        *args, {"Info": {"UserIds": [first]}}, expected_script_id=str(sid)
    )
    await Config.update_queue_item(*args, {"Schedule": {"Days": ["Monday"]}})
    await Config.update_queue_item(*args, {"Info": {"ScriptId": str(sid)}})
    assert items[item_id].Info.UserIds == [first]
    for rejected in ([], [first, first], [uuid4()]):
        with pytest.raises(ValueError):
            await Config.update_queue_item(*args, {"Info": {"UserIds": rejected}})
    with pytest.raises(ValueError, match="托管已变更"):
        await Config.update_queue_item(
            *args, {"Info": {"UserIds": None}}, expected_script_id="-"
        )
    result = await update_item(
        QueueItemUpdateIn.model_validate(
            {
                "queueId": args[0],
                "queueItemId": args[1],
                "data": {"Info": {"ScriptId": "-"}},
            }
        )
    )
    assert result.code == 500
    assert result.message == "更换托管时请选择新托管的账号范围"
    assert items[item_id].Info.UserIds == [first]
    await Config.update_queue_item(*args, {"Info": {"ScriptId": "-", "UserIds": None}})
    assert items[item_id].Info.ScriptId == "-"
    assert items[item_id].Info.UserIds is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "reason", "expected"),
    [
        (
            "逐条",
            "complete",
            "12:16 - ✅ 成功: 领取奖励\n    12:16 - ✅ 成功: 消耗体力",
        ),
        ("汇总", "complete", "✅ 成功: 领取奖励, 消耗体力"),
        ("关闭", "complete", None),
        ("汇总", "timeout", "✅ 成功: 领取奖励, 消耗体力\n    ⚠️ 节点采集不完整"),
    ],
)
async def test_logflow_nodes_reach_completed_task_result(
    scheduler, monkeypatch, mode, reason, expected
):
    from app.task.log_flow.report import LogFlowTaskReport
    from app.utils.common.log_flow.observation import Node, SessionSummary

    manager, _, _, sid = scheduler
    timestamp = datetime.now().astimezone().replace(hour=12, minute=16).timestamp()
    pre_completion_result: list[str] = []

    class WithLogFlowNodes(Builtin):
        async def main_task(self):
            await super().main_task()
            first = self.script_info.user_list[0]
            await first.set_state(status="完成")
            summary = SessionSummary(
                reason=reason,
                nodes=(
                    Node(
                        sequence=1,
                        node_type="普通",
                        text="领取奖励",
                        source="file",
                        timestamp=timestamp,
                        status="success",
                    ),
                    Node(
                        sequence=2,
                        node_type="普通",
                        text="消耗体力",
                        source="file",
                        timestamp=timestamp,
                        status="success",
                    ),
                ),
            )
            LogFlowTaskReport(self.script_info).record(first, mode, summary)
            pre_completion_result.append(self.script_info.info.result)

    monkeypatch.setattr(manager, "manager_factories", {GeneralConfig: WithLogFlowNodes})
    uid = await manager.start(
        TaskMode.AUTO_PROXY, {0: {"uid": "-", "children": {0: {"uid": str(sid)}}}}
    )
    run = manager.task_handler[uid]
    await asyncio.wait_for(run.accomplish.wait(), 4)
    completed = next(
        call.kwargs["data"]
        for call in cast(AsyncMock, Publisher.send).call_args_list
        if call.kwargs["id"] == str(uid)
        and call.kwargs["type"] == protocol.TASK_COMPLETED
    )

    assert pre_completion_result and "领取奖励" not in pre_completion_result[0]
    assert completed.outcome == "success"
    assert ("领取奖励" in completed.result) == (mode != "关闭")
    assert ("节点采集不完整" in completed.result) == (
        reason != "complete" and mode != "关闭"
    )
    if expected:
        assert expected in completed.result
        assert completed.result.index("first:") < completed.result.index(expected)
        assert completed.result.index(expected) < completed.result.index("second:")
    assert manager.get_task_status(str(uid)).detail == completed.result


@pytest.mark.asyncio
async def test_stop_all_blocks_new_requests_and_waits_for_inflight_creation(
    scheduler, monkeypatch
):
    from app import core
    from app.models.task import TaskItem

    manager, _, _, sid = scheduler
    monkeypatch.setattr(core, "TaskManager", manager)
    entered, release = asyncio.Event(), asyncio.Event()
    activate = TaskItem.activate

    async def delayed_activate(info, **kwargs):
        entered.set()
        await release.wait()
        await activate(info, **kwargs)

    with (
        patch.object(TaskItem, "activate", delayed_activate),
        patch("app.core.Power.cancel_power_task", AsyncMock()),
    ):
        creating = asyncio.create_task(
            manager.start(
                TaskMode.AUTO_PROXY,
                {0: {"uid": "-", "children": {0: {"uid": str(sid)}}}},
            )
        )
        await asyncio.wait_for(entered.wait(), 3)
        assert not core.ChangeGate.begin("update", "wait", require_idle=True)
        stopping = asyncio.create_task(manager.stop("ALL"))
        await asyncio.sleep(0)
        try:
            with pytest.raises(RuntimeError):
                await manager.start(TaskMode.AUTO_PROXY, {})
            assert not stopping.done()
        finally:
            release.set()
        await asyncio.wait_for(creating, 3)
        await asyncio.wait_for(stopping, 3)
    assert not manager.task_handler
    assert core.ChangeGate.begin("update", "wait", require_idle=True)
    try:
        with pytest.raises(RuntimeError, match="准备重启"):
            await manager.start(TaskMode.AUTO_PROXY, {})
    finally:
        core.ChangeGate.abort("update")
    uid = await manager.start(
        TaskMode.AUTO_PROXY, {0: {"uid": "-", "children": {0: {"uid": str(sid)}}}}
    )
    run = manager.task_handler[uid]
    await asyncio.wait_for(run.accomplish.wait(), 4)
    assert run.task_info.status == "success"


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_prefetch_dispatch_waits_for_real_download_cleanup(
    scheduler, monkeypatch, tmp_path, cancel
):
    """通过真实调度验证预下载复查发生在配置锁内，任务结束或取消时等待下载停写并释放引用。"""
    from app.core.downloads import DownloadManager, download_method, download_observer
    from app.core.notify.lifecycle import NotificationTaskBase
    from app.models.schema import DownloadRequest
    from app.task import prefetch

    manager, scripts, _, sid = scheduler
    started, cleanup, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    background = BackgroundTaskRegistry()
    downloads = DownloadManager()

    async def transfer(request, path, progress):
        """模拟可完成或等待取消的下载，并在清理阶段等待测试放行以检查真实停写时机。"""
        if observer := download_observer.get():
            token = download_method.set("FluxDown")
            try:
                observer(path, 1, 2, 1)
            finally:
                download_method.reset(token)
        started.set()
        try:
            if cancel:
                await asyncio.Event().wait()
            path.write_text("artifact")
        finally:
            cleanup.set()
            if cancel:
                await release.wait()

    downloads.initialize(
        directory=tmp_path / "cache",
        max_running=1,
        attempts=1,
        retry_delay=0,
        background=background,
        transfer=transfer,
    )
    monkeypatch.setattr(prefetch, "Downloads", downloads)
    calls = []
    lock_checked = asyncio.Event()

    class PrefetchBuiltin(Builtin, NotificationTaskBase):
        @staticmethod
        async def check_prefetch(config):
            """记录预下载检查时是否已取得配置锁，并返回固定需求供前后两次检查对照。"""
            calls.append(config.is_locked)
            if config.is_locked:
                lock_checked.set()
            return [DownloadRequest(url="https://example.test/file")]

        async def main_task(self):
            """取得旧专项配置锁，确认预下载路径已传入后执行既有测试任务，最后释放锁。"""
            ticket = await NotificationTaskBase.lock_script_config(self, scripts[sid])
            try:
                assert self.script_info.info.params["prefetch_paths"]
                await super().main_task()
            finally:
                await scripts[sid].unlock(ticket)

    manager.manager_factories = {GeneralConfig: lambda script: PrefetchBuiltin(script)}
    try:
        uid = await manager.start(
            TaskMode.AUTO_PROXY, {0: {"uid": "-", "children": {0: {"uid": str(sid)}}}}
        )
        run = manager.task_handler[uid]
        await asyncio.wait_for(started.wait(), 3)
        if cancel:
            await asyncio.wait_for(lock_checked.wait(), 3)

            async def visible_prefetch():
                while True:
                    snapshot = run.task_info.current.prefetch
                    if snapshot is not None and snapshot.method:
                        return snapshot
                    await asyncio.sleep(0.01)

            snapshot = await asyncio.wait_for(visible_prefetch(), 3)
            assert snapshot.target == run.task_info.script_list[0].info.name
            assert snapshot.method == "FluxDown"
            stop = asyncio.create_task(run.stop())
            await asyncio.wait_for(cleanup.wait(), 3)
            assert not stop.done()
            release.set()
            await asyncio.wait_for(stop, 3)
            assert run.task_info.status == "cancelled"
        else:
            await asyncio.wait_for(run.accomplish.wait(), 3)
            assert run.error is None and run.task_info.status == "success"
        assert calls == [False, True]
        assert not scripts[sid].is_locked
        assert downloads.list(owner=f"task:{run.task_info.uid}") == []
    finally:
        release.set()
        await downloads.shutdown_all()
        await background.shutdown(timeout=3)


@pytest.mark.asyncio
async def test_unconfirmed_prefetch_writer_blocks_following_scripts(
    scheduler, monkeypatch, tmp_path
):
    """验证预下载无法确认停写时标记任务失败，并阻止后续专项继续运行。"""
    from app.core.downloads import DownloadManager
    from app.core.notify.lifecycle import NotificationTaskBase
    from app.models.schema import DownloadRequest
    from app.task import prefetch
    from app.utils.common.fluxdown_cli import FluxdownCancelUnconfirmed

    manager, scripts, _, sid = scheduler
    background = BackgroundTaskRegistry()
    downloads = DownloadManager()

    async def transfer(*args):
        """模拟下载器无法确认后台写入已停止，驱动调度阻断分支。"""
        raise FluxdownCancelUnconfirmed("daemon may still write")

    downloads.initialize(
        directory=tmp_path / "cache",
        max_running=1,
        attempts=1,
        retry_delay=0,
        background=background,
        transfer=transfer,
    )
    monkeypatch.setattr(prefetch, "Downloads", downloads)
    entered = []

    class UnsafeBuiltin(Builtin, NotificationTaskBase):
        @staticmethod
        async def check_prefetch(config):
            """为未确认停写场景声明固定预下载需求。"""
            return [DownloadRequest(url="https://example.test/file")]

        async def main_task(self):
            """尝试取得专项锁并记录已进入执行，供断言不安全预下载是否阻止后续业务。"""
            ticket = await NotificationTaskBase.lock_script_config(self, scripts[sid])
            entered.append(True)
            await scripts[sid].unlock(ticket)

    manager.manager_factories = {GeneralConfig: UnsafeBuiltin}
    try:
        uid = await manager.start(
            TaskMode.AUTO_PROXY, {0: {"uid": "-", "children": {0: {"uid": str(sid)}}}}
        )
        run = manager.task_handler[uid]
        await asyncio.wait_for(run.accomplish.wait(), 3)
        assert isinstance(run.error, FluxdownCancelUnconfirmed)
        assert run.task_info.status == "error"
        assert not entered
        assert not scripts[sid].is_locked
        assert not await downloads.shutdown_all()
    finally:
        await background.shutdown(timeout=3)


@pytest.mark.asyncio
async def test_recovery_summary_reaches_current_task_completion(
    scheduler, monkeypatch, tmp_path
):
    """通过真实任务完成流程验证安装恢复汇总进入任务快照和完成通知。"""
    from app.core import Publisher
    from app.core.script_update import ScriptUpdateRequest, auto_recover_script_install
    from app.core.script_update_recovery import InstallInspection
    from app.core.ws import protocol

    manager, _, _, sid = scheduler
    sent = []
    monkeypatch.setattr(
        Publisher, "send", AsyncMock(side_effect=lambda **message: sent.append(message))
    )

    class Recovering(Builtin):
        async def main_task(self):
            """在专项执行中调用公共安装恢复入口，确认事件暂不单独通知，再进入普通任务流程。"""
            result = await auto_recover_script_install(
                ScriptUpdateRequest(str(sid), "MAA"),
                install_root=tmp_path,
                inspect=AsyncMock(
                    side_effect=[
                        InstallInspection(
                            pending=True,
                            healthy=True,
                            installed_version="1.1.0",
                            updated_confirmed=True,
                        ),
                        InstallInspection(
                            pending=False,
                            healthy=True,
                            installed_version="1.1.0",
                            updated_confirmed=True,
                        ),
                    ]
                ),
                acknowledge=AsyncMock(),
                reinstall=AsyncMock(),
            )
            assert result == "verified"
            assert not any(message["type"] == protocol.TASK_NOTICE for message in sent)
            await super().main_task()

    manager.manager_factories = {GeneralConfig: Recovering}
    uid = await manager.start(
        TaskMode.AUTO_PROXY, {0: {"uid": "-", "children": {0: {"uid": str(sid)}}}}
    )
    run = manager.task_handler[uid]
    await asyncio.wait_for(run.accomplish.wait(), 4)
    assert run.error is None
    assert run.task_info.info.status == "success"
    notices = [message for message in sent if message["type"] == protocol.TASK_NOTICE]
    assert len(notices) == 1
    assert "已校验安装" in notices[0]["data"].message
    completed = next(
        message["data"]
        for message in sent
        if message["type"] == protocol.TASK_COMPLETED
    )
    assert (
        completed.task.model_dump()["current"]["recovery_summary"]
        == notices[0]["data"].message
    )
    assert (
        manager.get_task(uid)["current"]["recovery_summary"]
        == notices[0]["data"].message
    )


@pytest.mark.asyncio
async def test_cycle_waits_for_configured_desktop_before_recording_admission(
    scheduler, monkeypatch, tmp_path
):
    from app.core import timer
    from app.core.desktop_session.lifecycle import _DesktopSessionLifecycle
    from app.utils.common.process.session import (
        DesktopProcessTarget,
        desktop_process_target,
    )

    manager, _, queues, _ = scheduler
    qid = queues.add(
        QueueConfig,
        payload={"Info": {"CycleEnabled": True, "ExecutionSession": "desktop"}},
    )
    await queues.commit()
    service = _DesktopSessionLifecycle()
    monkeypatch.setattr(timer, "DesktopSessionLifecycle", service)
    monkeypatch.setattr("app.core.TaskManager", manager)
    monkeypatch.setenv("AUTO_MAS_DEVELOPER_AUTOMATION", "1")
    clock = timer._MainTimer()
    await clock.timed_start()
    assert queues[qid].Cycle.LastRunAt is None
    assert not manager.task_info

    monkeypatch.setattr(
        service,
        "_connected_target",
        lambda: DesktopProcessTarget(7, tmp_path, tmp_path),
    )
    await clock.timed_start()
    assert queues[qid].Cycle.LastRunAt is not None
    assert len(service.task_ids) == 1
    assert desktop_process_target.get() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("connected", [True, False])
async def test_desktop_login_resumes_only_the_confirmed_startup(
    scheduler, monkeypatch, tmp_path, connected
):
    from app.core import timer
    from app.core.desktop_session.lifecycle import _DesktopSessionLifecycle
    from app.models.schema import WSEnvelope
    from app.utils.common.process.session import DesktopProcessTarget

    manager, _, queues, _ = scheduler
    queues.add(
        QueueConfig,
        payload={"Info": {"StartUpMode": "Always", "ExecutionSession": "desktop"}},
    )
    await queues.commit()
    service = _DesktopSessionLifecycle()
    monkeypatch.setattr(timer, "DesktopSessionLifecycle", service)
    monkeypatch.setattr("app.core.TaskManager", manager)
    monkeypatch.setenv("AUTO_MAS_DEVELOPER_AUTOMATION", "1")
    clock = timer._MainTimer()

    def notices():
        return [
            c.kwargs["data"]["requestId"]
            for c in cast(AsyncMock, Publisher.send).call_args_list
            if c.kwargs["type"] == protocol.DESKTOP_SESSION_LOGIN_NEEDED
        ]

    await clock.timed_start(startup=True)
    await clock.timed_start()
    assert len(notices()) == 1
    reply = WSEnvelope(
        id=protocol.ID_MAIN,
        type=protocol.DESKTOP_SESSION_LOGIN_FINISHED,
        data={"requestId": notices()[0], "retryStartup": connected},
    )
    clock.finish_desktop_login(reply)
    if not connected:
        queues.add(
            QueueConfig,
            payload={"Info": {"CycleEnabled": True, "ExecutionSession": "desktop"}},
        )
        await queues.commit()
        await clock.timed_start()
        await clock.timed_start()
        assert len(set(notices())) == len(notices()) == 2
    monkeypatch.setattr(
        service,
        "_connected_target",
        lambda: DesktopProcessTarget(7, tmp_path, tmp_path),
    )
    await clock.timed_start()
    clock.finish_desktop_login(reply)
    await clock.timed_start()
    assert len(manager.task_info) == 1
    task = next(iter(manager.task_info.values()))
    assert task.info.trigger.value == ("startup" if connected else "cycle")


@pytest.mark.asyncio
async def test_desktop_queue_rechecks_plugin_before_admission(
    scheduler, monkeypatch, tmp_path
):
    from dataclasses import replace

    from auto_mas_core import (
        AutoProxyWorker,
        ConfigCollection,
        DesktopSessionRunFields,
        ScriptEntry,
        ScriptTypeDecl,
        UserEntry,
        UserExpander,
        collection,
    )
    from pydantic import Field

    from app.api.queue import QueueSetInBase, add_item
    from app.core import Plugin
    from app.core.desktop_session.lifecycle import _DesktopSessionLifecycle
    from app.models.config import PluginRecord
    from app.plugin.calls import CallGate
    from app.plugin.types import PluginState
    from app.utils.common.process.session import DesktopProcessTarget

    class ProbeUser(UserEntry):
        pass

    class BaseProbeScript(ScriptEntry):
        class RunFields(DesktopSessionRunFields):
            AllowDesktop: bool = True

        users: ConfigCollection[ProbeUser] = collection(ProbeUser)  # pyright: ignore[reportIncompatibleVariableOverride]
        Run: RunFields = Field(default_factory=RunFields)

    class ProbeScript(BaseProbeScript):
        pass

    class ProbeWorker(AutoProxyWorker):
        async def main_logic(self):
            await self.user_info.set_state(status="完成")

    class ProbeExpander(UserExpander[ProbeScript]):
        def build_worker(self, user, config, *, device=None):
            return ProbeWorker(self, user, config, device=device)

    def check_desktop_session(config, elevated):
        if not elevated:
            return "admin_required"
        return None if config.Run.AllowDesktop else "unsupported_config"

    manager, scripts, queues, _ = scheduler
    scripts.add_type(BaseProbeScript)
    scripts.add_type(ProbeScript)
    await scripts.commit()
    sid = scripts.add(ProbeScript, payload={"info": {"name": "Probe"}})
    await scripts.commit()
    qid = queues.add(QueueConfig)
    await queues.commit()
    record = PluginRecord.build(
        info={"plugin_name": "desktop_session_probe", "state": PluginState.ENABLED}
    )
    gate = CallGate()
    decl = ScriptTypeDecl(
        script_type=ProbeScript,
        user_type=ProbeUser,
        expander_class=ProbeExpander,
        supported_modes=(TaskMode.AUTO_PROXY,),
        desktop_session_check=check_desktop_session,
        desktop_session=lambda config: cast(ProbeScript, config).Run.AllowDesktop,
    )
    # 两个已启用的专项可复用配置基类，但各自声明运行能力。
    base_record = PluginRecord.build(
        info={"plugin_name": "base_probe", "state": PluginState.ENABLED}
    )
    base_decl = replace(decl, script_type=BaseProbeScript, desktop_session_check=None)
    monkeypatch.setattr(
        Plugin, "script_types", {base_record.uid: base_decl, record.uid: decl}
    )
    monkeypatch.setattr(Plugin, "script_classes", lambda: {"ProbeAdapter": ProbeScript})
    monkeypatch.setattr(Plugin, "list_plugins", lambda: [base_record, record])
    monkeypatch.setattr(
        Plugin, "_calls", {base_record.uid: CallGate(), record.uid: gate}
    )
    monkeypatch.setattr("app.core.TaskManager", manager)

    users = scripts[sid].users
    users.add(ProbeUser)
    await users.commit()

    item = await add_item(QueueSetInBase(queueId=str(qid)))
    assert item.code == 200, item.message
    queue_item = queues[qid].QueueItem[item.queueItemId]
    queue_item.Info.ScriptId = sid
    await queue_item.commit()

    service = _DesktopSessionLifecycle()
    monkeypatch.setattr(
        service,
        "_connected_target",
        lambda: DesktopProcessTarget(7, tmp_path, tmp_path),
    )
    monkeypatch.setattr("app.utils.IS_ELEVATED", True)
    entries = await service.dispatch_queues(
        [qid, sid], preview_only=True, main_session_queue_ids=set()
    )
    assert all(not entry["code"] for entry in entries)
    monkeypatch.setitem(
        Plugin.script_types,
        record.uid,
        replace(decl, supported_modes=(TaskMode.SCRIPT_CONFIG,)),
    )
    entries = await service.dispatch_queues(
        [qid, sid], preview_only=True, main_session_queue_ids=set()
    )
    assert [entry["reason"] for entry in entries] == ["unsupported_config"] * 2
    legacy_decl = replace(decl, desktop_session_check=None)
    monkeypatch.setitem(Plugin.script_types, record.uid, legacy_decl)
    entries = await service.dispatch_queues(
        [qid, sid], preview_only=True, main_session_queue_ids=set()
    )
    assert all(not entry["code"] for entry in entries)
    script = scripts[sid]
    script.Run.AllowDesktop = False
    await script.commit()
    entries = await service.dispatch_queues(
        [qid, sid], preview_only=False, main_session_queue_ids=set()
    )
    assert [(entry["taskId"], entry["reason"]) for entry in entries] == [
        ("", "unsupported_config")
    ] * 2
    script.Run.AllowDesktop = True
    await script.commit()
    monkeypatch.setitem(Plugin.script_types, record.uid, decl)
    monkeypatch.setattr("app.utils.IS_ELEVATED", False)
    entries = await service.dispatch_queues(
        [qid, sid], preview_only=False, main_session_queue_ids=set()
    )
    assert [(entry["taskId"], entry["reason"]) for entry in entries] == [
        ("", "admin_required")
    ] * 2
    # 错误的同步回调可能返回协程；拒绝该任务后插件仍须能正常卸载。
    monkeypatch.setitem(
        Plugin.script_types,
        record.uid,
        replace(decl, desktop_session_check=lambda *_: asyncio.sleep(0)),
    )
    entries = await service.dispatch_queues(
        [qid], preview_only=True, main_session_queue_ids=set()
    )
    assert entries[0]["reason"] == "plugin_unavailable"
    await asyncio.wait_for(gate.drain(), timeout=1)
    monkeypatch.setitem(Plugin.script_types, record.uid, decl)
    gate.accepting = False
    entries = await service.dispatch_queues(
        [qid], preview_only=False, main_session_queue_ids=set()
    )
    assert entries[0]["reason"] == "plugin_unavailable"
    assert not manager.task_handler

    # 已受理的队列可能要等桌面或前面的托管，轮到当前项时配置已改变。
    gate.accepting = True
    monkeypatch.setattr("app.utils.IS_ELEVATED", True)
    monkeypatch.setattr(manager, "plugin_expander", Plugin.resolve_script_expander)
    ready = asyncio.Event()
    monkeypatch.setattr("app.core.desktop_guard.ensure_desktop_available", ready.wait)
    entries = await service.dispatch_queues(
        [qid], preview_only=False, main_session_queue_ids=set()
    )
    run = manager.task_handler[UUID(entries[0]["taskId"])]
    script.Run.AllowDesktop = False
    await script.commit()
    ready.set()
    await asyncio.wait_for(run.accomplish.wait(), 4)
    assert run.task_info.status == "error"
    assert "unsupported_config" in run.task_info.script_list[0].log
    script.Run.AllowDesktop = True
    await script.commit()
    entries = await service.dispatch_queues(
        [qid], preview_only=False, main_session_queue_ids=set()
    )
    run = manager.task_handler[UUID(entries[0]["taskId"])]
    await asyncio.wait_for(run.accomplish.wait(), 4)
    assert run.task_info.status == "success", run.task_info.script_list[0].log


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["account", "script"])
async def test_script_config_dispatch_uses_normal_task_tree(
    scheduler, monkeypatch, scope
):
    from app.config import collection
    from app.core import Plugin
    from app.models.config import PluginRecord, ScriptEntry, UserEntry
    from app.plugin.base.script import ScriptTypeDecl
    from app.task import ScriptConfigWorker, UserExpander

    class Account(UserEntry):
        pass

    class AdapterScript(ScriptEntry):
        users: ConfigCollection[Account] = collection(Account)

    received = []
    background_id = uuid4()

    class Worker(ScriptConfigWorker):
        async def main_logic(self):
            received.append((self.user_config, self.device))
            await self.user_info.set_state(status="完成")

    class Expander(UserExpander):
        def build_worker(self, user, config, *, device=None):
            return Worker(self, user, config, device=device)

    decl = ScriptTypeDecl(
        script_type=AdapterScript,
        user_type=Account,
        expander_class=Expander,
    )
    manager, scripts, _, _ = scheduler
    scripts.add_type(AdapterScript)
    await scripts.commit()
    sid = scripts.add(AdapterScript)
    await scripts.commit()
    users = scripts[sid].users
    account_id = users.add(Account)
    await users.commit()
    record = PluginRecord.build(info={"plugin_name": "example", "state": "enabled"})
    monkeypatch.setattr(Plugin, "script_types", {record.uid: decl})
    monkeypatch.setattr(Plugin, "list_plugins", lambda: [record])
    monkeypatch.setattr(manager, "plugin_expander", Plugin.resolve_script_expander)
    finished = asyncio.Event()

    async def on_ended(*_, **__):
        finished.set()

    manager.task_ended.connect(on_ended, sender=manager)
    try:
        task_id = await manager.start(
            TaskMode.SCRIPT_CONFIG,
            {
                0: {
                    "uid": str(sid),
                    "children": {
                        0: {"uid": "default" if scope == "script" else str(account_id)}
                    },
                }
            },
            background_task_id=background_id,
        )
        active = manager.get_runtime_snapshot().tasks[0]
        assert active.backgroundTaskId == str(background_id)
        created = next(
            call.kwargs["data"]
            for call in Publisher.send.await_args_list
            if call.kwargs.get("type") == protocol.TASK_CREATED
        )
        assert created.backgroundTaskId == str(background_id)
        await asyncio.wait_for(finished.wait(), 4)
        completed = manager.get_finished_snapshot().tasks[-1]
        assert completed.backgroundTaskId == str(background_id)
        assert manager.get_task_status(str(task_id)).status == "success"
        assert received == [(None if scope == "script" else users[account_id], None)]
        assert any(
            item.taskId == str(task_id)
            for item in manager.get_finished_snapshot().tasks
        )
        assert not scripts[sid].is_locked
        assert not users[account_id].is_locked
    finally:
        manager.task_ended.disconnect(on_ended, sender=manager)


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [False, True], ids=["plugin", "legacy"])
async def test_running_log_follows_latest_account_attempt(
    scheduler, monkeypatch, legacy
):
    from app.config import collection
    from app.core import Plugin
    from app.models.config import PluginRecord, ScriptEntry, UserEntry
    from app.models.task import LogRecord
    from app.plugin.base.script import ScriptTypeDecl
    from app.task import UserExpander

    manager, scripts, _, sid = scheduler
    started_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    observed = []
    baseline = 0

    async def write_logs(script, user):
        nonlocal baseline
        root = script.task_info

        def frames():
            return [
                call.kwargs["data"]
                for call in cast(AsyncMock, Publisher.send).call_args_list
                if call.kwargs["id"] == root.task_id
                and call.kwargs["type"] == protocol.TASK_LOG_UPDATED
            ]

        def observe():
            nonlocal published
            updates = frames()
            (snapshot,) = manager.get_runtime_snapshot().tasks
            observed.append(
                (
                    [
                        (frame.log, frame.append, frame.seq)
                        for frame in updates[published:]
                    ],
                    (snapshot.log, snapshot.logSeq),
                )
            )
            published = len(updates)

        first = await user.add_log_record(started_at, LogRecord())
        (initial,) = manager.get_runtime_snapshot().tasks
        baseline = initial.logSeq
        published = len(frames())
        script.current.log = "启动游戏\n"
        await script.commit()
        observe()
        script.current.log += "切换账号\n"
        await script.commit()
        observe()
        await first.append_content("账号已登录\n")
        observe()
        await first.append_content("任务已开始\n")
        observe()

        if not legacy:
            retry = await user.add_log_record(
                started_at + timedelta(seconds=1), LogRecord(content=[""])
            )
            observe()
            script.current.log = "重试启动游戏\n"
            await script.commit()
            observe()
            await retry.set_state(content=["重试账号已登录\n"])
            observe()
            await retry.set_state(content=[])
            observe()

    if legacy:

        class LoggingBuiltin(Builtin):
            async def main_task(self):
                await self.script_info.set_current_index(0)
                await write_logs(self.script_info, self.script_info.user_list[0])
                await super().main_task()

        monkeypatch.setattr(
            manager, "manager_factories", {GeneralConfig: LoggingBuiltin}
        )
    else:

        class Account(UserEntry):
            pass

        class AdapterScript(ScriptEntry):
            users: ConfigCollection[Account] = collection(Account)  # pyright: ignore[reportIncompatibleVariableOverride]

        class LoggingExpander(UserExpander[AdapterScript]):
            defer_game_session = True

            async def dispatch_users(self, users):
                (user,) = users
                self.script_info.current.index = user.uid
                await self.script_info.commit()
                await write_logs(self.script_info, user)
                await user.set_state(status="完成")

            def build_worker(self, user, config, *, device=None):
                raise AssertionError("此测试在托管层写入日志")

        scripts.add_type(AdapterScript)
        await scripts.commit()
        sid = scripts.add(AdapterScript)
        await scripts.commit()
        users = scripts[sid].users
        users.add(Account)
        await users.commit()
        declaration = ScriptTypeDecl(
            script_type=AdapterScript, user_type=Account, expander_class=LoggingExpander
        )
        record = PluginRecord.build(
            info={"plugin_name": "log_probe", "state": "enabled"}
        )
        monkeypatch.setattr(Plugin, "script_types", {record.uid: declaration})
        monkeypatch.setattr(Plugin, "list_plugins", lambda: [record])
        monkeypatch.setattr(manager, "plugin_expander", Plugin.resolve_script_expander)

    uid = await manager.start(
        TaskMode.AUTO_PROXY, {0: {"uid": "-", "children": {0: {"uid": str(sid)}}}}
    )
    run = manager.task_handler[uid]
    await asyncio.wait_for(run.accomplish.wait(), 4)
    assert run.task_info.status == "success", run.error

    startup = "启动游戏\n切换账号\n"
    expected = [
        ([("启动游戏\n", legacy, baseline + 1)], ("启动游戏\n", baseline + 1)),
        ([("切换账号\n", True, baseline + 2)], (startup, baseline + 2)),
    ]
    if legacy:
        expected.extend([([], (startup, baseline + 2))] * 2)
    else:
        expected.extend(
            [
                (
                    [("账号已登录\n", False, baseline + 3)],
                    ("账号已登录\n", baseline + 3),
                ),
                (
                    [("任务已开始\n", True, baseline + 4)],
                    ("账号已登录\n任务已开始\n", baseline + 4),
                ),
                ([(startup, False, baseline + 5)], (startup, baseline + 5)),
                (
                    [("重试启动游戏\n", False, baseline + 6)],
                    ("重试启动游戏\n", baseline + 6),
                ),
                (
                    [("重试账号已登录\n", False, baseline + 7)],
                    ("重试账号已登录\n", baseline + 7),
                ),
                (
                    [("重试启动游戏\n", False, baseline + 8)],
                    ("重试启动游戏\n", baseline + 8),
                ),
            ]
        )
    assert observed == expected


@pytest.mark.asyncio
async def test_switching_plugin_account_clears_previous_account_prompt(
    scheduler, monkeypatch
):
    from app.config import collection
    from app.core import Plugin
    from app.models.config import PluginRecord, ScriptEntry, UserEntry
    from app.models.task import LogRecord
    from app.plugin.base.script import ScriptTypeDecl
    from app.task import AutoProxyWorker, UserExpander

    manager, scripts, _, _ = scheduler
    started_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    second_account_initial_log: list[str] = []

    class Account(UserEntry):
        pass

    class AdapterScript(ScriptEntry):
        users: ConfigCollection[Account] = collection(Account)  # pyright: ignore[reportIncompatibleVariableOverride]

    class TwoAccountWorker(AutoProxyWorker):
        async def main_logic(self) -> None:
            record = await self.user_info.add_log_record(started_at, LogRecord())
            if self.user_info.info.name == "账号A":
                self.script_info.current.log = "账号A启动提示\n"
                await self.script_info.commit()
                await record.append_content("账号A正文\n")
            else:
                (snapshot,) = manager.get_runtime_snapshot().tasks
                second_account_initial_log.append(snapshot.log)
            await self.user_info.set_state(status="完成")

    class TwoAccountExpander(UserExpander[AdapterScript]):
        defer_game_session = True

        def build_worker(self, user, config, *, device=None):
            return TwoAccountWorker(self, user, config)

    scripts.add_type(AdapterScript)
    await scripts.commit()
    sid = scripts.add(AdapterScript)
    await scripts.commit()
    users = scripts[sid].users
    users.add(Account, payload={"info": {"name": "账号A"}})
    users.add(Account, payload={"info": {"name": "账号B"}})
    await users.commit()
    declaration = ScriptTypeDecl(
        script_type=AdapterScript, user_type=Account, expander_class=TwoAccountExpander
    )
    record = PluginRecord.build(
        info={"plugin_name": "log_probe_two", "state": "enabled"}
    )
    monkeypatch.setattr(Plugin, "script_types", {record.uid: declaration})
    monkeypatch.setattr(Plugin, "list_plugins", lambda: [record])
    monkeypatch.setattr(manager, "plugin_expander", Plugin.resolve_script_expander)

    uid = await manager.start(
        TaskMode.AUTO_PROXY, {0: {"uid": "-", "children": {0: {"uid": str(sid)}}}}
    )
    run = manager.task_handler[uid]
    await asyncio.wait_for(run.accomplish.wait(), 4)
    assert run.task_info.status == "success", run.error
    assert second_account_initial_log == [""]
    (finished,) = manager.get_finished_snapshot().tasks
    assert "账号A" not in finished.log


@pytest.mark.asyncio
async def test_finished_runs_keep_final_log_for_late_clients(scheduler, monkeypatch):
    from app.models.task import LogRecord

    manager, _, _, sid = scheduler
    marker = "账号原文"

    class LoggingBuiltin(Builtin):
        async def main_task(self):
            # 多账号长日志：每个账号各有一份远超截断上限的原文
            for user in self.script_info.users.values():
                await user.add_log_record(
                    datetime.now().astimezone(),
                    LogRecord(content=[f"{marker}{n}" for n in range(30_000)]),
                )
            await self.script_info.set_log("第一行\n最后一行")
            await super().main_task()

    monkeypatch.setattr(manager, "manager_factories", {GeneralConfig: LoggingBuiltin})
    uid = await manager.start(
        TaskMode.AUTO_PROXY, {0: {"uid": "-", "children": {0: {"uid": str(sid)}}}}
    )
    assert manager.get_finished_snapshot().tasks == []
    await asyncio.wait_for(manager.task_handler[uid].accomplish.wait(), 10)

    # 运行结束后才连上的客户端仍能拿到最终日志与结果
    assert manager.get_runtime_snapshot().tasks == []
    snapshot = manager.get_finished_snapshot()
    (finished,) = snapshot.tasks
    assert finished.taskId == str(uid)
    assert finished.outcome == "success"
    assert "最后一行" in finished.log
    assert finished.logSeq is None and finished.finishedAt
    # 任务树只带身份与状态，账号日志原文不随缓存返回
    body = snapshot.model_dump_json()
    assert marker not in finished.task.model_dump_json()
    assert body.count(marker) <= finished.log.count(marker)
    assert len(body) < 400_000


@pytest.mark.asyncio
async def test_remote_start_refuses_restart_queue_when_backend_is_unsupervised(
    scheduler, monkeypatch
):
    from app.utils.contracts.power import PowerSignal
    from app.utils.remote_origin import remote_request

    manager, _, queues, sid = scheduler
    qid = queues.add(
        QueueConfig,
        payload={"Info": {"Name": "queue", "AfterAccomplish": "RestartSelf"}},
    )
    await queues.commit()
    queues[qid].QueueItem.add(QueueItem, payload={"Info": {"ScriptId": str(sid)}})
    await queues[qid].QueueItem.commit()
    assert queues[qid].Info.AfterAccomplish == PowerSignal.RESTART_SELF
    supervised = "app.utils.common.supervision.is_supervised"

    # 旧队列在桌面设过“重启软件”：网页启动时拒绝，不建树也不登记运行
    monkeypatch.setattr(supervised, lambda: False)
    with remote_request(), pytest.raises(RuntimeError, match="完成后操作"):
        await manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(qid)}})
    assert manager.get_runtime_snapshot().tasks == []

    # 定时与桌面启动不经远程网页，不受影响；托管时网页启动也照常受理。
    # 受理后立即停止，不让测试真的走到电源操作。
    for remote, is_supervised in ((False, False), (True, True)):
        monkeypatch.setattr(supervised, lambda value=is_supervised: value)
        with remote_request() if remote else nullcontext():
            uid = await manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(qid)}})
        run = manager.task_handler[uid]
        await manager.stop_task(uid)
        await asyncio.wait_for(run.accomplish.wait(), 4)
        assert run.task_info.status == "cancelled"
