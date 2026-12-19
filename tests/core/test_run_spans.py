"""调度时间轴二期：运行区间按运行树状态开合，并能按区间、按队列读出。"""

import sqlite3
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.core.run_spans import RunSpanRecorder


class _Clock:
    def __init__(self, start: datetime) -> None:
        self.value = start

    def __call__(self) -> datetime:
        return self.value

    def tick(self, minutes: float) -> None:
        self.value += timedelta(minutes=minutes)


def _node(**info):
    return SimpleNamespace(uid=uuid4(), info=SimpleNamespace(**info))


def _collection(*items):
    return SimpleNamespace(values=lambda: list(items))


def _run(queue_id: str, trigger: str = "timed"):
    users = [
        _node(user_id="u1", name="主号", status="等待"),
        _node(user_id="u2", name="副号", status="等待"),
    ]
    script = _node(script_id="s1", name="MAA", status="等待")
    script.users = _collection(*users)
    task = _node(status="running", trigger=SimpleNamespace(value=trigger))
    task.scripts = _collection(script)
    return (
        SimpleNamespace(task_info=task, target_id=queue_id, maintenance=False),
        script,
        users,
    )


def _timed_queue(hour: int, minute: int):
    slot = SimpleNamespace(
        Info=SimpleNamespace(
            Enabled=True,
            Time=datetime(2000, 1, 1, hour, minute).astimezone(),
            Days=["Monday"],
        )
    )
    return SimpleNamespace(
        Info=SimpleNamespace(TimeEnabled=True),
        TimeSet=SimpleNamespace(items=lambda: [("slot", slot)]),
    )


@pytest.mark.asyncio
async def test_spans_follow_script_and_user_status_until_task_ends(tmp_path):
    clock = _Clock(datetime(2026, 12, 7, 8, 0, 20).astimezone())  # 周一
    queue_id = str(uuid4())
    recorder = RunSpanRecorder(
        tmp_path / "run_spans.db",
        queues=lambda: {queue_id: _timed_queue(8, 0)},
        now=clock,
    )
    run, script, (first, second) = _run(queue_id)
    task_id = uuid4()
    recorder.note_planned(
        task_id, datetime(2026, 12, 7, 8, 0), datetime(2026, 12, 7, 8, 0).astimezone()
    )

    await recorder.sample({task_id: run})
    clock.tick(1)
    script.info.status = "运行"
    first.info.status = "运行"
    await recorder.sample({task_id: run})
    clock.tick(50)
    first.info.status = "完成"
    second.info.status = "运行"
    await recorder.sample({task_id: run})

    live = await recorder.query(clock() - timedelta(hours=2), clock())
    assert {(s.level, s.status) for s in live} == {
        ("task", "running"),
        ("script", "running"),
        ("user", "success"),
        ("user", "running"),
    }

    clock.tick(40)
    second.info.status = "异常"
    script.info.status = "完成"
    run.task_info.info.status = "error"
    await recorder.sample({})

    spans = await recorder.query(clock() - timedelta(hours=2), clock())
    task = next(s for s in spans if s.level == "task")
    assert task.queue_id == queue_id
    assert task.planned_at == datetime(2026, 12, 7, 8, 0).astimezone()
    assert (task.ended_at - task.started_at) == timedelta(minutes=91)
    assert task.status == "failed"
    users = sorted((s for s in spans if s.level == "user"), key=lambda s: s.started_at)
    assert [(u.user_name, u.status) for u in users] == [
        ("主号", "success"),
        ("副号", "failed"),
    ]
    assert users[0].ended_at - users[0].started_at == timedelta(minutes=50)
    script_span = next(s for s in spans if s.level == "script")
    assert script_span.status == "failed"

    assert await recorder.estimated_durations() == {queue_id: (91 * 60, 1)}
    # 区间外查不到；保留期外整轮删除。
    assert (
        await recorder.query(clock() + timedelta(hours=1), clock() + timedelta(hours=2))
        == []
    )
    assert await recorder.prune(today=date(2026, 12, 20), retention_days=7) == 4
    assert await recorder.query(clock() - timedelta(hours=2), clock()) == []


