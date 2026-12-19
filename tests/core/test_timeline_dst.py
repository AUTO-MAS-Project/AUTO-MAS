"""调度时间轴在夏令时切换时：定时班次按墙钟标识对账，换算出的时刻只排位置。

纽约时区 2027-03-14 02:00 跳到 03:00（02:xx 不存在），2026-11-01 02:00 回拨到 01:00
（01:xx 出现两次）。能切换时区的平台切到纽约；不能切换时只在本机时区恰好也这样切换时跑。
"""

import sqlite3
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from app.models.config import QueueConfig, QueueItem, TimeSet
from tests.support.scheduler import scheduler as scheduler

UTC = timezone.utc


def _follows_new_york() -> bool:
    def offset(*args: int) -> timedelta | None:
        return datetime(*args, tzinfo=UTC).astimezone().utcoffset()

    return (
        offset(2027, 3, 14, 6, 59) == timedelta(hours=-5)
        and offset(2027, 3, 14, 7, 0) == timedelta(hours=-4)
        and offset(2026, 11, 1, 5, 59) == timedelta(hours=-4)
        and offset(2026, 11, 1, 6, 0) == timedelta(hours=-5)
    )


@pytest.fixture
def new_york(monkeypatch):
    if hasattr(time, "tzset"):
        monkeypatch.setenv("TZ", "America/New_York")
        time.tzset()
    if not _follows_new_york():
        pytest.skip("无法把本机时区切到纽约")
    yield
    if hasattr(time, "tzset"):
        monkeypatch.undo()
        time.tzset()


def _at(*args: int) -> datetime:
    """UTC 时刻换成本机时区（带偏移）。"""
    return datetime(*args, tzinfo=UTC).astimezone()


async def _queue(queues, slots, script_id):
    qid = queues.add(QueueConfig, payload={"Info": {"TimeEnabled": True}})
    await queues.commit()
    queue = queues[qid]
    for hour, minute, days in slots:
        queue.TimeSet.add(
            TimeSet,
            payload={
                "Info": {
                    "Time": datetime(2000, 1, 1, hour, minute).astimezone(),
                    "Days": days,
                }
            },
        )
    await queue.TimeSet.commit()
    queue.QueueItem.add(QueueItem, payload={"Info": {"ScriptId": script_id}})
    await queue.QueueItem.commit()
    return qid, queue


def test_wall_instant_places_skipped_and_repeated_walls(new_york):
    from app.core.schedule_plan import dispatched_instant, wall_instant, wall_key

    # 跳钟：不存在的 02:30 排在跳钟那一刻，不和真实的 03:30 重合
    assert wall_instant(datetime(2027, 3, 14, 2, 30)) == _at(2027, 3, 14, 7, 0)
    assert wall_instant(datetime(2027, 3, 14, 3, 30)) == _at(2027, 3, 14, 7, 30)
    assert wall_instant(datetime(2027, 3, 14, 1, 59)) == _at(2027, 3, 14, 6, 59)
    assert wall_key(datetime(2027, 3, 14, 2, 30)) != wall_key(
        datetime(2027, 3, 14, 3, 30)
    )

    # 回拨：重复的 01:30 排在第一次；定时器第二次才派发时对应第二次
    repeated = datetime(2026, 11, 1, 1, 30)
    assert wall_instant(repeated) == _at(2026, 11, 1, 5, 30)
    assert dispatched_instant(repeated, _at(2026, 11, 1, 5, 31)) == _at(
        2026, 11, 1, 5, 30
    )
    assert dispatched_instant(repeated, _at(2026, 11, 1, 6, 31)) == _at(
        2026, 11, 1, 6, 30
    )


@pytest.mark.asyncio
async def test_plans_in_and_after_the_gap_stay_two_slots(new_york, scheduler):
    from app.core.schedule_plan import plan_occurrences

    _, _, queues, sid = scheduler
    qid, queue = await _queue(queues, [(2, 30, ["Sunday"]), (3, 30, ["Sunday"])], sid)

    occurrences, _ = plan_occurrences(
        {qid: queue},
        _at(2027, 3, 14, 5, 0),
        _at(2027, 3, 14, 9, 0),
        _at(2027, 3, 14, 5, 0),
    )

    assert [(o.planned_wall, o.planned_at) for o in occurrences] == [
        ("2027-03-14T02:30:00", _at(2027, 3, 14, 7, 0)),
        ("2027-03-14T03:30:00", _at(2027, 3, 14, 7, 30)),
    ]


