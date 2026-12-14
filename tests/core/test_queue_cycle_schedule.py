"""队列循环触发的计时基准与手动指定下次运行时间。"""

from datetime import datetime, timedelta

import pytest

from app.models.config import QueueConfig, QueueItem
from app.models.task import TaskTriggerReason
from tests.support.scheduler import scheduler as scheduler

INTERVAL_MINUTES = 60


async def _add_queue(queues, sid, *, cycle: bool):
    qid = queues.add(
        QueueConfig, payload={"Info": {"CycleEnabled": cycle, "Name": "cycle"}}
    )
    await queues.commit()
    queues[qid].QueueItem.add(QueueItem, payload={"Info": {"ScriptId": str(sid)}})
    await queues[qid].QueueItem.commit()
    return qid


def _naive(value: datetime) -> datetime:
    return value.replace(tzinfo=None)


def _bind_manager(monkeypatch, manager) -> None:
    """定时器经 ``app.core.TaskManager`` 派发；让用例在整库顺序下也落到夹具实例。"""
    monkeypatch.setattr("app.core.TaskManager", manager)


@pytest.mark.asyncio
async def test_enabling_cycle_waits_one_interval_before_first_dispatch(
    scheduler, monkeypatch
):
    from app.core import Config, timer

    manager, _, queues, sid = scheduler
    monkeypatch.setenv("AUTO_MAS_DEVELOPER_AUTOMATION", "1")
    _bind_manager(monkeypatch, manager)
    qid = await _add_queue(queues, sid, cycle=False)
    clock = timer._MainTimer()

    # 与界面一致：先开启循环，再单独改间隔（循环组在开启前不可见）。
    await Config.update_queue(str(qid), {"Info": {"CycleEnabled": True}})
    await Config.update_queue(
        str(qid), {"Cycle": {"IntervalMinutes": INTERVAL_MINUTES}}
    )

    queue = queues[qid]
    assert queue.Cycle.LastRunAt is not None
    assert queue.Cycle.NextRunAtOverride is None
    started = _naive(queue.Cycle.LastRunAt).replace(second=0, microsecond=0)
    assert _naive(queue.Cycle.NextRunAt) == started + timedelta(
        minutes=INTERVAL_MINUTES
    )

    await clock.timed_start()
    assert not manager.task_info


@pytest.mark.asyncio
async def test_enabling_cycle_in_the_same_request_keeps_manual_next_run(scheduler):
    from app.core import Config

    _, _, queues, sid = scheduler
    qid = await _add_queue(queues, sid, cycle=False)
    manual = datetime.now().astimezone() + timedelta(minutes=90)

    await Config.update_queue(
        str(qid),
        {
            "Info": {"CycleEnabled": True},
            "Cycle": {"NextRunAtOverride": manual.isoformat()},
        },
    )

    assert queues[qid].Cycle.LastRunAt is not None
    assert queues[qid].Cycle.NextRunAt == manual


@pytest.mark.asyncio
async def test_enabling_cycle_discards_stale_manual_next_run(scheduler):
    from app.core import Config

    _, _, queues, sid = scheduler
    qid = await _add_queue(queues, sid, cycle=False)
    queues[qid].Cycle.NextRunAtOverride = datetime.now().astimezone() - timedelta(
        minutes=5
    )
    await queues[qid].commit()

    await Config.update_queue(str(qid), {"Info": {"CycleEnabled": True}})

    assert queues[qid].Cycle.NextRunAtOverride is None
    assert _naive(queues[qid].Cycle.NextRunAt) > _naive(datetime.now().astimezone())


@pytest.mark.asyncio
async def test_other_updates_keep_timer_and_reset_clears_manual_time(scheduler):
    from app.core import Config

    _, _, queues, sid = scheduler
    qid = await _add_queue(queues, sid, cycle=True)
    queues[qid].advance_cycle_timer(datetime.now().astimezone() - timedelta(hours=2))
    await queues[qid].commit()
    baseline = queues[qid].Cycle.LastRunAt

    await Config.update_queue(str(qid), {"Info": {"Name": "renamed"}})
    assert queues[qid].Cycle.LastRunAt == baseline

    manual = datetime.now().astimezone() + timedelta(minutes=30)
    await Config.update_queue(
        str(qid), {"Cycle": {"NextRunAtOverride": manual.isoformat()}}
    )
    assert queues[qid].Cycle.NextRunAt == manual

    await queues[qid].reset_cycle_timer()
    assert queues[qid].Cycle.NextRunAtOverride is None
    assert queues[qid].Cycle.NextRunAt != manual


