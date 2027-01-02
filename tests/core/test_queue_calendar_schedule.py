"""日历定时保持固定日期锚点，并复用队列定时的补跑与去重规则。"""

from datetime import date, datetime, time, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.config import ConfigCollection, config_manager
from app.models.config import QueueConfig, QueueItem, TimeSet
from app.models.task import TaskTriggerReason
from tests.config_support import activate_config
from tests.support.scheduler import scheduler as scheduler


async def _calendar_queue(scheduler, *, start="2028-01-01", interval=2, clock="00:00"):
    _, _, queues, sid = scheduler
    qid = queues.add(QueueConfig, payload={"Info": {"TimeEnabled": True}})
    await queues.commit()
    queue = queues[qid]
    queue.QueueItem.add(QueueItem, payload={"Info": {"ScriptId": sid}})
    await queue.QueueItem.commit()
    slot_id = queue.TimeSet.add(
        TimeSet,
        payload={
            "Info": {
                "schedule_type": "calendar_interval",
                "start_date": start,
                "interval_days": interval,
                "local_time": clock,
                # 日历模式必须忽略星期筛选。
                "Days": [],
            }
        },
    )
    await queue.TimeSet.commit()
    return qid, queue, queue.TimeSet[slot_id]


@pytest.fixture
def local_datetime(request):
    local_zone = ZoneInfo("America/New_York")
    backward_gap_normalization = getattr(request, "param", False)

    class LocalDateTime(datetime):
        """隔离系统本地时区，同时覆盖平台对缺失钟点的两种归一方式。"""

        def astimezone(self, tz=None):
            if tz is not None:
                return super().astimezone(tz)
            if self.tzinfo is not None:
                return super().astimezone(local_zone)
            local = self.replace(tzinfo=local_zone)
            normalized = local.astimezone(timezone.utc).astimezone(local_zone)
            if backward_gap_normalization and normalized.replace(tzinfo=None) != self:
                return (
                    local.replace(fold=1)
                    .astimezone(timezone.utc)
                    .astimezone(local_zone)
                )
            return normalized

    return LocalDateTime


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("start", "interval", "day", "matches", "next_day"),
    [
        ("2028-01-01", 2, "2027-12-31", False, "2028-01-01"),
        ("2028-01-01", 2, "2028-01-01", True, "2028-01-03"),
        ("2028-01-01", 2, "2028-01-02", False, "2028-01-03"),
        ("2028-01-31", 2, "2028-02-02", True, "2028-02-04"),
        ("2028-02-27", 2, "2028-02-29", True, "2028-03-02"),
        ("2027-12-31", 2, "2028-01-02", True, "2028-01-04"),
    ],
)
async def test_calendar_anchor_and_next_complete_datetime(
    scheduler, start, interval, day, matches, next_day
):
    _, _, slot = await _calendar_queue(scheduler, start=start, interval=interval)
    assert slot.matches_date(date.fromisoformat(day)) is matches
    next_run = slot.next_run_after(datetime.fromisoformat(day + "T00:00:00"))
    assert next_run is not None
    assert next_run.replace(tzinfo=None) == datetime.fromisoformat(next_day)


@pytest.mark.asyncio
async def test_disabled_schedule_has_no_next_run(scheduler):
    _, queue, slot = await _calendar_queue(scheduler)
    slot.Info.Enabled = False
    await slot.commit()
    assert slot.Info.next_run_at is None
    slot.Info.Enabled = True
    await slot.commit()
    queue.Info.TimeEnabled = False
    await queue.commit()
    assert slot.Info.next_run_at is None


