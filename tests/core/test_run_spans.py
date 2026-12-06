"""调度时间轴二期：运行区间按运行树状态开合，并能按区间、按队列读出。"""

from datetime import date, datetime, timedelta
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
async def test_unfinished_spans_are_marked_interrupted_after_restart(tmp_path):
    clock = _Clock(datetime(2026, 12, 7, 9, 0).astimezone())
    database = tmp_path / "run_spans.db"
    recorder = RunSpanRecorder(database, now=clock)
    run, script, (first, _) = _run("q", trigger="manual")
    script.info.status = "运行"
    first.info.status = "运行"
    await recorder.sample({uuid4(): run})

    restarted = RunSpanRecorder(database, now=clock)
    await restarted.initialize()
    spans = await restarted.query(clock() - timedelta(hours=1), clock())
    assert {s.status for s in spans} == {"interrupted"}
    assert all(s.queue_id is None and s.planned_at is None for s in spans)
    assert await restarted.estimated_durations() == {}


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

    day = datetime(2026, 12, 7).astimezone()
    missed = await recorder.missed(day, day + timedelta(days=1))
    assert [(m.queue_id, m.reason, m.cause) for m in missed] == [
        ("q1", "timed", "late")
    ]
    assert missed[0].planned_at == planned.astimezone()

    assert await recorder.prune(today=date(2026, 12, 8), retention_days=1) == 0
    assert [
        m.queue_id for m in await recorder.missed(day, day + timedelta(days=1))
    ] == ["q1"]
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
