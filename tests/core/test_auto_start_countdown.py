"""经调度入口验证倒计时、重复操作和改期。"""

from datetime import datetime, timedelta

import pytest
import pytest_asyncio

from app.core import Config, auto_start_countdown, timer
from app.models.config import TimeSet
from app.models.config.setting import GlobalConfig
from app.models.task import TaskTriggerReason
from tests.support.queue import make_queue
from tests.support.scheduler import scheduler as scheduler


@pytest_asyncio.fixture
async def clock(scheduler, monkeypatch):
    manager, _, _, _ = scheduler
    monkeypatch.setenv("AUTO_MAS_DEVELOPER_AUTOMATION", "1")
    monkeypatch.setattr("app.core.TaskManager", manager)
    setting = GlobalConfig.build(payload={"Function": {"AutoStartCountdown": 5}})
    await setting.activate()
    assert setting.Function.AutoStartCountdown == 5
    monkeypatch.setattr(Config, "setting", setting)
    return timer._MainTimer()


@pytest.mark.asyncio
async def test_auto_start_decisions_are_independent_and_single_use(clock, scheduler):
    manager, _, queues, sid = scheduler
    now = datetime.now().astimezone()
    _, queue = await make_queue(queues, sid, now=now, startup="Always")
    await clock.timed_start(startup=True)
    await clock.timed_start()
    assert not manager.task_info
    pending = {x.trigger: x for x in clock.countdowns.snapshot().items}
    startup = pending[TaskTriggerReason.STARTUP]
    cycle = pending[TaskTriggerReason.CYCLE]
    assert clock.countdowns.decide(cycle.token, "skip")
    assert not clock.countdowns.decide(cycle.token, "run")
    assert clock.countdowns.decide(startup.token, "run")
    await clock.timed_start()
    await clock.timed_start()
    assert not clock.countdowns.snapshot().items
    assert queue.Cycle.NextRunAt > now
    assert [task.info.trigger for task in manager.task_info.values()] == [
        TaskTriggerReason.STARTUP
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("pause", ["stop_all", "change_gate"])
async def test_accepted_skip_survives_paused_scans_only_for_its_time_slot(
    clock, scheduler, monkeypatch, pause
):
    manager, _, queues, sid = scheduler
    now = datetime.now().astimezone().replace(second=0, microsecond=0)
    monkeypatch.setattr(timer, "_local_now", lambda: now)
    _, queue = await make_queue(queues, sid, now=now, timed=True, cycle=False)
    later = now + timedelta(minutes=1)
    queue.TimeSet.add(
        TimeSet, payload={"Info": {"Time": later, "Days": [later.strftime("%A")]}}
    )
    await queue.TimeSet.commit()
    await clock.timed_start()
    (first,) = clock.countdowns.snapshot().items
    assert clock.countdowns.decide(first.token, "skip")
    with monkeypatch.context() as paused:
        if pause == "stop_all":
            paused.setattr(manager, "_stopping_all", True)
        else:
            paused.setattr(
                type(timer.ChangeGate), "accepting", property(lambda _: False)
            )
        await clock.timed_start()
        await clock.timed_start()
        assert not clock.countdowns.snapshot().items
    await clock.timed_start()
    assert not clock.countdowns.snapshot().items
    assert not manager.task_info
    now = later
    await clock.timed_start()
    (second,) = clock.countdowns.snapshot().items
    assert clock.countdowns.decide(second.token, "run")
    await clock.timed_start()
    assert len(manager.task_info) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("next_minute", [11, 12])
async def test_skip_survives_partial_expiry_of_a_merged_timed_batch(
    clock, scheduler, monkeypatch, next_minute
):
    manager, _, queues, sid = scheduler
    first = datetime.now().astimezone().replace(second=0, microsecond=0)
    second = first + timedelta(minutes=5)
    later = first + timedelta(minutes=next_minute)
    uid, queue = await make_queue(queues, sid, now=first, timed=True, cycle=False)
    for slot in (second, later):
        queue.TimeSet.add(
            TimeSet, payload={"Info": {"Time": slot, "Days": [slot.strftime("%A")]}}
        )
    await queue.TimeSet.commit()
    clock.ensure_timed_cursor(first)
    now = first + timedelta(minutes=9)
    monkeypatch.setattr(timer, "_local_now", lambda: now)
    monkeypatch.setattr(auto_start_countdown, "monotonic", lambda: now.timestamp())
    await clock.timed_start()
    (merged,) = clock.countdowns.snapshot().items
    assert clock.countdowns.decide(merged.token, "skip")
    with monkeypatch.context() as paused:
        paused.setattr(manager, "_stopping_all", True)
        now = first + timedelta(minutes=11)
        await clock.timed_start()
    await clock.timed_start()
    assert not manager.task_info
    assert {slot for owner, _, slot in clock._timed_fired if owner == str(uid)} == {
        first.replace(tzinfo=None),
        second.replace(tzinfo=None),
    }
    if now < later:
        assert not clock.countdowns.snapshot().items
        now = later
        await clock.timed_start()
    (independent,) = clock.countdowns.snapshot().items
    assert clock.countdowns.decide(independent.token, "run")
    await clock.timed_start()
    assert len(manager.task_info) == 1
    assert not clock.countdowns.snapshot().items


@pytest.mark.asyncio
@pytest.mark.parametrize("moved", [None, "first", "second"])
async def test_merged_countdown_keeps_deadline_for_unchanged_slots(
    clock, scheduler, monkeypatch, moved
):
    manager, _, queues, sid = scheduler
    first = datetime.now().astimezone().replace(second=0, microsecond=0)
    second = first + timedelta(minutes=1)
    later = first + timedelta(minutes=13)
    Config.setting.Function.AutoStartCountdown = 60
    await Config.setting.commit()
    _, queue = await make_queue(queues, sid, now=first, timed=True, cycle=False)
    first_slot = next(iter(queue.TimeSet.values()))
    second_id = queue.TimeSet.add(
        TimeSet, payload={"Info": {"Time": second, "Days": [second.strftime("%A")]}}
    )
    await queue.TimeSet.commit()
    clock.ensure_timed_cursor(first)
    now = first + timer.TIMED_START_GRACE
    monkeypatch.setattr(timer, "_local_now", lambda: now)
    monkeypatch.setattr(auto_start_countdown, "monotonic", lambda: now.timestamp())
    await clock.timed_start()
    (merged,) = clock.countdowns.snapshot().items
    if moved:
        original = first_slot if moved == "first" else queue.TimeSet[second_id]
        original.Info.Time = later
        original.Info.Days = [later.strftime("%A")]
        await original.commit()
        now += timedelta(seconds=30)
        await clock.timed_start()
        (changed,) = clock.countdowns.snapshot().items
        assert changed.token != merged.token
        assert not clock.countdowns.decide(merged.token, "skip")
        assert changed.remaining == 30
        now += timedelta(seconds=30)
        await clock.timed_start()
        assert not clock.countdowns.snapshot().items
        assert len(manager.task_info) == 1
        now = later
        await clock.timed_start()
        (independent,) = clock.countdowns.snapshot().items
        assert independent.token not in {merged.token, changed.token}
        assert independent.remaining == 60
        assert clock.countdowns.decide(independent.token, "run")
        await clock.timed_start()
        assert len(manager.task_info) == 2
    else:
        # 扫描比倒计时结束晚一秒，首个时段已超限，第二个时段仍可派发。
        now += timedelta(seconds=61)
        await clock.timed_start()
        assert not clock.countdowns.snapshot().items
        assert len(manager.task_info) == 1
        await clock.timed_start()
        assert len(manager.task_info) == 1


@pytest.mark.asyncio
async def test_pause_keeps_startup_skip_but_not_a_rescheduled_cycle(
    clock, scheduler, monkeypatch
):
    manager, _, queues, sid = scheduler
    now = datetime.now().astimezone()
    monkeypatch.setattr(timer, "_local_now", lambda: now)
    _, queue = await make_queue(queues, sid, now=now, startup="Always")
    await clock.timed_start(startup=True)
    pending = clock.countdowns.snapshot().items
    assert len(pending) == 2
    for item in pending:
        assert clock.countdowns.decide(item.token, "skip")
    with monkeypatch.context() as paused:
        paused.setattr(manager, "_stopping_all", True)
        await clock.timed_start()
    queue.Cycle.NextRunAtOverride = now + timedelta(minutes=1)
    await queue.commit()
    now += timedelta(minutes=1)
    await clock.timed_start()
    (cycle,) = clock.countdowns.snapshot().items
    assert cycle.trigger == TaskTriggerReason.CYCLE
    assert cycle.token not in {item.token for item in pending}
    assert not manager.task_info


@pytest.mark.asyncio
@pytest.mark.parametrize("already_scanned", [False, True])
async def test_timed_countdown_crosses_minute_and_expires_once(
    clock, scheduler, monkeypatch, already_scanned
):
    manager, _, queues, sid = scheduler
    now = datetime.now().astimezone().replace(second=58)
    monkeypatch.setattr(timer, "_local_now", lambda: now)
    monkeypatch.setattr(auto_start_countdown, "monotonic", lambda: now.timestamp())
    if already_scanned:
        # 本分钟扫描过后才新增同一分钟的定时，不能因下一分钟切换而丢掉本轮。
        await clock.timed_start()
    await make_queue(queues, sid, now=now, timed=True, cycle=False)
    await clock.timed_start()
    (item,) = clock.countdowns.snapshot().items
    assert item.remaining == 5
    now += timedelta(seconds=4)
    await clock.timed_start()
    assert not manager.task_info
    assert clock.countdowns.snapshot().items[0].remaining == 1
    now += timedelta(seconds=1)
    assert not clock.countdowns.decide(item.token, "skip")
    await clock.timed_start()
    await clock.timed_start()
    assert len(manager.task_info) == 1
    assert not clock.countdowns.snapshot().items


@pytest.mark.asyncio
@pytest.mark.parametrize("pause", ["stop_all", "change_gate"])
async def test_paused_timed_countdown_keeps_original_deadline_across_minute(
    clock, scheduler, monkeypatch, pause
):
    manager, _, queues, sid = scheduler
    now = datetime.now().astimezone().replace(second=58, microsecond=0)
    monkeypatch.setattr(timer, "_local_now", lambda: now)
    monkeypatch.setattr(auto_start_countdown, "monotonic", lambda: now.timestamp())
    await make_queue(queues, sid, now=now, timed=True, cycle=False)
    await clock.timed_start()
    (original,) = clock.countdowns.snapshot().items
    now += timedelta(seconds=2)
    with monkeypatch.context() as paused:
        if pause == "stop_all":
            paused.setattr(manager, "_stopping_all", True)
        else:
            paused.setattr(
                type(timer.ChangeGate), "accepting", property(lambda _: False)
            )
        await clock.timed_start()
        assert not clock.countdowns.snapshot().items
        assert not clock.countdowns.decide(original.token, "skip")
        now += timedelta(seconds=1)
        await clock.timed_start()

    now += timedelta(seconds=1)
    await clock.timed_start()
    (resumed,) = clock.countdowns.snapshot().items
    assert resumed.remaining == 1 and resumed.token != original.token
    assert not clock.countdowns.decide(original.token, "run")
    assert not manager.task_info
    now += timedelta(seconds=1)
    await clock.timed_start()
    await clock.timed_start()
    assert len(manager.task_info) == 1
    assert not clock.countdowns.snapshot().items


@pytest.mark.asyncio
async def test_pending_countdown_does_not_replay_another_queues_past_minute(
    clock, scheduler, monkeypatch
):
    manager, _, queues, sid = scheduler
    now = datetime.now().astimezone().replace(second=35, microsecond=0)
    monkeypatch.setattr(timer, "_local_now", lambda: now)
    monkeypatch.setattr(auto_start_countdown, "monotonic", lambda: now.timestamp())
    Config.setting.Function.AutoStartCountdown = 60
    await Config.setting.commit()
    _, first = await make_queue(queues, sid, now=now, timed=True, cycle=False)
    _, second = await make_queue(queues, sid, now=now, timed=True, cycle=False)
    second.Info.TimeEnabled = False
    await second.commit()
    before = second.Data.LastTimedStart
    await clock.timed_start()
    (original,) = clock.countdowns.snapshot().items

    now += timedelta(seconds=25)
    await clock.timed_start()
    second.Info.TimeEnabled = True
    await second.commit()
    await clock.timed_start()
    (pending,) = clock.countdowns.snapshot().items
    assert pending.token == original.token and pending.remaining == 35
    now += timedelta(seconds=35)
    await clock.timed_start()
    assert not clock.countdowns.snapshot().items
    assert len(manager.task_info) == 1
    assert first.Data.LastTimedStart > before
    assert second.Data.LastTimedStart == before


@pytest.mark.asyncio
async def test_cycle_retries_without_another_countdown(clock, scheduler, monkeypatch):
    from app.core import Power

    manager, _, queues, sid = scheduler
    now = datetime.now().astimezone()
    monkeypatch.setattr(timer, "_local_now", lambda: now)
    await make_queue(queues, sid, now=now)
    await clock.timed_start()
    (item,) = clock.countdowns.snapshot().items
    assert clock.countdowns.decide(item.token, "run")
    with monkeypatch.context() as blocked:
        blocked.setattr(Power, "power_task", object())
        await clock.timed_start()
        await clock.timed_start()
        assert not manager.task_info
        assert not clock.countdowns.snapshot().items
    await clock.timed_start()
    assert len(manager.task_info) == 1
    assert not clock.countdowns.snapshot().items


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "grace_offset,elapsed,expected",
    [(-2, 5, 1), (1, 5, 0), (-2, 3600, 0)],
)
async def test_only_pending_countdown_time_is_excluded_from_timed_lateness(
    clock, scheduler, monkeypatch, grace_offset, elapsed, expected
):
    manager, _, queues, sid = scheduler
    planned = datetime.now().astimezone().replace(second=0, microsecond=0)
    await make_queue(queues, sid, now=planned, timed=True, cycle=False)
    clock.ensure_timed_cursor(planned)
    now = planned + timer.TIMED_START_GRACE + timedelta(seconds=grace_offset)
    monkeypatch.setattr(timer, "_local_now", lambda: now)
    monkeypatch.setattr(auto_start_countdown, "monotonic", lambda: now.timestamp())
    await clock.timed_start()
    assert bool(clock.countdowns.snapshot().items) == (grace_offset <= 0)
    now += timedelta(seconds=elapsed)
    await clock.timed_start()
    await clock.timed_start()
    assert not clock.countdowns.snapshot().items
    assert len(manager.task_info) == expected