@pytest.mark.parametrize(
    ("now", "start", "clock", "expected"),
    [
        # UTC 已跨日，但本地当天的执行时间尚未到。
        (
            "2028-01-02T03:00:00+00:00",
            "2028-01-01",
            "23:00",
            "2028-01-01T23:00:00-05:00",
        ),
        # 春季不存在的 02:30 在跳表至 03:00 时补跑。
        (
            "2028-03-12T01:59:00-05:00",
            "2028-03-12",
            "02:30",
            "2028-03-12T03:00:00-04:00",
        ),
        # 跨夏令时边界仍保持目标日的墙钟和目标日偏移。
        (
            "2028-03-11T18:00:00+00:00",
            "2028-03-12",
            "08:00",
            "2028-03-12T08:00:00-04:00",
        ),
        # 秋季第二遍 01:15 时，第一遍 01:30 已过去，不能返回过去的排期。
        (
            "2028-11-05T01:15:00-05:00",
            "2028-11-05",
            "01:30",
            "2028-11-07T01:30:00-05:00",
        ),
    ],
)
@pytest.mark.parametrize("local_datetime", [False, True], indirect=True)
@pytest.mark.asyncio
async def test_next_run_uses_local_dst_rules(
    monkeypatch, now, start, clock, expected, local_datetime
):
    from app.models.config import queue as queue_model

    slot = TimeSet.build(
        payload={
            "Info": {
                "schedule_type": "calendar_interval",
                "start_date": start,
                "interval_days": 2,
                "local_time": clock,
            }
        }
    )
    await slot.activate()
    monkeypatch.setattr(queue_model, "datetime", local_datetime)
    next_run = slot.next_run_after(local_datetime.fromisoformat(now))
    assert next_run is not None
    assert next_run.isoformat() == expected


@pytest.mark.asyncio
async def test_calendar_restart_after_fall_back_keeps_first_fold_consumed(
    scheduler, monkeypatch, local_datetime
):
    from app.core import Config, timer

    qid, queue, _ = await _calendar_queue(scheduler, start="2028-11-05", clock="01:30")
    queue.Data.LastTimedStart = local_datetime.fromisoformat(
        "2028-11-05T01:30:00-04:00"
    )
    await queue.commit()
    # 模拟回拨后配置读取使用新的固定偏移，而持久化时间仍是第一次 01:30。
    monkeypatch.setattr(
        type(queue.Data),
        "_read_zone",
        lambda self, name: timezone(timedelta(hours=-5)),
    )
    monkeypatch.setattr(
        Config,
        "setting",
        SimpleNamespace(Start=SimpleNamespace(IfScheduledWakeUp=True)),
    )
    monkeypatch.setattr(timer, "startup", SimpleNamespace(supported=True))
    clock = timer._MainTimer()
    assert (
        clock._due_timed_slots(
            qid,
            queue,
            datetime(2028, 11, 5, 1, 29),
            datetime(2028, 11, 5, 1, 30),
            timedelta(minutes=1),
        )
        == []
    )
    pending = clock._pending_wakeup_slots(
        local_datetime.fromisoformat("2028-11-05T01:25:00-05:00")
    )
    assert all(planned.date() != date(2028, 11, 5) for planned in pending)


@pytest.mark.asyncio
async def test_calendar_dispatches_once_with_overlapping_weekly_slot(
    scheduler, monkeypatch
):
    from app.core import timer

    manager, _, _, _ = scheduler
    monkeypatch.setattr("app.core.TaskManager", manager)
    monkeypatch.setenv("AUTO_MAS_DEVELOPER_AUTOMATION", "1")
    _, queue, _ = await _calendar_queue(scheduler)
    queue.TimeSet.add(TimeSet)
    await queue.TimeSet.commit()
    now = datetime(2028, 1, 3, 0, 0, 2).astimezone()
    monkeypatch.setattr(timer, "_local_now", lambda: now)
    clock = timer._MainTimer()
    await clock.timed_start()
    await clock.timed_start()
    assert len(manager.task_info) == 1
    assert (
        next(iter(manager.task_info.values())).info.trigger == TaskTriggerReason.TIMED
    )


@pytest.mark.asyncio
async def test_calendar_uses_planned_date_for_midnight_grace_and_restart_dedup(
    scheduler,
):
    from app.core.timer import _MainTimer

    qid, queue, _ = await _calendar_queue(scheduler, clock="23:59")
    previous = datetime(2028, 1, 3, 23, 58)
    now = datetime(2028, 1, 4, 0, 2)
    assert (
        len(_MainTimer()._due_timed_slots(qid, queue, previous, now, now - previous))
        == 1
    )
    queue.Data.LastTimedStart = now.astimezone()
    await queue.commit()
    assert (
        _MainTimer()._due_timed_slots(qid, queue, previous, now, now - previous) == []
    )