@pytest.mark.asyncio
async def test_planned_time_comes_from_the_dispatch_not_the_first_sample(tmp_path):
    # 08:00:59 受理 08:00，08:01:00 才第一次采样；同队列紧接着还有 08:01 的定时
    clock = _Clock(datetime(2026, 12, 7, 8, 1, 0).astimezone())
    queue_id = str(uuid4())
    recorder = RunSpanRecorder(
        tmp_path / "run_spans.db",
        queues=lambda: {queue_id: _timed_queue(8, 1)},
        now=clock,
    )
    run, _, _ = _run(queue_id)
    task_id = uuid4()
    eight = datetime(2026, 12, 7, 8, 0)
    recorder.note_planned(task_id, eight, eight.astimezone())
    # 派发后还没采样就结束的任务：计划时刻随下一轮采样丢掉，不留给别的任务
    recorder.note_planned(uuid4(), eight, eight.astimezone())

    await recorder.sample({task_id: run})

    spans = await recorder.query(clock() - timedelta(hours=1), clock())
    task = next(s for s in spans if s.level == "task")
    assert task.planned_at == datetime(2026, 12, 7, 8, 0).astimezone()
    assert list(recorder._planned) == []

    # 没有交来计划时刻的定时任务不再按开始时间倒推
    other, _, _ = _run(queue_id)
    other_id = uuid4()
    await recorder.sample({task_id: run, other_id: other})
    spans = await recorder.query(clock() - timedelta(hours=1), clock())
    assert next(s for s in spans if s.span_id == str(other_id)).planned_at is None


@pytest.mark.asyncio
async def test_catch_up_across_spring_forward_keeps_its_planned_time(tmp_path):
    # 01:59 那班在 02:00 跳到 03:00 之后补跑：墙钟差一个多小时，实际只过了一分半
    before = timezone(timedelta(hours=-5))
    after = timezone(timedelta(hours=-4))
    clock = _Clock(datetime(2027, 3, 14, 3, 0, 30, tzinfo=after))
    recorder = RunSpanRecorder(tmp_path / "run_spans.db", now=clock)
    run, _, _ = _run("q")
    task_id = uuid4()
    planned = datetime(2027, 3, 14, 1, 59, tzinfo=before)
    recorder.note_planned(task_id, datetime(2027, 3, 14, 1, 59), planned)

    await recorder.sample({task_id: run})

    spans = await recorder.query(planned - timedelta(hours=1), clock())
    task = next(s for s in spans if s.level == "task")
    assert task.planned_at == planned
    assert task.started_at - task.planned_at == timedelta(seconds=90)


@pytest.mark.asyncio
async def test_unfinished_spans_are_marked_interrupted_after_restart(tmp_path):
    clock = _Clock(datetime(2026, 12, 7, 9, 0).astimezone())
    database = tmp_path / "run_spans.db"
    recorder = RunSpanRecorder(database, now=clock)
    run, script, (first, _) = _run("q", trigger="manual")
    script.info.status = "运行"
    first.info.status = "运行"
    running = {uuid4(): run}
    await recorder.sample(running)
    clock.tick(3)
    await recorder.sample(running)  # 最后一次心跳 09:03，之后进程崩溃

    clock.tick(120)
    restarted = RunSpanRecorder(database, now=clock)
    await restarted.initialize()
    crashed_at = datetime(2026, 12, 7, 9, 3).astimezone()
    spans = await restarted.query(crashed_at - timedelta(hours=1), crashed_at)
    assert {s.status for s in spans} == {"interrupted"}
    # 结束时间补成最后一次心跳，之后的查询不再把它当成一直没结束的运行
    assert {s.ended_at for s in spans} == {crashed_at}
    assert await restarted.query(crashed_at + timedelta(minutes=5), clock()) == []
    assert all(s.queue_id is None and s.planned_at is None for s in spans)
    assert await restarted.estimated_durations() == {}