@pytest.mark.asyncio
async def test_moving_cycle_and_skipping_timed_does_not_create_task(clock, scheduler):
    manager, _, queues, sid = scheduler
    now = datetime.now().astimezone()
    _, queue = await make_queue(queues, sid, now=now, timed=True)
    await clock.timed_start()
    pending = {x.trigger: x for x in clock.countdowns.snapshot().items}
    assert clock.countdowns.decide(pending[TaskTriggerReason.TIMED].token, "skip")
    later = now + timedelta(hours=2)
    queue.Cycle.NextRunAtOverride = later
    await queue.commit()
    await clock.timed_start()
    await clock.timed_start()
    assert not clock.countdowns.snapshot().items
    assert not clock.countdowns.decide(pending[TaskTriggerReason.CYCLE].token, "run")
    assert not manager.task_info
    assert queue.Cycle.NextRunAt == later


@pytest.mark.asyncio
async def test_consecutive_minutes_do_not_reset_countdown(
    clock, scheduler, monkeypatch
):
    manager, _, queues, sid = scheduler
    now = datetime.now().astimezone().replace(second=0, microsecond=0)
    monkeypatch.setattr(timer, "_local_now", lambda: now)
    monkeypatch.setattr(auto_start_countdown, "monotonic", lambda: now.timestamp())
    Config.setting.Function.AutoStartCountdown = 60
    await Config.setting.commit()
    _, queue = await make_queue(queues, sid, now=now, timed=True, cycle=False)
    later = now + timedelta(minutes=1)
    queue.TimeSet.add(
        TimeSet, payload={"Info": {"Time": later, "Days": [later.strftime("%A")]}}
    )
    await queue.TimeSet.commit()
    await clock.timed_start()
    now = later
    await clock.timed_start()
    assert len(manager.task_info) == 1
    (second,) = clock.countdowns.snapshot().items
    assert second.remaining == 60
    assert clock.countdowns.decide(second.token, "skip")
    await clock.timed_start()
    assert not clock.countdowns.snapshot().items
    assert len(manager.task_info) == 1