@pytest.mark.asyncio
async def test_calendar_skips_long_miss_but_handles_spring_clock_jump(scheduler):
    from app.core.timer import _MainTimer

    qid, queue, _ = await _calendar_queue(scheduler, start="2028-03-12", clock="02:30")
    before = datetime(2028, 3, 12, 1, 59, 59, tzinfo=timezone(timedelta(hours=-5)))
    after = datetime(2028, 3, 12, 3, 0, 1, tzinfo=timezone(timedelta(hours=-4)))
    real_elapsed = after.astimezone(timezone.utc) - before.astimezone(timezone.utc)
    assert (
        len(
            _MainTimer()._due_timed_slots(
                qid,
                queue,
                before.replace(tzinfo=None),
                after.replace(tzinfo=None),
                real_elapsed,
            )
        )
        == 1
    )
    assert (
        _MainTimer()._due_timed_slots(
            qid,
            queue,
            datetime(2028, 3, 12, 2),
            datetime(2028, 3, 12, 3),
            timedelta(hours=1),
        )
        == []
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("update_restart", [False, True])
async def test_calendar_cold_start_and_update_resume_follow_existing_window(
    scheduler, monkeypatch, update_restart
):
    from app.core import timer
    from app.core.startup import StartupActivation

    manager, _, _, _ = scheduler
    monkeypatch.setattr("app.core.TaskManager", manager)
    monkeypatch.setenv("AUTO_MAS_DEVELOPER_AUTOMATION", "1")
    monkeypatch.delenv("AUTO_MAS_SCHEDULED_WAKEUP", raising=False)
    monkeypatch.delenv("AUTO_MAS_SYSTEM_RESUME", raising=False)
    await _calendar_queue(scheduler)
    now = datetime(2028, 1, 3, 0, 5).astimezone()
    activation = StartupActivation(deferred=False)
    if update_restart:
        activation.prepare(
            deferred=False,
            start_reason="update_restart",
            timed_resume_from=now - timedelta(minutes=6),
        )
    monkeypatch.setattr(timer, "Startup", activation)
    monkeypatch.setattr(timer, "_local_now", lambda: now)
    await timer._MainTimer().timed_start()
    assert len(manager.task_info) == int(update_restart)


@pytest.mark.asyncio
async def test_calendar_anchor_survives_persistence_without_storing_preview(tmp_path):
    path = tmp_path / "TimeSet.yaml"
    slot = TimeSet.build(
        payload={
            "Info": {
                "schedule_type": "calendar_interval",
                "start_date": "2028-01-31",
                "interval_days": 2,
            }
        }
    )
    await activate_config(slot, path)
    assert "next_run_at" not in path.read_text(encoding="utf-8")
    reloaded = TimeSet()
    await activate_config(reloaded, path)
    assert reloaded.Info.start_date == date(2028, 1, 31)
    assert reloaded.Info.interval_days == 2
    assert reloaded.matches_date(date(2028, 2, 2))


@pytest.mark.asyncio
async def test_calendar_wakeup_keeps_interval_and_previous_day_anchor(
    scheduler, monkeypatch, tmp_path
):
    from app.core import Config, timer

    _, _, slot = await _calendar_queue(scheduler)
    executable = tmp_path / "AUTO-MAS.exe"
    executable.touch()
    enabled = SimpleNamespace(IfScheduledWakeUp=True)
    monkeypatch.setattr(Config, "setting", SimpleNamespace(Start=enabled))
    monkeypatch.setattr(Config, "work_path", tmp_path)
    monkeypatch.setattr(Config, "flush", AsyncMock())
    sync = AsyncMock()
    monkeypatch.setattr(
        timer, "startup", SimpleNamespace(supported=True, sync_wakeup=sync)
    )
    monkeypatch.setattr(
        timer._utils_environment, "is_development_environment", lambda: False
    )
    clock = timer._MainTimer()
    await clock.sync_scheduled_wakeup()
    assert sync.await_args.kwargs["times"] == ()
    assert sync.await_args.kwargs["calendar_times"] == (
        (date(2027, 12, 31), 2, 23, 55),
    )
    await clock.sync_scheduled_wakeup()
    assert sync.await_count == 1
    # 改锚点必须重建系统任务；关闭后仍须调用清理。
    slot.Info.start_date = date(2028, 1, 2)
    await slot.commit()
    await clock.sync_scheduled_wakeup()
    assert sync.await_args.kwargs["calendar_times"] == ((date(2028, 1, 1), 2, 23, 55),)
    enabled.IfScheduledWakeUp = False
    await clock.sync_scheduled_wakeup()
    assert sync.await_args.kwargs["times"] == ()
    assert "calendar_times" not in sync.await_args.kwargs


@pytest.mark.asyncio
async def test_calendar_clock_survives_winter_save_and_summer_reload(
    scheduler, monkeypatch, tmp_path, local_datetime
):
    from app.api import queue_router
    from app.core import Config, timer
    from app.models.config import queue as queue_model

    manager, _, queues, _ = scheduler
    qid, queue, slot = await _calendar_queue(
        scheduler, start="2028-07-01", interval=2, clock="08:00"
    )
    path = tmp_path / "QueueConfig.yaml"
    await activate_config(queues, path)
    # 配置框架对 datetime 采用读取时的固定偏移，模拟冬季写入和夏季读取。
    offset = {"hours": -5}
    monkeypatch.setattr(
        TimeSet.InfoFields,
        "_read_zone",
        lambda self, name: timezone(timedelta(hours=offset["hours"])),
    )
    app = FastAPI()
    app.include_router(queue_router)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test/api/queue/time/"
    ) as client:
        response = await client.post(
            "update",
            json={
                "queueId": str(qid),
                "timeSetId": str(slot.uid),
                "data": {
                    "Info": {
                        "local_time": "08:00",
                        "Time": "2000-01-01T08:00:00-05:00",
                    }
                },
            },
        )
        assert response.status_code == 200 and response.json()["code"] == 200
        weekly_id = queue.TimeSet.add(
            TimeSet,
            payload={"Info": {"Time": "2000-01-01T08:00:00-05:00", "Days": ["Monday"]}},
        )
        await queue.TimeSet.commit()
        await config_manager.flush()
        assert "08:00:00" in path.read_text(encoding="utf-8")

        offset["hours"] = -4
        reloaded = ConfigCollection[QueueConfig].build([QueueConfig])
        await activate_config(reloaded, path)
        monkeypatch.setattr(Config, "QueueConfig", reloaded)
        queue = reloaded[qid]
        slot = queue.TimeSet[slot.uid]
        assert slot.Info.Time.hour == 9  # 对照原 datetime 的季节偏移。
        assert slot.scheduled_time() == time(8)
        assert queue.TimeSet[weekly_id].scheduled_time() == time(9)

        class SummerDateTime(local_datetime):
            @classmethod
            def now(cls, tz=None):
                return cls.fromisoformat("2028-07-01T07:55:00-04:00").astimezone(tz)

        monkeypatch.setattr(queue_model, "datetime", SummerDateTime)
        response = await client.post(
            "get", json={"queueId": str(qid), "timeSetId": str(slot.uid)}
        )
        assert response.status_code == 200 and response.json()["code"] == 200
        info = response.json()["data"][str(slot.uid)]["Info"]
        assert info["local_time"] == "08:00:00"
        assert info["next_run_at"] == "2028-07-01T08:00:00-04:00"

    sync = AsyncMock()
    monkeypatch.setattr(
        Config,
        "setting",
        SimpleNamespace(Start=SimpleNamespace(IfScheduledWakeUp=True)),
    )
    monkeypatch.setattr(
        timer, "startup", SimpleNamespace(supported=True, sync_wakeup=sync)
    )
    monkeypatch.setattr(
        timer._utils_environment, "is_development_environment", lambda: False
    )
    monkeypatch.setattr(Config, "work_path", tmp_path)
    (tmp_path / "AUTO-MAS.exe").touch()
    clock = timer._MainTimer()
    at = local_datetime.fromisoformat("2028-07-01T07:55:00-04:00")
    assert clock.has_pending_wakeup_schedule(at)
    assert datetime(2028, 7, 1, 8) in list(clock._pending_wakeup_slots(at))
    await clock.sync_scheduled_wakeup()
    assert sync.await_args.kwargs["calendar_times"] == ((date(2028, 7, 1), 2, 7, 55),)
    assert sync.await_args.kwargs["times"] == ((0, 8, 55),)

    monkeypatch.setattr("app.core.TaskManager", manager)
    monkeypatch.setenv("AUTO_MAS_DEVELOPER_AUTOMATION", "1")
    monkeypatch.setattr(
        timer,
        "_local_now",
        lambda: local_datetime.fromisoformat("2028-07-01T08:00:01-04:00"),
    )
    clock._timed_cursor = local_datetime.fromisoformat("2028-07-01T07:59:59-04:00")
    await clock.timed_start()
    assert len(manager.task_info) == 1
    assert (
        next(iter(manager.task_info.values())).info.trigger == TaskTriggerReason.TIMED
    )