@pytest.mark.asyncio
async def test_catch_up_after_spring_forward_is_recorded_as_its_own_slot(
    new_york, scheduler, monkeypatch, tmp_path
):
    from app.core import run_spans, timer

    manager, _, queues, sid = scheduler
    qid, queue = await _queue(queues, [(2, 30, ["Sunday"]), (3, 30, ["Sunday"])], sid)
    recorder = run_spans.RunSpanRecorder(
        tmp_path / "run_spans.db", queues=lambda: {qid: queue}
    )
    monkeypatch.setattr(run_spans, "_recorder", recorder)
    monkeypatch.setattr("app.core.TaskManager", manager)
    monkeypatch.setenv("AUTO_MAS_DEVELOPER_AUTOMATION", "1")
    clock = timer._MainTimer()

    # 01:59 检查后墙钟跳到 03:00：实际只过了 90 秒，02:30 在补跑宽限内派发
    with patch.object(timer, "_local_now", return_value=_at(2027, 3, 14, 6, 59)):
        await clock.timed_start()
    with patch.object(timer, "_local_now", return_value=_at(2027, 3, 14, 7, 0, 30)):
        await clock.timed_start()

    [task_id] = manager.task_info
    assert recorder._planned == {
        str(task_id): (_at(2027, 3, 14, 7, 0), "2027-03-14T02:30:00")
    }
    assert clock._missed == []


@pytest.mark.asyncio
async def test_missed_slots_in_and_after_the_gap_do_not_collide(new_york, tmp_path):
    from app.core.run_spans import RunSpanRecorder

    recorder = RunSpanRecorder(tmp_path / "run_spans.db")
    await recorder.record_missed(
        [
            ("q", "timed", datetime(2027, 3, 14, 2, 30), "late"),
            ("q", "timed", datetime(2027, 3, 14, 3, 30), "late"),
            # 同一班再记一次：只留第一次
            ("q", "timed", datetime(2027, 3, 14, 2, 30), "error"),
        ]
    )

    missed = await recorder.missed(_at(2027, 3, 14, 5, 0), _at(2027, 3, 14, 9, 0))
    assert [(m.planned_wall, m.planned_at, m.cause) for m in missed] == [
        ("2027-03-14T02:30:00", _at(2027, 3, 14, 7, 0), "late"),
        ("2027-03-14T03:30:00", _at(2027, 3, 14, 7, 30), "late"),
    ]


@pytest.mark.asyncio
async def test_old_database_gains_wall_keys(tmp_path):
    from app.core.run_spans import RunSpanRecorder

    database = tmp_path / "run_spans.db"
    with sqlite3.connect(database) as connection:
        connection.executescript(
            """
            CREATE TABLE run_spans (
                span_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, level TEXT NOT NULL,
                parent_id TEXT, queue_id TEXT, trigger TEXT NOT NULL, planned_at TEXT,
                script_id TEXT, script_name TEXT, user_id TEXT, user_name TEXT,
                started_at TEXT NOT NULL, ended_at TEXT, status TEXT NOT NULL,
                raw_status TEXT
            );
            CREATE TABLE missed_occurrences (
                queue_id TEXT NOT NULL, reason TEXT NOT NULL, planned_at TEXT NOT NULL,
                cause TEXT NOT NULL, detail TEXT, logged_at TEXT NOT NULL,
                PRIMARY KEY (queue_id, reason, planned_at)
            );
            """
        )
        connection.execute(
            "INSERT INTO run_spans (span_id, task_id, level, queue_id, trigger,"
            " planned_at, started_at, ended_at, status)"
            " VALUES ('t', 't', 'task', 'q', 'timed', '2026-12-07T08:00:00-05:00',"
            " '2026-12-07T08:00:20-05:00', '2026-12-07T08:30:00-05:00', 'success')"
        )
        connection.executemany(
            "INSERT INTO missed_occurrences VALUES (?, ?, ?, 'late', NULL, ?)",
            [
                (
                    "q",
                    "timed",
                    "2026-12-07T09:00:00-05:00",
                    "2026-12-07T09:20:00-05:00",
                ),
                (
                    "q",
                    "cycle",
                    "2026-12-07T10:00:00-05:00",
                    "2026-12-07T10:20:00-05:00",
                ),
            ],
        )

    recorder = RunSpanRecorder(database, now=lambda: _at(2026, 12, 8))
    await recorder.initialize()

    start = datetime(2026, 12, 7, tzinfo=UTC)
    [span] = await recorder.query(start, start + timedelta(days=1))
    assert span.planned_wall == "2026-12-07T08:00:00"
    missed = await recorder.missed(start, start + timedelta(days=1))
    assert [(m.reason, m.planned_wall) for m in missed] == [
        ("timed", "2026-12-07T09:00:00"),
        ("cycle", None),
    ]
    # 迁移后照常按新主键去重
    await recorder.record_missed(
        [
            (
                "q",
                "timed",
                datetime(2026, 12, 7, 9, 0, tzinfo=timezone(timedelta(hours=-5))),
                "error",
            )
        ]
    )
    assert len(await recorder.missed(start, start + timedelta(days=1))) == 2


def test_snapshot_lookup_uses_the_wall_slot(new_york):
    from app.core.schedule_plan import timed_config_has

    # 只排了 02:30：跳钟那天它换算到 03:00，查当时的配置仍按 02:30 查
    config = {"q": [["02:30:00", ["Sunday"]]]}
    assert timed_config_has(config, "q", "2027-03-14T02:30:00")
    assert not timed_config_has(config, "q", "2027-03-14T03:30:00")