@pytest.mark.asyncio
async def test_queries_compare_real_instants_when_offsets_differ(tmp_path):
    # 夏令时结束前一刻（UTC-4）记下的运行，用切换后（UTC-5）的区间查询
    edt = timezone(timedelta(hours=-4))
    est = timezone(timedelta(hours=-5))
    clock = _Clock(datetime(2026, 11, 1, 0, 30, tzinfo=edt))
    recorder = RunSpanRecorder(tmp_path / "run_spans.db", now=clock)
    run, script, (first, second) = _run("q", trigger="manual")
    script.info.status = "运行"
    first.info.status = "运行"
    await recorder.sample({uuid4(): run})
    clock.tick(20)
    first.info.status = "完成"
    second.info.status = "完成"
    script.info.status = "完成"
    run.task_info.info.status = "finished"
    await recorder.sample({})

    # 04:00Z–04:59:59Z：字符串上 '2026-11-01T00:30' 晚于 '2026-10-31T23:59'，但真实时刻在区间内
    start = datetime(2026, 10, 31, 23, 0, tzinfo=est)
    end = datetime(2026, 10, 31, 23, 59, 59, tzinfo=est)
    spans = await recorder.query(start, end)
    assert [s.level for s in spans if s.level == "task"] == ["task"]


@pytest.mark.asyncio
async def test_maintenance_runs_are_not_recorded(tmp_path):
    recorder = RunSpanRecorder(tmp_path / "run_spans.db")
    run, _, _ = _run("q")
    run.maintenance = True
    await recorder.sample({uuid4(): run})
    await recorder.sample({})
    now = datetime.now().astimezone()
    assert (
        await recorder.query(now - timedelta(hours=1), now + timedelta(hours=1)) == []
    )


@pytest.mark.asyncio
async def test_missed_occurrences_keep_the_first_cause_and_follow_the_window(tmp_path):
    clock = _Clock(datetime(2026, 12, 7, 8, 30).astimezone())
    recorder = RunSpanRecorder(tmp_path / "run_spans.db", now=clock)
    planned = datetime(2026, 12, 7, 8, 0)  # 定时器给的是本地墙钟
    await recorder.record_missed([("q1", "timed", planned, "late")])
    # 同一次触发再记一次（如派发重试）只保留第一次的缘由
    await recorder.record_missed([("q1", "timed", planned, "error")])
    await recorder.record_missed(
        [("q2", "cycle", datetime(2026, 12, 6, 23, 0).astimezone(), "blocked")]
    )
    # 被挡住的定时之后并入后一班派发出去：改记为 merged，之后再记别的也不变
    blocked = datetime(2026, 12, 7, 9, 0)
    await recorder.record_missed([("q3", "timed", blocked, "blocked")])
    await recorder.record_missed([("q3", "timed", blocked, "merged")])
    await recorder.record_missed([("q3", "timed", blocked, "error")])

    day = datetime(2026, 12, 7).astimezone()
    missed = await recorder.missed(day, day + timedelta(days=1))
    assert [(m.queue_id, m.reason, m.cause) for m in missed] == [
        ("q1", "timed", "late"),
        ("q3", "timed", "merged"),
    ]
    assert missed[0].planned_at == planned.astimezone()

    assert await recorder.prune(today=date(2026, 12, 8), retention_days=1) == 0
    assert [
        m.queue_id for m in await recorder.missed(day, day + timedelta(days=1))
    ] == ["q1", "q3"]
    assert await recorder.missed(day - timedelta(days=1), day) == []


@pytest.mark.asyncio
async def test_uptime_marks_when_the_backend_was_online(tmp_path):
    clock = _Clock(datetime(2026, 12, 7, 8, 0).astimezone())
    database = tmp_path / "run_spans.db"
    first = RunSpanRecorder(database, now=clock)
    await first.sample({})
    clock.tick(0.5)
    await first.sample({})  # 不到一分钟不写库
    clock.tick(1)
    await first.sample({})

    # 重启：上一段停在最后一次心跳，新进程从现在开新的一段
    clock.tick(60)
    second = RunSpanRecorder(database, now=clock)
    await second.sample({})
    clock.tick(5)

    day = datetime(2026, 12, 7).astimezone()
    since, spans = await second.uptime(day, day + timedelta(days=1))
    assert since == datetime(2026, 12, 7, 8, 0).astimezone()
    assert spans == [
        (
            datetime(2026, 12, 7, 8, 0).astimezone(),
            datetime(2026, 12, 7, 8, 1, 30).astimezone(),
        ),
        (
            datetime(2026, 12, 7, 9, 1, 30).astimezone(),
            datetime(2026, 12, 7, 9, 6, 30).astimezone(),
        ),
    ]


