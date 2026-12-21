"""调度时间轴的计划展开与定时器到点判定共用同一口径。"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.models.config import QueueConfig, QueueItem, TimeSet
from tests.support.scheduler import scheduler as scheduler


def _local(*args: int) -> datetime:
    """本机墙钟时刻（带本地偏移）；用例日期避开夏令时切换。"""
    return datetime(*args).astimezone()


async def _timed_queue(queues, slots, *, script_id=None, item_days=None, info=None):
    qid = queues.add(
        QueueConfig, payload={"Info": {"TimeEnabled": True, **(info or {})}}
    )
    await queues.commit()
    queue = queues[qid]
    for hour, minute, days, enabled in slots:
        queue.TimeSet.add(
            TimeSet,
            payload={
                "Info": {
                    "Time": _local(2000, 1, 1, hour, minute),
                    "Days": days,
                    "Enabled": enabled,
                }
            },
        )
    await queue.TimeSet.commit()
    if script_id is not None:
        payload = {"Info": {"ScriptId": script_id}}
        if item_days is not None:
            payload["Schedule"] = {"Days": item_days}
        queue.QueueItem.add(QueueItem, payload=payload)
        await queue.QueueItem.commit()
    return qid, queue


@pytest.mark.asyncio
async def test_timed_slots_follow_weekdays_enabled_flags_and_closed_window(scheduler):
    from app.core.schedule_plan import plan_occurrences

    _, _, queues, sid = scheduler
    qid, queue = await _timed_queue(
        queues,
        [
            (8, 0, ["Monday", "Wednesday"], True),
            (20, 30, ["Monday", "Tuesday", "Wednesday"], True),
            (12, 0, ["Monday", "Tuesday", "Wednesday"], False),
        ],
        script_id=sid,
        item_days=["Monday"],
    )
    # 2026-12-07 是周一；起点 08:00 本身要包含在内。
    start = _local(2026, 12, 7, 8, 0)
    end = _local(2026, 12, 9, 8, 0)
    occurrences, truncated = plan_occurrences(
        {qid: queue}, start, end, now=_local(2026, 12, 7, 7, 0)
    )

    assert not truncated
    assert [(o.reason, o.planned_at) for o in occurrences] == [
        ("timed", _local(2026, 12, 7, 8, 0)),
        ("timed", _local(2026, 12, 7, 20, 30)),
        ("timed", _local(2026, 12, 8, 20, 30)),
        ("timed", _local(2026, 12, 9, 8, 0)),
    ]
    item_id = str(next(iter(queue.QueueItem.keys())))
    # 队列项只在周一执行，周二、周三的计划都会跳过它。
    assert [o.skipped_item_ids for o in occurrences] == [
        (),
        (),
        (item_id,),
        (item_id,),
    ]
    assert all(not o.estimated and o.time_set_id for o in occurrences)

    queue.Info.TimeEnabled = False
    await queue.commit()
    assert plan_occurrences({qid: queue}, start, end, now=start)[0] == []


@pytest.mark.asyncio
async def test_cycle_lists_last_run_then_next_due_and_marks_extrapolation(scheduler):
    from app.core.schedule_plan import CYCLE_OCCURRENCE_LIMIT, plan_occurrences

    _, _, queues, _ = scheduler
    qid = queues.add(
        QueueConfig,
        payload={"Info": {"CycleEnabled": True}, "Cycle": {"IntervalMinutes": 240}},
    )
    await queues.commit()
    queue = queues[qid]
    queue.Cycle.LastRunAt = _local(2026, 12, 7, 9, 15, 42)
    await queue.commit()
    start, now = _local(2026, 12, 7), _local(2026, 12, 7, 10)
    occurrences, _ = plan_occurrences(
        {qid: queue}, start, _local(2026, 12, 7, 23, 59), now
    )

    assert [(o.planned_at, o.estimated) for o in occurrences] == [
        (_local(2026, 12, 7, 9, 15, 42), False),
        (_local(2026, 12, 7, 13, 15), False),
        (_local(2026, 12, 7, 17, 15), True),
        (_local(2026, 12, 7, 21, 15), True),
    ]
    assert {o.reason for o in occurrences} == {"cycle"}

    # 已过期的下次时刻按现在到期，定时器下一次检查就会触发。
    queue.Cycle.LastRunAt = _local(2026, 12, 6, 1, 0)
    await queue.commit()
    occurrences, _ = plan_occurrences({qid: queue}, start, _local(2026, 12, 7, 12), now)
    assert [o.planned_at for o in occurrences] == [now]

    queue.Cycle.IntervalMinutes = 1
    await queue.commit()
    occurrences, truncated = plan_occurrences(
        {qid: queue}, start, start + timedelta(days=7), now
    )
    assert truncated and len(occurrences) == CYCLE_OCCURRENCE_LIMIT


@pytest.mark.asyncio
async def test_cycle_far_ahead_jumps_to_the_range_instead_of_stepping(scheduler):
    """区间远在下次到期之后：直接算出区间内的时刻，不逐次外推（否则会卡住后端）。"""
    from app.core.schedule_plan import plan_occurrences

    _, _, queues, _ = scheduler
    qid = queues.add(
        QueueConfig,
        payload={"Info": {"CycleEnabled": True}, "Cycle": {"IntervalMinutes": 240}},
    )
    await queues.commit()
    queue = queues[qid]
    queue.Cycle.LastRunAt = _local(2026, 12, 7, 9, 15)
    await queue.commit()
    day = _local(2030, 1, 1)
    occurrences, truncated = plan_occurrences(
        {qid: queue}, day, _local(2030, 1, 1, 23, 59), _local(2026, 12, 7, 10)
    )

    assert not truncated
    assert [(o.planned_at, o.estimated) for o in occurrences] == [
        (_local(2030, 1, 1, hour, 15), True) for hour in (1, 5, 9, 13, 17, 21)
    ]


@pytest.mark.asyncio
async def test_listed_timed_slot_is_the_one_the_timer_fires(scheduler, monkeypatch):
    from app.core import timer
    from app.core.schedule_plan import plan_occurrences

    manager, _, queues, sid = scheduler
    qid, queue = await _timed_queue(queues, [(8, 0, ["Monday"], True)], script_id=sid)
    planned = plan_occurrences(
        {qid: queue},
        _local(2026, 12, 7),
        _local(2026, 12, 7, 23, 59),
        now=_local(2026, 12, 7),
    )[0]
    assert [o.planned_at for o in planned] == [_local(2026, 12, 7, 8, 0)]

    monkeypatch.setattr("app.core.TaskManager", manager)
    monkeypatch.setenv("AUTO_MAS_DEVELOPER_AUTOMATION", "1")
    clock = timer._MainTimer()
    with patch.object(timer, "_local_now", return_value=_local(2026, 12, 7, 7, 59)):
        await clock.timed_start()
    assert not manager.task_info
    with patch.object(timer, "_local_now", return_value=_local(2026, 12, 7, 8, 0, 20)):
        await clock.timed_start()
    task = next(iter(manager.task_info.values()))
    assert task.info.trigger.value == "timed"


@pytest.mark.asyncio
async def test_timeline_route_reports_queues_items_and_host_offset(scheduler):
    from app.api.queue import QueueTimelineIn, get_timeline

    _, _, queues, sid = scheduler
    await _timed_queue(
        queues, [(8, 0, ["Monday"], True)], script_id=sid, item_days=["Monday"]
    )
    queues.add(QueueConfig, payload={"Info": {"Name": "启动", "StartUpMode": "Always"}})
    await queues.commit()

    out = await get_timeline(
        QueueTimelineIn(start=_local(2026, 12, 7), end=_local(2026, 12, 8))
    )

    assert out.code == 200
    offset = datetime.now().astimezone().utcoffset()
    assert offset is not None
    assert out.hostUtcOffsetMinutes == int(offset.total_seconds() // 60)
    timed = next(q for q in out.queues if q.timeEnabled)
    assert [(i.scriptId, i.name, i.days) for i in timed.items] == [
        (str(sid), "script", ["Monday"])
    ]
    startup = next(q for q in out.queues if q.name == "启动")
    assert startup.startupWillRun and not startup.timeEnabled
    assert [(o.queueId, o.plannedAt) for o in out.occurrences] == [
        (timed.queueId, _local(2026, 12, 7, 8, 0))
    ]


def test_timeline_rejects_reversed_or_overlong_ranges():
    from pydantic import ValidationError

    from app.api.queue import QueueTimelineIn

    with pytest.raises(ValidationError):
        QueueTimelineIn(start=_local(2026, 12, 8), end=_local(2026, 12, 7))
    with pytest.raises(ValidationError):
        QueueTimelineIn(start=_local(2026, 12, 1), end=_local(2027, 1, 2))
    # 离现在太远的区间直接拒绝：没有意义，前后放宽一天时还可能越界。
    far = datetime.now().astimezone() + timedelta(days=3700)
    with pytest.raises(ValidationError):
        QueueTimelineIn(start=far, end=far + timedelta(days=1))
    with pytest.raises(ValidationError):
        QueueTimelineIn(
            start=datetime(1, 1, 2, tzinfo=timezone.utc),
            end=datetime(1, 1, 3, tzinfo=timezone.utc),
        )


@pytest.mark.asyncio
async def test_timer_notes_slots_it_gives_up(scheduler, monkeypatch):
    from app.core import timer

    manager, _, queues, sid = scheduler
    qid, _ = await _timed_queue(queues, [(8, 0, ["Monday"], True)], script_id=sid)
    monkeypatch.setattr("app.core.TaskManager", manager)
    monkeypatch.setenv("AUTO_MAS_DEVELOPER_AUTOMATION", "1")
    clock = timer._MainTimer()

    # 07:59 检查后主机睡到 08:30：08:00 超出补跑窗口被放弃
    with patch.object(timer, "_local_now", return_value=_local(2026, 12, 7, 7, 59)):
        await clock.timed_start()
    with patch.object(timer, "_local_now", return_value=_local(2026, 12, 7, 8, 30)):
        await clock.timed_start()
    assert clock._missed == [(str(qid), "timed", datetime(2026, 12, 7, 8, 0), "late")]
    assert not manager.task_info


@pytest.mark.asyncio
async def test_timer_notes_slots_merged_into_a_later_dispatch_only(
    scheduler, monkeypatch
):
    from app.core import timer

    manager, _, queues, sid = scheduler
    woke, _ = await _timed_queue(
        queues,
        [(8, 0, ["Monday"], True), (8, 5, ["Monday"], True)],
        script_id=sid,
    )
    await _timed_queue(
        queues,
        [(10, 0, ["Monday"], True), (10, 5, ["Monday"], True)],
        script_id=sid,
    )
    monkeypatch.setattr("app.core.TaskManager", manager)
    monkeypatch.setenv("AUTO_MAS_DEVELOPER_AUTOMATION", "1")

    # 07:59 检查后睡到 08:06：两班都在补跑宽限内，一次派发收下，08:00 记为并入
    clock = timer._MainTimer()
    with patch.object(timer, "_local_now", return_value=_local(2026, 12, 7, 7, 59)):
        await clock.timed_start()
    with patch.object(timer, "_local_now", return_value=_local(2026, 12, 7, 8, 6)):
        await clock.timed_start()
    assert len(manager.task_info) == 1
    assert clock._missed == [
        (str(woke), "timed", datetime(2026, 12, 7, 8, 0), "merged")
    ]

    # 10:00 时没开，10:04 普通启动，10:05 只派发后一班：10:00 没有并入记录
    fresh = timer._MainTimer()
    for minute, second in ((4, 0), (5, 10)):
        with patch.object(
            timer, "_local_now", return_value=_local(2026, 12, 7, 10, minute, second)
        ):
            await fresh.timed_start()
    assert len(manager.task_info) == 2
    assert fresh._missed == []


@pytest.mark.asyncio
async def test_timer_hands_the_dispatched_slot_to_the_recorder(
    scheduler, monkeypatch, tmp_path
):
    from app.core import run_spans, timer

    manager, _, queues, sid = scheduler
    qid, queue = await _timed_queue(
        queues,
        [(8, 0, ["Monday"], True), (8, 1, ["Monday"], True)],
        script_id=sid,
    )
    recorder = run_spans.RunSpanRecorder(
        tmp_path / "run_spans.db",
        queues=lambda: {qid: queue},
        now=lambda: _local(2026, 12, 7, 8, 1, 0),
    )
    monkeypatch.setattr(run_spans, "_recorder", recorder)
    monkeypatch.setattr("app.core.TaskManager", manager)
    monkeypatch.setenv("AUTO_MAS_DEVELOPER_AUTOMATION", "1")
    clock = timer._MainTimer()

    # 08:00:59 受理 08:00，08:01:00 第一次采样：记成 08:00，不是紧接着的 08:01
    with patch.object(timer, "_local_now", return_value=_local(2026, 12, 7, 7, 59)):
        await clock.timed_start()
    with patch.object(timer, "_local_now", return_value=_local(2026, 12, 7, 8, 0, 59)):
        await clock.timed_start()
    [task_id] = manager.task_info
    assert recorder._planned == {
        str(task_id): (_local(2026, 12, 7, 8, 0), "2026-12-07T08:00:00")
    }

    # 用例里的任务很快就跑完了，这里用一份同 ID 的运行中定时任务来采样
    running = SimpleNamespace(
        task_info=SimpleNamespace(
            info=SimpleNamespace(
                status="running", trigger=SimpleNamespace(value="timed")
            ),
            scripts=None,
        ),
        target_id=str(qid),
        maintenance=False,
    )
    await recorder.sample({task_id: running})

    spans = await recorder.query(_local(2026, 12, 7, 7, 0), _local(2026, 12, 7, 9, 0))
    task = next(s for s in spans if s.level == "task")
    assert task.planned_at == _local(2026, 12, 7, 8, 0)


@pytest.mark.asyncio
async def test_timeline_route_reports_missed_slots_and_uptime(
    scheduler, monkeypatch, tmp_path
):
    from app.api.queue import QueueTimelineIn, get_timeline
    from app.core import run_spans

    recorder = run_spans.RunSpanRecorder(
        tmp_path / "run_spans.db", now=lambda: _local(2026, 12, 7, 9, 0)
    )
    monkeypatch.setattr(run_spans, "_recorder", recorder)
    _, _, queues, sid = scheduler
    qid, _ = await _timed_queue(queues, [(8, 0, ["Monday"], True)], script_id=sid)
    await recorder.sample({})
    await recorder.record_missed([(qid, "timed", datetime(2026, 12, 7, 8, 0), "late")])

    out = await get_timeline(
        QueueTimelineIn(start=_local(2026, 12, 7), end=_local(2026, 12, 8))
    )

    assert out.code == 200
    assert [(m.queueId, m.plannedAt, m.cause) for m in out.missed] == [
        (str(qid), _local(2026, 12, 7, 8, 0), "late")
    ]
    assert out.recordingSince == _local(2026, 12, 7, 9, 0)
    assert [(u.start, u.end) for u in out.uptime] == [
        (_local(2026, 12, 7, 9, 0), _local(2026, 12, 7, 9, 0))
    ]


@pytest.mark.asyncio
async def test_timeline_marks_past_slots_the_schedule_then_did_not_have(
    scheduler, monkeypatch, tmp_path
):
    from app.api.queue import QueueTimelineIn, get_timeline
    from app.core import run_spans

    clock = [_local(2026, 11, 29, 12, 0)]  # 周日
    _, _, queues, sid = scheduler
    qid, queue = await _timed_queue(queues, [(8, 0, ["Monday"], True)], script_id=sid)
    recorder = run_spans.RunSpanRecorder(
        tmp_path / "run_spans.db", queues=lambda: {qid: queue}, now=lambda: clock[0]
    )
    monkeypatch.setattr(run_spans, "_recorder", recorder)
    await recorder.sample({})

    # 周二才加上每周一 09:00：按现在的配置展开，上周一也会有这一班
    clock[0] = _local(2026, 12, 1, 12, 0)
    queue.TimeSet.add(
        TimeSet,
        payload={
            "Info": {"Time": _local(2000, 1, 1, 9, 0), "Days": ["Monday"]},
        },
    )
    await queue.TimeSet.commit()
    await recorder.sample({})

    out = await get_timeline(
        QueueTimelineIn(start=_local(2026, 11, 30), end=_local(2026, 12, 1))
    )
    assert {
        (o.plannedAt.hour, o.plannedAt.minute): o.scheduledThen
        for o in out.occurrences
        if o.queueId == str(qid)
    } == {(8, 0): True, (9, 0): False}


@pytest.mark.asyncio
async def test_timeline_keeps_recorded_misses_after_the_slot_is_moved(
    scheduler, monkeypatch, tmp_path
):
    from app.api.queue import QueueTimelineIn, get_timeline
    from app.core import run_spans

    clock = [_local(2026, 11, 29, 12, 0)]  # 周日
    _, _, queues, sid = scheduler
    qid, queue = await _timed_queue(
        queues, [(8, 0, ["Monday"], True)], script_id=sid, item_days=["Monday"]
    )
    recorder = run_spans.RunSpanRecorder(
        tmp_path / "run_spans.db", queues=lambda: {qid: queue}, now=lambda: clock[0]
    )
    monkeypatch.setattr(run_spans, "_recorder", recorder)
    await recorder.sample({})
    # 周一 08:00 主机睡过了补跑窗口，定时器记了放弃
    clock[0] = _local(2026, 11, 30, 8, 30)
    await recorder.record_missed([(qid, "timed", datetime(2026, 11, 30, 8, 0), "late")])

    # 周二把这一班从 08:00 改到 09:00，同时取消队列项的周一执行
    clock[0] = _local(2026, 12, 1, 12, 0)
    item_id = next(uid for uid, _ in queue.QueueItem.items())
    await queue.QueueItem[item_id].update(
        QueueItem.model_validate(
            {"Info": {"ScriptId": sid}, "Schedule": {"Days": ["Tuesday"]}}
        ),
        check_visibility=False,
    )
    slot_id = next(uid for uid, _ in queue.TimeSet.items())
    await queue.TimeSet[slot_id].update(
        TimeSet.model_validate(
            {
                "Info": {
                    "Time": _local(2000, 1, 1, 9, 0),
                    "Days": ["Monday"],
                    "Enabled": True,
                }
            }
        ),
        check_visibility=False,
    )
    await recorder.sample({})

    out = await get_timeline(
        QueueTimelineIn(start=_local(2026, 11, 30), end=_local(2026, 12, 1))
    )
    mine = [o for o in out.occurrences if o.queueId == str(qid)]
    # 旧的 08:00 按当时的配置补回、对得上那条放弃记录；新的 09:00 当时没排
    assert [(o.plannedAt.hour, o.plannedAt.minute, o.scheduledThen) for o in mine] == [
        (8, 0, True),
        (9, 0, False),
    ]
    # 补回的 08:00 不知道当时的星期设置，不拿现在的设置标跳过；09:00 按现在的设置算
    assert [o.skippedQueueItemIds for o in mine] == [[], [str(item_id)]]
    assert [(m.plannedAt, m.cause) for m in out.missed] == [
        (_local(2026, 11, 30, 8, 0), "late")
    ]


@pytest.mark.asyncio
async def test_past_evidence_restores_only_what_the_current_config_dropped(
    scheduler,
):
    from app.core.schedule_plan import past_evidence_occurrences, plan_occurrences

    _, _, queues, sid = scheduler
    # 队列项现在只在周二执行：补回的周一班次也不拿现在的设置标跳过
    qid, queue = await _timed_queue(
        queues, [(9, 0, ["Monday"], True)], script_id=sid, item_days=["Tuesday"]
    )
    start, end = _local(2026, 11, 30), _local(2026, 12, 1)
    now = _local(2026, 11, 30, 12, 0)
    known, _ = plan_occurrences({qid: queue}, start, end, now)
    q = str(qid)
    # 08:00 生效到周一 08:30，之后改成 09:00；边界上的时刻归下一份配置
    plans = [
        (_local(2026, 11, 29, 12, 0), {q: [["08:00:00", ["Monday"]]]}),
        (
            _local(2026, 11, 30, 8, 30),
            {q: [["08:30:00", ["Monday"]], ["09:00:00", ["Monday"]]]},
        ),
        (
            _local(2026, 11, 30, 11, 0),
            {q: [["11:00:00", ["Monday"]], ["13:00:00", ["Monday"]]]},
        ),
    ]
    evidence = [
        # 与快照补回的同一班：不重复
        (q, "timed", _local(2026, 11, 30, 8, 0), "2026-11-30T08:00:00"),
        # 快照之外的记录也补回；旧记录没有墙钟标识时按计划时刻的本地墙钟算
        (q, "timed", _local(2026, 11, 30, 7, 0), None),
        (q, "cycle", _local(2026, 11, 30, 10, 0), None),  # 循环只是推迟，不补
        # 已删除的队列不补
        ("deleted-queue", "timed", _local(2026, 11, 30, 6, 0), "2026-11-30T06:00:00"),
        # 还没到的不补
        (q, "timed", _local(2026, 11, 30, 18, 0), "2026-11-30T18:00:00"),
    ]

    restored = past_evidence_occurrences(
        {qid: queue},
        known,
        plans=plans,
        evidence=evidence,
        start=start,
        end=end,
        now=now,
    )

    assert [(o.reason, o.planned_at) for o in restored] == [
        ("timed", _local(2026, 11, 30, 7, 0)),
        ("timed", _local(2026, 11, 30, 8, 0)),
        ("timed", _local(2026, 11, 30, 8, 30)),
        ("timed", _local(2026, 11, 30, 11, 0)),
    ]
    # 09:00 现在的配置本来就展开了，13:00 还没到
    assert all(
        o.queue_id == q and o.time_set_id is None and o.skipped_item_ids == ()
        for o in restored
    )


def test_host_offsets_follow_a_daylight_saving_switch():
    from app.core.schedule_plan import host_offsets

    switch = datetime(2026, 11, 1, 6, 0, tzinfo=timezone.utc)

    def offset_of(moment: datetime) -> int:
        return -240 if moment < switch else -300

    start = datetime(2026, 10, 31, tzinfo=timezone.utc)
    assert host_offsets(start, start + timedelta(days=2), offset_of) == [
        (start, -240),
        (switch, -300),
    ]
    # 没有切换时只有一项
    assert host_offsets(start, start + timedelta(hours=5), offset_of) == [(start, -240)]
