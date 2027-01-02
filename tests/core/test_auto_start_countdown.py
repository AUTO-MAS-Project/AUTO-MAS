"""倒计时属于已受理的运行 UUID，不改变 L1 排期或重复创建任务。"""

import asyncio
from datetime import datetime
from uuid import uuid4

import pytest
import pytest_asyncio

from app.api import dispatch
from app.core import Config, Publisher
from app.core.ws import protocol
from app.models.config.setting import GlobalConfig
from app.models.task import TaskMode, TaskTriggerReason
from tests.support.queue import make_queue
from tests.support.scheduler import Builtin
from tests.support.scheduler import scheduler as scheduler


@pytest.fixture
def executions(scheduler, monkeypatch):
    manager, *_ = scheduler
    started = []

    class ObservedBuiltin(Builtin):
        async def main_task(self):
            started.append((self.task_info.uid, self.task_info.status))
            await super().main_task()

    monkeypatch.setattr(manager, "plugin_expander", ObservedBuiltin)
    return started


@pytest_asyncio.fixture
async def countdown(scheduler, monkeypatch):
    manager, _, queues, sid = scheduler
    setting = GlobalConfig.build(payload={"Function": {"AutoStartCountdown": 5}})
    await setting.activate()
    monkeypatch.setattr(Config, "setting", setting)
    monkeypatch.setattr(dispatch, "TaskManager", manager)
    qid, queue = await make_queue(
        queues, sid, now=datetime.now().astimezone(), timed=True
    )

    async def start(trigger):
        uid = await manager.start(
            TaskMode.AUTO_PROXY, {0: {"uid": str(qid)}}, trigger=trigger
        )
        return manager.task_handler[uid]

    return manager, queue, start


async def waiting(run):
    async with asyncio.timeout(3):
        while not run.task_info.current.countdown_deadline:
            await asyncio.sleep(0.01)
    assert run.task_info.status == "pending"


@pytest.mark.asyncio
async def test_finish_is_idempotent_and_keeps_accepted_run(countdown, executions):
    manager, queue, start = countdown
    run = await start(TaskTriggerReason.TIMED)
    await waiting(run)
    uid = run.task_info.uid
    assert not executions
    accepted = queue.Data.LastTimedStart
    (item,) = manager.get_runtime_snapshot().tasks
    assert item.taskId == str(uid)
    assert (
        item.task.current.countdown_deadline == run.task_info.current.countdown_deadline
    )
    assert any(
        call.kwargs.get("type") == protocol.TASK_INFO_UPDATED
        and call.kwargs["data"]["current"].get("countdown_deadline")
        for call in Publisher.send.await_args_list
    )
    queue.Info.TimeEnabled = False
    await queue.commit()
    missing = await dispatch.finish_countdown(
        dispatch.CountdownFinishIn(taskId=uuid4())
    )
    assert missing.code == 404
    body = dispatch.CountdownFinishIn(taskId=uid)
    assert (await dispatch.finish_countdown(body)).code == 200
    assert (await dispatch.finish_countdown(body)).code == 200
    await asyncio.wait_for(run.accomplish.wait(), 3)
    assert run.task_info.status == "success"
    assert executions == [(uid, "running")]
    assert run.task_info.current.countdown_deadline is None
    assert queue.Data.LastTimedStart == accepted
    assert (await dispatch.finish_countdown(body)).code == 404


@pytest.mark.asyncio
async def test_skip_and_stop_all_cancel_without_reopening_cycle(countdown, executions):
    manager, queue, start = countdown
    cycle = await start(TaskTriggerReason.CYCLE)
    await waiting(cycle)
    next_run = queue.Cycle.NextRunAt
    assert next_run > datetime.now().astimezone()
    startup = await start(TaskTriggerReason.STARTUP)
    await waiting(startup)
    result = await dispatch.stop_task(
        dispatch.DispatchIn(taskId=cycle.task_info.task_id)
    )
    assert result.code == 200
    assert cycle.task_info.status == "cancelled"
    assert cycle.task_info.current.countdown_deadline is None
    assert queue.Cycle.NextRunAt == next_run
    assert startup.task_info.current.countdown_deadline
    await manager.stop("ALL")
    assert startup.task_info.status == "cancelled"
    assert startup.task_info.current.countdown_deadline is None
    assert not manager.get_runtime_snapshot().tasks
    assert not executions


@pytest.mark.asyncio
@pytest.mark.parametrize("manual", [True, False])
async def test_manual_or_disabled_runs_without_waiting(countdown, manual):
    _, _, start = countdown
    if not manual:
        Config.setting.Function.AutoStartCountdown = 0
        await Config.setting.commit()
    run = await start(TaskTriggerReason.MANUAL if manual else TaskTriggerReason.TIMED)
    await asyncio.wait_for(run.accomplish.wait(), 3)
    assert run.task_info.status == "success"


@pytest.mark.asyncio
async def test_expiry_continues_the_same_task(countdown, executions):
    _, _, start = countdown
    run = await start(TaskTriggerReason.TIMED)
    await waiting(run)
    assert not executions
    await asyncio.wait_for(run.accomplish.wait(), 8)
    assert executions == [(run.task_info.uid, "running")]
    assert run.task_info.status == "success"
    assert run.task_info.current.countdown_deadline is None