@pytest.mark.asyncio
async def test_one_unreadable_task_does_not_stop_the_others_or_the_heartbeat(tmp_path):
    clock = _Clock(datetime(2026, 12, 7, 8, 0).astimezone())
    queue_id = str(uuid4())
    recorder = RunSpanRecorder(
        tmp_path / "run_spans.db",
        queues=lambda: {queue_id: _timed_queue(8, 0)},
        now=clock,
    )
    run, _, _ = _run(queue_id, trigger="manual")
    broken = SimpleNamespace(task_info=None, target_id=queue_id, maintenance=False)
    good_id, broken_id = uuid4(), uuid4()

    with pytest.raises(AttributeError):
        await recorder.sample({broken_id: broken, good_id: run})

    spans = await recorder.query(clock() - timedelta(hours=1), clock())
    assert [(s.task_id, s.level) for s in spans] == [(str(good_id), "task")]
    since, uptime = await recorder.uptime(clock() - timedelta(hours=1), clock())
    assert since == clock() and len(uptime) == 1


@pytest.mark.asyncio
async def test_a_failed_write_keeps_the_finished_spans_for_the_next_round(tmp_path):
    clock = _Clock(datetime(2026, 12, 7, 8, 0, 20).astimezone())
    database = tmp_path / "run_spans.db"
    queue_id = str(uuid4())
    recorder = RunSpanRecorder(
        database, queues=lambda: {queue_id: _timed_queue(8, 0)}, now=clock
    )
    run, script, (first, _) = _run(queue_id)
    task_id = uuid4()
    script.info.status = "运行"
    first.info.status = "运行"
    await recorder.sample({task_id: run})

    # 任务结束这一轮写库撞上锁：结束记录不能丢
    clock.tick(30)
    first.info.status = "完成"
    script.info.status = "完成"
    run.task_info.info.status = "success"
    write = recorder._write_sync
    attempts = []

    def locked_once(spans):
        attempts.append(len(spans))
        if len(attempts) == 1:
            raise sqlite3.OperationalError("database is locked")
        write(spans)

    recorder._write_sync = locked_once
    with pytest.raises(sqlite3.OperationalError):
        await recorder.sample({})

    window = (clock() - timedelta(hours=1), clock())
    finished = {(s.level, s.status) for s in await recorder.query(*window)}
    assert ("task", "success") in finished
    assert all(status != "running" for _, status in finished)

    # 下一轮锁已释放：上一轮没写进去的一并写入，库里读回真实终态
    clock.tick(1 / 60)
    await recorder.sample({})
    assert attempts[1] >= attempts[0]
    stored = await RunSpanRecorder(database, now=clock).query(*window)
    assert {(s.level, s.status) for s in stored} == finished
    assert all(s.ended_at is not None for s in stored)


@pytest.mark.asyncio
async def test_schedule_snapshots_follow_changes_to_the_timed_config(tmp_path):
    clock = _Clock(datetime(2026, 12, 7, 6, 59, 58).astimezone())
    current = {}
    recorder = RunSpanRecorder(
        tmp_path / "run_spans.db", queues=lambda: current, now=clock
    )
    # 启动时队列配置还没读完：不记空配置
    await recorder.sample({})
    clock.tick(2 / 60)
    current["q1"] = _timed_queue(8, 0)
    first = clock()
    await recorder.sample({})
    clock.tick(1)
    await recorder.sample({})  # 配置没变不再写
    clock.tick(60)
    current["q1"] = _timed_queue(9, 30)
    changed = clock()
    await recorder.sample({})

    plans = await recorder.plan_snapshots(first - timedelta(days=1), clock())
    assert [taken for taken, _ in plans] == [first, changed]
    assert plans[0][1] == {"q1": [["08:00:00", ["Monday"]]]}
    assert plans[1][1] == {"q1": [["09:30:00", ["Monday"]]]}
    # 区间开始时仍生效的那份也带上
    later = await recorder.plan_snapshots(
        clock() + timedelta(hours=1), clock() + timedelta(hours=2)
    )
    assert [taken for taken, _ in later] == [changed]

    # 保留期前的只留最后一份：它在保留期开头仍然生效
    await recorder.prune(today=date(2026, 12, 20), retention_days=7)
    kept = await recorder.plan_snapshots(clock(), clock() + timedelta(days=30))
    assert [taken for taken, _ in kept] == [changed]
