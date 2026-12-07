import asyncio
from datetime import datetime
from types import SimpleNamespace

import pytest

from app.core import Plugin, dispatch_guard
from app.core.dispatch_guard import GuardBlock, check_dispatch
from app.models.config import QueueConfig, TimeSet
from app.plugin.services import ServiceRegistry
from tests.support.scheduler import scheduler as scheduler

NOW = datetime(2026, 12, 7, 20, 0, 30).astimezone()
GUARD = "scheduler.dispatch_guard.planner"


class Guard:
    """记下每次询问，按 answer 回复；answer 可以是返回值、异常或协程函数。"""

    def __init__(self, answer):
        self.answer = answer
        self.calls: list[dict] = []

    async def __call__(self, **kwargs):
        self.calls.append(kwargs)
        if isinstance(self.answer, BaseException):
            raise self.answer
        if callable(self.answer):
            return await self.answer()
        return self.answer


def registry(**services) -> ServiceRegistry:
    services_ = ServiceRegistry()
    for name, service in services.items():
        services_.register(name, service, owner=name.rsplit(".", 1)[-1])
    return services_


async def ask(services):
    return await check_dispatch(services, queue_id="q", trigger="timed", planned=NOW)


@pytest.mark.asyncio
async def test_no_guard_allows_and_other_services_are_not_called():
    other = Guard({"allow": False})
    assert await ask(registry(**{"maafw.project.v1.get_icon": other})) is None
    assert other.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer",
    [True, {"allow": True}, SimpleNamespace(allow=True, reason="")],
)
async def test_guard_allows(answer):
    guard = Guard(answer)
    assert await ask(registry(**{GUARD: guard})) is None
    assert guard.calls == [{"queue_id": "q", "trigger": "timed", "planned": NOW}]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (False, ""),
        ({"allow": False, "reason": "忙碌时段 下班"}, "忙碌时段 下班"),
        (SimpleNamespace(allow=False, reason="放学"), "放学"),
        ({"allow": False, "reason": "长" * 500}, "长" * dispatch_guard.REASON_LIMIT),
    ],
)
async def test_guard_blocks_with_reason(answer, reason):
    block = await ask(registry(**{GUARD: Guard(answer)}))
    assert block == GuardBlock(service=GUARD, owner="planner", reason=reason)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer",
    [RuntimeError("坏了"), None, {"allow": "no"}, {"reason": "缺 allow"}],
)
async def test_broken_guard_allows(answer):
    assert await ask(registry(**{GUARD: Guard(answer)})) is None


@pytest.mark.asyncio
async def test_slow_guard_allows(monkeypatch):
    monkeypatch.setattr(dispatch_guard, "GUARD_TIMEOUT", 0.01)

    async def hang():
        await asyncio.sleep(10)

    assert await ask(registry(**{GUARD: Guard(hang)})) is None


@pytest.mark.asyncio
async def test_any_block_wins_and_picks_by_service_name():
    services = registry(
        **{
            "scheduler.dispatch_guard.b": Guard({"allow": False, "reason": "b"}),
            "scheduler.dispatch_guard.a": Guard({"allow": False, "reason": "a"}),
            "scheduler.dispatch_guard.c": Guard(True),
        }
    )
    block = await ask(services)
    assert block is not None and block.reason == "a"


@pytest.fixture
def clock(scheduler, monkeypatch):
    from app.core import timer
    from app.core.desktop_session.lifecycle import _DesktopSessionLifecycle

    manager, _, queues, _ = scheduler
    monkeypatch.setattr(timer, "DesktopSessionLifecycle", _DesktopSessionLifecycle())
    monkeypatch.setattr("app.core.TaskManager", manager)
    monkeypatch.setattr(timer, "_local_now", lambda: NOW)
    monkeypatch.setenv("AUTO_MAS_DEVELOPER_AUTOMATION", "1")
    return timer._MainTimer(), manager, queues


def use_guard(monkeypatch, guard):
    monkeypatch.setattr(Plugin, "services", registry(**{GUARD: guard}))


async def timed_queue(queues):
    qid = queues.add(QueueConfig, payload={"Info": {"TimeEnabled": True}})
    await queues.commit()
    queue = queues[qid]
    queue.TimeSet.add(
        TimeSet,
        payload={"Info": {"Time": NOW.replace(second=0), "Days": [f"{NOW:%A}"]}},
    )
    await queue.TimeSet.commit()
    return qid


@pytest.mark.asyncio
async def test_blocked_timed_slot_is_skipped_once(clock, monkeypatch):
    timer_, manager, queues = clock
    qid = await timed_queue(queues)
    guard = Guard({"allow": False, "reason": "忙碌时段"})
    use_guard(monkeypatch, guard)
    before = queues[qid].Data.LastTimedStart

    await timer_.timed_start()
    await timer_.timed_start()

    assert not manager.task_info
    assert queues[qid].Data.LastTimedStart == before
    assert len(guard.calls) == 1
    assert guard.calls[0]["trigger"] == "timed"
    assert guard.calls[0]["queue_id"] == str(qid)
    assert guard.calls[0]["planned"] == NOW.replace(second=0)


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [True, RuntimeError("插件坏了")])
async def test_allowed_or_broken_guard_still_starts_timed(clock, monkeypatch, answer):
    timer_, manager, queues = clock
    await timed_queue(queues)
    use_guard(monkeypatch, Guard(answer))

    await timer_.timed_start()

    assert len(manager.task_info) == 1


@pytest.mark.asyncio
async def test_blocked_cycle_waits_and_starts_once_allowed(clock, monkeypatch):
    from app.core import timer

    timer_, manager, queues = clock
    qid = queues.add(QueueConfig, payload={"Info": {"CycleEnabled": True}})
    await queues.commit()
    guard = Guard({"allow": False, "reason": "忙碌时段"})
    use_guard(monkeypatch, guard)
    moment = [1000.0]
    monkeypatch.setattr(timer.monotonic_time, "monotonic", lambda: moment[0])

    await timer_.timed_start()
    moment[0] += 30
    await timer_.timed_start()
    assert len(guard.calls) == 1
    assert queues[qid].Cycle.LastRunAt is None
    assert not manager.task_info

    moment[0] += timer.GUARD_RETRY.total_seconds()
    guard.answer = True
    await timer_.timed_start()

    assert len(guard.calls) == 2
    assert guard.calls[0]["trigger"] == "cycle"
    assert queues[qid].Cycle.LastRunAt is not None
    assert len(manager.task_info) == 1


@pytest.mark.asyncio
async def test_startup_run_is_not_checked(clock, monkeypatch):
    timer_, manager, queues = clock
    queues.add(QueueConfig, payload={"Info": {"StartUpMode": "Always"}})
    await queues.commit()
    guard = Guard({"allow": False})
    use_guard(monkeypatch, guard)

    await timer_.timed_start(startup=True)

    assert guard.calls == []
    assert len(manager.task_info) == 1
