"""每日首次启动按队列的本地分界时间受理；不是禁跑时段。"""

from datetime import datetime
from unittest.mock import AsyncMock

import pytest

from app import core
from app.core import task_manager, timer
from app.models.task import TaskTriggerReason
from tests.support.queue import make_queue
from tests.support.scheduler import scheduler as scheduler


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("cutoff", "last", "now", "due"),
    [
        (None, "2026-12-18 23:59", "2026-12-19 00:00", True),
        ("04:00", "2026-12-18 12:00", "2026-12-19 03:59", False),
        ("04:00", "2026-12-18 12:00", "2026-12-19 04:00", True),
        ("04:00", "2026-12-19 04:00", "2026-12-19 04:01", False),
        ("04:00", "2026-12-17 12:00", "2026-12-19 03:59", True),
        ("18:45", "2026-12-31 18:45", "2027-01-01 18:44", False),
        ("18:45", "2026-12-31 18:45", "2027-01-01 18:45", True),
    ],
)
async def test_daily_first_uses_queue_local_boundary(
    scheduler, monkeypatch, cutoff, last, now, due
):
    _, _, queues, sid = scheduler
    now = datetime.fromisoformat(now).astimezone()
    qid, queue = await make_queue(
        queues, sid, now=now, startup="DailyFirst", cycle=False
    )
    queue.Data.LastStartupTime = datetime.fromisoformat(last).astimezone()
    await queue.commit()
    if cutoff is not None:
        await core.Config.update_queue(
            str(qid), {"Info": {"StartUpDayBoundary": cutoff}}
        )
    monkeypatch.setenv("AUTO_MAS_DEVELOPER_AUTOMATION", "1")
    monkeypatch.setattr(timer, "_local_now", lambda: now)
    start = AsyncMock()
    monkeypatch.setattr(core.TaskManager, "start", start)
    clock = timer._MainTimer()
    await clock.timed_start(startup=True)
    await clock.timed_start()
    assert [call.kwargs["trigger"] for call in start.await_args_list] == (
        [TaskTriggerReason.STARTUP] if due else []
    )


@pytest.mark.asyncio
async def test_changing_boundary_keeps_last_accepted_instant(scheduler, monkeypatch):
    _, _, queues, sid = scheduler
    now = datetime(2026, 12, 20, 7).astimezone()
    qid, queue = await make_queue(
        queues, sid, now=now, startup="DailyFirst", cycle=False
    )
    last = datetime(2026, 12, 20, 6).astimezone()
    queue.Data.LastStartupTime = last
    await queue.commit()
    await core.Config.update_queue(str(qid), {"Info": {"StartUpDayBoundary": "04:00"}})
    assert queue.Data.LastStartupTime == last
    monkeypatch.setenv("AUTO_MAS_DEVELOPER_AUTOMATION", "1")
    monkeypatch.setattr(timer, "_local_now", lambda: now)
    start = AsyncMock()
    monkeypatch.setattr(core.TaskManager, "start", start)
    await timer._MainTimer().timed_start(startup=True)
    start.assert_not_awaited()


@pytest.mark.parametrize("bad", ["24:00", "04:60", "4:00", "04:00Z", "04:00:00", 400])
def test_invalid_local_boundary_is_rejected_by_queue_api(bad):
    from pydantic import ValidationError

    from app.api.queue import QueueUpdateIn

    with pytest.raises(ValidationError):
        QueueUpdateIn.model_validate(
            {"queueId": "test", "data": {"Info": {"StartUpDayBoundary": bad}}}
        )


@pytest.mark.asyncio
async def test_fresh_startup_scan_uses_last_accepted_run(scheduler, monkeypatch):
    manager, _, queues, sid = scheduler
    now = datetime(2026, 12, 19, 5).astimezone()

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return now.replace(tzinfo=None)
            return now.astimezone(tz)

    monkeypatch.setattr(task_manager, "datetime", FrozenDateTime)
    monkeypatch.setattr(timer, "_local_now", lambda: now)
    qid, queue = await make_queue(
        queues, sid, now=now, startup="DailyFirst", cycle=False
    )
    await core.Config.update_queue(str(qid), {"Info": {"StartUpDayBoundary": "04:00"}})
    monkeypatch.setenv("AUTO_MAS_DEVELOPER_AUTOMATION", "1")
    monkeypatch.setattr(core, "TaskManager", manager)

    # 第一次走真正的 L1 受理事务；新计时器没有上一个进程的内存去重集。
    await timer._MainTimer().timed_start(startup=True)
    accepted = queue.Data.LastStartupTime
    assert accepted >= now
    assert [task.info.trigger for task in manager.task_info.values()] == [
        TaskTriggerReason.STARTUP
    ]
    await timer._MainTimer().timed_start(startup=True)
    assert len(manager.task_info) == 1
    assert queue.Data.LastStartupTime == accepted


@pytest.mark.asyncio
async def test_local_cutoff_across_clock_changes(scheduler, monkeypatch):
    import os
    import time as system_time

    if not hasattr(system_time, "tzset"):
        pytest.skip("changing the process timezone is not available on this platform")
    old_tz = os.environ.get("TZ")
    monkeypatch.setenv("TZ", "America/New_York")
    system_time.tzset()
    try:
        _, _, queues, sid = scheduler
        monkeypatch.setenv("AUTO_MAS_DEVELOPER_AUTOMATION", "1")
        start = AsyncMock()
        monkeypatch.setattr(core.TaskManager, "start", start)
        qid, queue = await make_queue(
            queues,
            sid,
            now=datetime.now().astimezone(),
            startup="DailyFirst",
            cycle=False,
        )
        for cutoff, last, now, due in (
            ("04:00", "2026-10-31T04:30-04:00", "2026-11-01T03:59-05:00", False),
            ("01:30", "2026-11-01T01:45-04:00", "2026-11-01T01:10-05:00", False),
            ("01:30", "2026-10-31T10:00-04:00", "2026-11-01T01:10-05:00", True),
            ("02:30", "2026-03-07T10:00-05:00", "2026-03-08T03:00-04:00", True),
        ):
            await core.Config.update_queue(
                str(qid), {"Info": {"StartUpDayBoundary": cutoff}}
            )
            queue.Data.LastStartupTime = datetime.fromisoformat(last)
            await queue.commit()
            when = datetime.fromisoformat(now)
            monkeypatch.setattr(timer, "_local_now", lambda: when)
            await timer._MainTimer().timed_start(startup=True)
            assert start.await_count == int(due)
            start.reset_mock()
    finally:
        if old_tz is None:
            monkeypatch.delenv("TZ", raising=False)
        else:
            monkeypatch.setenv("TZ", old_tz)
        system_time.tzset()