@pytest.mark.asyncio
async def test_manual_next_run_is_consumed_and_cleared_after_admission(
    scheduler, monkeypatch
):
    from app.core import timer

    manager, _, queues, sid = scheduler
    monkeypatch.setenv("AUTO_MAS_DEVELOPER_AUTOMATION", "1")
    _bind_manager(monkeypatch, manager)
    qid = await _add_queue(queues, sid, cycle=True)
    queue = queues[qid]
    # 计时基准在未来，只有手动指定值能把本次排期拉到现在之前。
    queue.advance_cycle_timer(datetime.now().astimezone() + timedelta(days=1))
    await queue.commit()
    queue.Cycle.NextRunAtOverride = datetime.now().astimezone() - timedelta(minutes=1)
    await queue.commit()

    await timer._MainTimer().timed_start()

    tasks = list(manager.task_info.values())
    assert len(tasks) == 1
    assert tasks[0].info.trigger == TaskTriggerReason.CYCLE
    assert queues[qid].Cycle.NextRunAtOverride is None
    assert _naive(queues[qid].Cycle.NextRunAt) == (
        _naive(queues[qid].Cycle.LastRunAt).replace(second=0, microsecond=0)
        + timedelta(minutes=queues[qid].Cycle.IntervalMinutes)
    )


@pytest.mark.asyncio
async def test_schedule_moved_to_future_between_scan_and_admission_is_not_dispatched(
    scheduler, monkeypatch
):
    from app.core import timer

    manager, _, queues, sid = scheduler
    monkeypatch.setenv("AUTO_MAS_DEVELOPER_AUTOMATION", "1")
    _bind_manager(monkeypatch, manager)
    qid = await _add_queue(queues, sid, cycle=True)
    queue = queues[qid]
    # 默认间隔 480 分钟：基准再往前推，确保扫描判定到期。
    queue.advance_cycle_timer(datetime.now().astimezone() - timedelta(hours=9))
    await queue.commit()
    baseline = queue.Cycle.LastRunAt
    deferred = datetime.now().astimezone() + timedelta(hours=3)
    real = timer.DesktopSessionLifecycle
    dispatched: list[bool] = []

    class DeferDuringDispatch:
        async def start_configured_task(self, node, **kwargs):
            # 扫描已判到期；受理前用户把这次运行改到未来。
            dispatched.append(True)
            queue.Cycle.NextRunAtOverride = deferred
            await queue.commit()
            return await real.start_configured_task(node, **kwargs)

    monkeypatch.setattr(timer, "DesktopSessionLifecycle", DeferDuringDispatch())

    await timer._MainTimer().timed_start()

    assert dispatched
    assert not manager.task_info
    assert queues[qid].Cycle.NextRunAtOverride == deferred
    assert queues[qid].Cycle.NextRunAt == deferred
    assert queues[qid].Cycle.LastRunAt == baseline


@pytest.mark.asyncio
async def test_manual_next_run_in_the_future_does_not_dispatch(scheduler, monkeypatch):
    from app.core import timer

    manager, _, queues, sid = scheduler
    monkeypatch.setenv("AUTO_MAS_DEVELOPER_AUTOMATION", "1")
    _bind_manager(monkeypatch, manager)
    qid = await _add_queue(queues, sid, cycle=True)
    queue = queues[qid]
    queue.advance_cycle_timer(datetime.now().astimezone() - timedelta(hours=2))
    await queue.commit()
    # 计时基准已过期，手动值推迟到未来后不应再被判定到期。
    queue.Cycle.NextRunAtOverride = datetime.now().astimezone() + timedelta(minutes=30)
    await queue.commit()

    await timer._MainTimer().timed_start()

    assert not manager.task_info
    assert queues[qid].Cycle.NextRunAtOverride is not None
