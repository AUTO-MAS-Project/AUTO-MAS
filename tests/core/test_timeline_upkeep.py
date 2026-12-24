"""时间轴在旁边做的事：跑完隔几分钟再跑、只跑一次。到点受理的都是原来的定时器。"""

import asyncio
import time
from datetime import datetime, timedelta
from unittest.mock import Mock
from uuid import UUID

import pytest
import pytest_asyncio

import app.core as core
import app.core.timeline.run_follow as run_follow
import app.core.timeline.run_wait as run_wait
import app.core.timeline.run_watch as run_watch
from app.config import config_manager
from app.core import Config, timer
from app.core.timeline.once_slots import settle_once_days, tidy_once_slots
from app.core.timeline.queue_writes import apply_queue_writes, create_queue
from app.core.timeline.run_follow import _RunFollow
from app.core.timeline.run_wait import _RunWait
from app.models.config import GeneralConfig, GeneralUserConfig
from app.models.schema import TaskSelectionNode
from app.models.task import TaskItem, TaskMode, TaskTriggerReason
from app.task.script_expander import ScriptExpander
from app.utils.contracts.power import PowerSignal
from tests.support.scheduler import scheduler as scheduler

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _within_one_minute():
    """好些用例要整条都在同一分钟里跑完，快到下一分钟的先等过去。"""
    if (left := 60 - datetime.now().second) <= 3:
        time.sleep(left)


class Board:
    def __init__(self, manager, script):
        self.manager = manager
        self.item = {"Info": {"ScriptId": str(script)}}
        self.release = asyncio.Event()
        self.clock = timer._MainTimer()

    async def queue(self, **fields):
        return await create_queue({"QueueItem": [self.item], **fields})

    async def run(self, uid, *, stop=False):
        task = await self.manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(uid)}})
        await self.end(self.manager.task_handler[task], stop=stop)

    async def end(self, run, *, stop=False):
        if stop:
            await self.manager.stop(run.task_info.uid)
        self.release.set()
        await asyncio.wait_for(run.accomplish.wait(), 5)
        self.release.clear()

    async def until(self, ready):
        async with asyncio.timeout(5):
            while not ready():
                await asyncio.sleep(0.01)


@pytest_asyncio.fixture
async def board(scheduler, isolated_app_paths, monkeypatch):
    manager, scripts, queues, sid = scheduler
    monkeypatch.setenv("AUTO_MAS_DEVELOPER_AUTOMATION", "1")
    monkeypatch.setattr("app.core.TaskManager", manager)
    monkeypatch.setattr(isolated_app_paths, "ScriptConfig", scripts)
    monkeypatch.setattr(isolated_app_paths, "QueueConfig", queues)
    follow = _RunFollow()
    monkeypatch.setattr(run_watch, "RunFollow", follow)
    monkeypatch.setattr(run_follow, "RunFollow", follow)
    monkeypatch.setattr(run_follow, "_GLANCE", 0.01, raising=False)
    host = Board(manager, sid)
    monkeypatch.setattr("app.core.MainTimer", host.clock)

    async def run_script(self, script):
        await script.set_state(status="运行")
        await host.release.wait()
        await script.set_state(status="完成")

    monkeypatch.setattr(ScriptExpander, "_run_script", run_script)
    return host


def _near(moment, minutes):
    planned = datetime.now().astimezone() + timedelta(minutes=minutes)
    return moment is not None and abs(moment - planned) < timedelta(seconds=30)


async def test_follower_runs_some_minutes_after_the_other_one_ends(board):
    first, _ = await board.queue()
    second, follower = await board.queue(
        Info={"FollowQueueId": str(first), "FollowMinutes": 15}
    )
    assert not follower.Info.CycleEnabled

    # 手动停掉的不算跑完
    await board.run(first, stop=True)
    await asyncio.sleep(0.05)
    assert not follower.Info.CycleEnabled

    await board.run(first)
    await board.until(lambda: follower.Info.CycleEnabled)
    assert _near(follower.Cycle.NextRunAt, 15)

    # 到点由原来的定时器受理；一开跑就关上，不会自己一圈圈转
    follower.Cycle.NextRunAtOverride = datetime.now().astimezone()
    await follower.commit()
    await board.clock.timed_start()
    (run,) = board.manager.task_handler.values()
    assert run.target_id == str(second)
    assert run.task_info.info.trigger == TaskTriggerReason.CYCLE
    await board.until(lambda: not follower.Info.CycleEnabled)
    await board.end(run)
    await asyncio.sleep(0.05)
    assert not follower.Info.CycleEnabled


async def test_interval_counted_from_the_end_never_piles_up(board):
    uid, queue = await board.queue(
        Info={"CycleEnabled": True},
        Cycle={"IntervalMinutes": 3, "IntervalAnchor": "finish"},
    )
    queue.Cycle.NextRunAtOverride = datetime.now().astimezone()
    await queue.commit()
    await board.clock.timed_start()
    (run,) = board.manager.task_handler.values()
    # 跑着的时候下次一直在后面，定时器不会再受理一轮
    await board.until(lambda: _near(queue.Cycle.NextRunAt, 10))
    await board.clock.timed_start()
    assert len(board.manager.task_handler) == 1

    await board.end(run)
    await board.until(lambda: _near(queue.Cycle.NextRunAt, 3))

    # 跑的时候用户自己挪过下次，跑完不盖掉
    planned = datetime.now().astimezone() + timedelta(hours=5)
    task = await board.manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(uid)}})
    await board.until(lambda: _near(queue.Cycle.NextRunAt, 10))
    queue.Cycle.NextRunAtOverride = planned
    await queue.commit()
    await board.end(board.manager.task_handler[task])
    await asyncio.sleep(0.05)
    assert queue.Cycle.NextRunAt == planned


async def test_plain_cycle_is_left_alone(board):
    uid, queue = await board.queue(
        Info={"CycleEnabled": True}, Cycle={"IntervalMinutes": 3}
    )
    before = queue.Cycle.NextRunAt
    await board.run(uid)
    await asyncio.sleep(0.05)
    assert queue.Cycle.NextRunAt == before


async def test_once_slots_go_away_after_they_ran_or_were_missed(board):
    now = datetime.now().replace(second=0, microsecond=0)

    def slot(moment, once=True):
        info = {
            "Time": moment.astimezone().isoformat(),
            "Days": [moment.strftime("%A")],
        }
        return {
            "Info": info | ({"OnceDate": moment.date().isoformat()} if once else {})
        }

    async def timed(*slots):
        return await board.queue(Info={"TimeEnabled": True}, TimeSet=list(slots))

    missed, later = now - timedelta(minutes=30), now + timedelta(minutes=30)
    ran, ran_queue = await timed(slot(now - timedelta(minutes=2)))
    ran_queue.Data.LastTimedStart = datetime.now().astimezone()
    await ran_queue.commit()
    gone, _ = await timed(slot(missed))
    mixed, mixed_queue = await timed(slot(missed), slot(missed, once=False))
    waiting, _ = await timed(slot(later))

    # 还在跑的先留着
    task = await board.manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(ran)}})
    await tidy_once_slots()
    assert set(Config.QueueConfig.keys()) == {ran, mixed, waiting}
    assert [s.Info.OnceDate for s in mixed_queue.TimeSet.values()] == [None]

    await board.end(board.manager.task_handler[task])
    await tidy_once_slots()
    assert set(Config.QueueConfig.keys()) == {mixed, waiting}
    assert gone not in Config.QueueConfig

    # 后面还接着别的：等它们也跑完，只去掉时间，配好的一串留成手动的
    head, head_queue = await timed(slot(now - timedelta(minutes=2)))
    head_queue.Data.LastTimedStart = datetime.now().astimezone()
    await head_queue.commit()
    _, middle = await board.queue(
        Info={"FollowQueueId": str(head), "CycleEnabled": True}
    )
    await board.queue(Info={"FollowQueueId": str(middle.uid)})
    await tidy_once_slots()
    assert len(head_queue.TimeSet) == 1
    middle.Info.CycleEnabled = False
    await middle.commit()
    await tidy_once_slots()
    assert len(Config.QueueConfig) == 5 and head in Config.QueueConfig
    assert not head_queue.TimeSet and not head_queue.Info.TimeEnabled


@pytest_asyncio.fixture
async def desktop(board, isolated_app_paths, monkeypatch):
    """两个都在 Windows 前台跑的托管，各自一条队列。"""
    scripts = Config.ScriptConfig
    board.started = []
    for name in ("原神", "绝区零"):
        sid = scripts.add(
            GeneralConfig,
            payload={
                "Info": {"Name": name},
                "Game": {"Enabled": True, "Type": "Client"},
            },
        )
        await scripts.commit()
        scripts[sid].UserData.add(GeneralUserConfig)
        await scripts[sid].UserData.commit()
        setattr(board, "first" if name == "原神" else "second", str(sid))

    async def run_script(self, script):
        board.started.append(script.info.name)
        await script.set_state(status="运行")
        await board.release.wait()
        await script.set_state(status="完成")

    monkeypatch.setattr(ScriptExpander, "_run_script", run_script)
    monkeypatch.setattr(isolated_app_paths.setting.Timeline, "Enabled", True)
    board.wait = _RunWait()
    for module in (run_wait, run_watch, run_follow):
        monkeypatch.setattr(module, "RunWait", board.wait)
    return board


async def _on(board, script, planned=None, **fields):
    if planned is not None:
        slot = {"Time": planned.isoformat(), "Days": [planned.strftime("%A")]}
        fields["Info"] = {"TimeEnabled": True, **fields.get("Info", {})}
        fields["TimeSet"] = [{"Info": slot}]
    return await create_queue({"QueueItem": [{"Info": {"ScriptId": script}}], **fields})


async def _tick(board):
    """和真的一样：旁边先看一眼，定时器再查。"""
    await board.wait.check()
    await board.clock.timed_start()
    await asyncio.sleep(0.02)


def _this_minute():
    return datetime.now().astimezone().replace(second=0, microsecond=0)


@pytest.fixture
def on_the_minute(monkeypatch):
    """到点只看这一分钟开头几秒；用例什么时候跑都当它刚到点。"""
    monkeypatch.setattr("app.core.timeline.run_wait._LEAD", timedelta(seconds=0))

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(_this_minute().timestamp(), tz)

    monkeypatch.setattr("app.core.timeline.run_wait.datetime", Clock)


async def test_due_queue_waits_for_the_one_on_the_same_desktop(
    desktop, on_the_minute, monkeypatch
):
    board, power = desktop, core.Power
    monkeypatch.setattr(power, "set_power", lambda *_: asyncio.sleep(0))
    first, _ = await _on(board, board.first, Info={"AfterAccomplish": "Shutdown"})
    second, queue = await _on(board, board.second, _this_minute())
    running = await board.manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(first)}})
    await board.until(lambda: board.started == ["原神"])

    # 到点了前一个还在跑：排着，定时器也不会自己去开
    await _tick(board)
    await _tick(board)
    assert board.started == ["原神"]
    assert list(board.wait.waiting) == [str(second)]
    (due,) = (one.planned for one in board.wait.waiting.values())

    # 跑完马上开；前一个的跑完关机，挪到这个后面
    await board.end(board.manager.task_handler[running])
    await board.until(lambda: power.power_task is not None)
    await _tick(board)
    await board.until(lambda: board.started == ["原神", "绝区零"])
    (run,) = board.manager.task_handler.values()
    assert run.target_id == str(second)
    assert run.task_info.info.trigger == TaskTriggerReason.TIMED
    assert not board.wait.waiting
    # 受理晚了也记得原定几点；没排过队的不记
    watched = run_watch.RunWatch.tasks[run.task_info.uid]
    assert watched.planned_at == due <= watched.accepted_at
    assert power.power_task is None and power.signal == PowerSignal.SHUTDOWN
    await _tick(board)
    assert len(board.manager.task_handler) == 1
    await board.end(run)
    await board.until(lambda: power.power_task is not None)


async def test_same_minute_runs_one_by_one(desktop, on_the_minute):
    board = desktop
    await _on(board, board.first, _this_minute())
    await _on(board, board.second, _this_minute())
    await _tick(board)
    await board.until(lambda: len(board.started) == 1)
    (run,) = board.manager.task_handler.values()
    await _tick(board)
    assert len(board.started) == 1
    await board.end(run)
    await _tick(board)
    await board.until(lambda: sorted(board.started) == ["原神", "绝区零"])
    await board.end(*board.manager.task_handler.values())


async def test_waiting_one_is_let_go_when_the_user_moves_it(desktop, on_the_minute):
    board = desktop
    first, _ = await _on(board, board.first)
    _, timed = await _on(board, board.second, _this_minute())
    _, cycle = await _on(
        board, board.second, Info={"CycleEnabled": True}, Cycle={"IntervalMinutes": 9}
    )
    cycle.Cycle.NextRunAtOverride = _this_minute()
    await cycle.commit()
    running = await board.manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(first)}})
    await board.until(lambda: board.started == ["原神"])
    await _tick(board)
    assert len(board.wait.waiting) == 2

    (slot,) = timed.TimeSet.values()
    slot.Info.Time = _this_minute() + timedelta(hours=1)
    await slot.commit()
    later = _this_minute() + timedelta(hours=2)
    cycle.Cycle.NextRunAtOverride = later
    await cycle.commit()
    await board.end(board.manager.task_handler[running])
    await _tick(board)
    assert not board.wait.waiting and board.started == ["原神"]
    assert cycle.Cycle.NextRunAt == later


async def test_nothing_waits_without_the_timeline(desktop, on_the_minute, monkeypatch):
    board = desktop
    monkeypatch.setattr(Config.setting.Timeline, "Enabled", False)
    first, _ = await _on(board, board.first)
    await _on(board, board.second, _this_minute())
    await board.manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(first)}})
    await board.until(lambda: board.started == ["原神"])
    await _tick(board)
    await board.until(lambda: board.started == ["原神", "绝区零"])
    board.release.set()
    await board.until(lambda: not board.manager.task_handler)


async def test_glued_queues_run_as_one_string(desktop, on_the_minute):
    """原神、后台的 script、绝区零粘成一串；中途到点的插不进中间，要等整串跑完。"""
    board = desktop
    head, _ = await _on(board, board.first)
    middle, _ = await board.queue(Info={"FollowQueueId": str(head), "FollowMinutes": 0})
    await _on(
        board, board.second, Info={"FollowQueueId": str(middle), "FollowMinutes": 0}
    )
    other = await _on(board, board.first, _this_minute())
    running = await board.manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(head)}})
    await board.until(lambda: board.started == ["原神"])
    await board.wait.check()
    assert board.wait.claimed(str(other[0]))

    await board.end(board.manager.task_handler[running])
    for name in ("script", "绝区零", "原神"):
        await board.wait.check()
        await board.until(lambda: board.started[-1] == name)
        (run,) = board.manager.task_handler.values()
        await board.end(run)
    assert board.started == ["原神", "script", "绝区零", "原神"]


async def test_stopping_the_head_leaves_the_rest_of_the_string(desktop):
    board = desktop
    head, _ = await _on(board, board.first)
    await _on(
        board, board.second, Info={"FollowQueueId": str(head), "FollowMinutes": 0}
    )
    await board.run(head, stop=True)
    await board.wait.check()
    assert not board.manager.task_handler and not board.wait.waiting


def _pick(script):
    return {0: TaskSelectionNode(uid="-", children={0: TaskSelectionNode(uid=script)})}


async def test_manual_start_waits_for_a_busy_desktop(desktop):
    board = desktop
    first = await board.wait.request(_pick(board.first))
    await board.until(lambda: board.started == ["原神"])
    assert await board.wait.request(_pick(board.second)) is None
    assert await board.wait.request(_pick(board.first)) is None
    first_waiting, second_waiting = board.wait.waiting
    # 后台的不占桌面，照样马上开
    assert await board.wait.request(_pick(board.item["Info"]["ScriptId"]))

    assert await board.wait.cancel(second_waiting)
    assert not await board.wait.cancel(second_waiting)
    board.release.set()
    await asyncio.wait_for(board.manager.task_handler[first].accomplish.wait(), 5)
    await board.until(lambda: not board.manager.task_handler)
    await board.wait.check()
    await board.until(lambda: board.started[-1] == "绝区零")
    assert first_waiting not in board.wait.waiting
    await board.until(lambda: not board.manager.task_handler)
    assert board.started.count("原神") == 1


async def test_waiting_survives_a_restart(desktop, on_the_minute, monkeypatch):
    board = desktop
    first, _ = await _on(board, board.first)
    second, queue = await _on(board, board.second, _this_minute())
    running = await board.manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(first)}})
    await board.until(lambda: board.started == ["原神"])
    await _tick(board)
    assert queue.Data.WaitingSeenAt is not None

    # 软件没了再开：内存里的都没了，靠存下的接着等，定时器自己不会补
    await board.end(board.manager.task_handler[running])
    board.wait = _RunWait()
    await board.clock.timed_start()
    assert not board.manager.task_handler
    await board.wait._resume()
    await board.wait.check()
    await board.until(lambda: board.started == ["原神", "绝区零"])
    assert queue.Data.WaitingSeenAt is None
    await board.end(*board.manager.task_handler.values())

    # 隔得太久的算错过
    queue.Data.WaitingSeenAt = datetime.now().astimezone() - timedelta(hours=1)
    await queue.commit()
    await board.wait._resume()
    assert not board.wait.claimed(str(second)) and queue.Data.WaitingSeenAt is None


async def test_restart_finds_the_slot_of_that_day(desktop, on_the_minute):
    """同一钟点排了两天：重开后认的是今天那个，不会认成别的星期、把这一次丢掉。"""
    board, today = desktop, _this_minute()
    first, _ = await _on(board, board.first)
    days = [today + timedelta(days=1), today]
    second, _ = await _on(
        board,
        board.second,
        Info={"TimeEnabled": True},
        TimeSet=[
            {"Info": {"Time": today.isoformat(), "Days": [day.strftime("%A")]}}
            for day in days
        ],
    )
    running = await board.manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(first)}})
    await board.until(lambda: board.started == ["原神"])
    await _tick(board)
    assert list(board.wait.waiting) == [str(second)]

    again = _RunWait()
    await again._resume()
    await again.check()
    assert list(again.waiting) == [str(second)]
    await board.end(board.manager.task_handler[running])


async def _late(board, kind):
    """两个都在前台、两分钟前就该跑的，定时器那以后还没看过。"""
    planned = _this_minute() - timedelta(minutes=2)
    board.clock._timed_cursor = planned - timedelta(minutes=5)
    queues = []
    for script in (board.first, board.second):
        if kind == "timed":
            uid, _ = await _on(board, script, planned)
        else:
            uid, queue = await _on(
                board,
                script,
                Info={"CycleEnabled": True},
                Cycle={"IntervalMinutes": 60},
            )
            queue.Cycle.NextRunAtOverride = planned
            await queue.commit()
        queues.append(str(uid))
    return planned, queues


@pytest.mark.parametrize("kind", ["timed", "cycle"])
@pytest.mark.parametrize("timer_first", [False, True])
async def test_late_ones_still_run_one_by_one(desktop, kind, timer_first):
    """电脑睡过了点再醒，旁边和定时器谁先看都一样：同一个桌面上一个一个来，各跑一次。"""
    board = desktop
    planned, queues = await _late(board, kind)
    looks = [board.wait.check, board.clock.timed_start]
    for look in reversed(looks) if timer_first else looks:
        await look()
    await board.until(lambda: len(board.started) == 1)
    (run,) = board.manager.task_handler.values()
    (waiting,) = board.wait.waiting.values()
    assert {run.target_id, waiting.queue_id} == set(queues)
    assert waiting.planned == planned

    await board.end(run)
    await _tick(board)
    await board.until(lambda: len(board.started) == 2)
    await board.end(*board.manager.task_handler.values())
    await _tick(board)
    assert sorted(board.started) == ["原神", "绝区零"]
    assert not board.manager.task_handler and not board.wait.waiting


@pytest.mark.parametrize("timer_first", [False, True])
async def test_late_timed_and_cycle_of_one_queue_run_once(desktop, timer_first):
    """睡过点，同一条队列的定时和循环都该跑了：并成一次，循环从现在重新数。"""
    board = desktop
    planned, (first, _) = await _late(board, "timed")
    loop = Config.QueueConfig[UUID(first)]
    await Config.update_queue(first, {"Info": {"CycleEnabled": True}})
    loop.Cycle.NextRunAtOverride = planned
    await loop.commit()
    looks = [board.wait.check, board.clock.timed_start]
    for look in reversed(looks) if timer_first else looks:
        await look()
    await board.until(lambda: len(board.started) == 1)
    for _ in range(2):
        await board.end(*board.manager.task_handler.values())
        await _tick(board)
        await board.until(lambda: len(board.started) == 2)
    assert sorted(board.started) == ["原神", "绝区零"]
    assert loop.Cycle.NextRunAt > datetime.now().astimezone() + timedelta(minutes=400)
    await board.until(lambda: not board.manager.task_handler)


async def test_late_slots_of_one_queue_count_as_one(desktop):
    """同一条队列睡过了两个点：只跑一次，也不会一个排着、一个直接开。"""
    board = desktop
    now = _this_minute()
    board.clock._timed_cursor = now - timedelta(minutes=9)
    early, late = now - timedelta(minutes=6), now - timedelta(minutes=2)
    slots = [
        {"Info": {"Time": one.isoformat(), "Days": [one.strftime("%A")]}}
        for one in (early, late)
    ]
    await _on(board, board.first, early)
    await _on(board, board.second, Info={"TimeEnabled": True}, TimeSet=slots)
    for look in (board.wait.check, board.clock.timed_start):
        await look()
    await board.until(lambda: len(board.started) == 1)
    assert len(board.manager.task_handler) == 1 and len(board.wait.waiting) == 1
    await board.end(*board.manager.task_handler.values())
    await _tick(board)
    await board.until(lambda: len(board.started) == 2)
    await board.end(*board.manager.task_handler.values())
    await _tick(board)
    assert sorted(board.started) == ["原神", "绝区零"]


async def test_loop_overdue_when_the_software_opens_runs_once(desktop):
    """启动时运行、循环也早该跑了的一条：打开软件只开一轮。"""
    board = desktop
    _, queue = await _on(
        board,
        board.first,
        Info={"StartUpMode": "Always", "CycleEnabled": True},
        Cycle={"IntervalMinutes": 60},
    )
    queue.Cycle.NextRunAtOverride = _this_minute() - timedelta(hours=3)
    await queue.commit()
    await board.wait.check()
    await board.clock.timed_start(startup=True)
    (run,) = board.manager.task_handler.values()
    assert run.task_info.info.trigger == TaskTriggerReason.STARTUP
    assert _near(queue.Cycle.NextRunAt, 60) or _near(queue.Cycle.NextRunAt, 59)
    await board.until(lambda: board.started == ["原神"])
    await board.end(run)


async def test_taking_over_while_the_timer_is_still_accepting(desktop, monkeypatch):
    """进会话的要先问插件，受理到一半会停下来等；旁边这时来看，也还是一个一个来、各跑一次。"""
    board = desktop
    await _late(board, "timed")
    activate = TaskItem.activate

    async def slow(self, **kwargs):
        await asyncio.sleep(0.05)
        await activate(self, **kwargs)

    monkeypatch.setattr(TaskItem, "activate", slow)
    accepting = asyncio.create_task(board.clock.timed_start())
    await asyncio.sleep(0.01)
    await board.wait.check()
    await accepting
    for count in (1, 2):
        await board.until(lambda n=count: len(board.started) == n)
        assert len(board.manager.task_handler) == 1
        await board.end(*board.manager.task_handler.values())
        await _tick(board)
    assert sorted(board.started) == ["原神", "绝区零"]
    assert not board.manager.task_handler and not board.wait.waiting


@pytest.mark.parametrize("timer_first", [False, True])
async def test_moving_a_waiting_loop_to_now_keeps_it_waiting(
    desktop, on_the_minute, timer_first
):
    board = desktop
    first, _ = await _on(board, board.first)
    loop, queue = await _on(
        board, board.second, Info={"CycleEnabled": True}, Cycle={"IntervalMinutes": 60}
    )
    queue.Cycle.NextRunAtOverride = _this_minute()
    await queue.commit()
    running = await board.manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(first)}})
    await board.until(lambda: board.started == ["原神"])
    await _tick(board)
    assert list(board.wait.waiting) == [str(loop)]

    # 排着的时候用户在时间轴上把下次挪到现在：还是这一次，谁先看都不插队
    moved = {"Cycle": {"NextRunAtOverride": _this_minute()}}
    await apply_queue_writes([{"op": "update", "queueId": loop, "queue": moved}])
    looks = [board.wait.check, board.clock.timed_start]
    for look in reversed(looks) if timer_first else looks:
        await look()
    assert list(board.wait.waiting) == [str(loop)] and board.started == ["原神"]
    # 软件这时没了，重开后最多晚十分钟接上，不用再等一个间隔
    assert _near(queue.Cycle.NextRunAt, 10) or _near(queue.Cycle.NextRunAt, 9)
    await board.end(board.manager.task_handler[running])
    await _tick(board)
    await board.until(lambda: board.started == ["原神", "绝区零"])
    await board.end(*board.manager.task_handler.values())


async def test_loop_taken_over_early_is_reported_right_away(desktop):
    """循环提前几秒接手，下次当场推走：这时就得说它在等，不然画面会画到十分钟后。"""
    board = desktop
    first, _ = await _on(board, board.first)
    soon = datetime.now().astimezone() + timedelta(seconds=4)
    loop, queue = await _on(board, board.second, Info={"CycleEnabled": True})
    queue.Cycle.NextRunAtOverride = soon
    await queue.commit()
    running = await board.manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(first)}})
    await board.until(lambda: board.started == ["原神"])
    await board.wait.check()
    assert _near(queue.Cycle.NextRunAt, 10)
    assert list(board.wait.waiting) == [str(loop)]
    await board.end(board.manager.task_handler[running])


async def test_loop_the_timer_already_took_is_not_run_again(
    desktop, on_the_minute, monkeypatch
):
    """旧页面把排着的循环挪到现在，定时器先受理了、还没受理完：排着的那次就算它的，不再跑一遍。"""
    board = desktop
    first, _ = await _on(board, board.first)
    loop, queue = await _on(
        board, board.second, Info={"CycleEnabled": True}, Cycle={"IntervalMinutes": 60}
    )
    queue.Cycle.NextRunAtOverride = _this_minute()
    await queue.commit()
    await board.manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(first)}})
    await board.until(lambda: board.started == ["原神"])
    await _tick(board)
    assert list(board.wait.waiting) == [str(loop)]

    activate = TaskItem.activate

    async def slow(self, **kwargs):
        await asyncio.sleep(0.05)
        await activate(self, **kwargs)

    monkeypatch.setattr(TaskItem, "activate", slow)
    moved = {"Cycle": {"NextRunAtOverride": _this_minute().isoformat()}}
    await Config.update_queue(str(loop), moved)
    accepting = asyncio.create_task(board.clock.timed_start())
    await asyncio.sleep(0.01)
    await board.wait.check()
    await accepting
    board.release.set()
    await board.until(lambda: not board.manager.task_handler)
    await _tick(board)
    await board.until(lambda: not board.manager.task_handler)
    assert board.started.count("绝区零") == 1 and not board.wait.waiting


async def test_due_again_while_waiting_is_the_same_wait(desktop, on_the_minute):
    """排着的时候循环、另一个定时也到点：并成一次，定时器不会另开一个。"""
    board = desktop
    first, _ = await _on(board, board.first)
    second, queue = await _on(
        board,
        board.second,
        _this_minute(),
        Info={"CycleEnabled": True},
        Cycle={"IntervalMinutes": 60},
    )
    running = await board.manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(first)}})
    await board.until(lambda: board.started == ["原神"])
    await _tick(board)
    queue.Cycle.NextRunAtOverride = _this_minute()
    await queue.commit()
    await _tick(board)
    assert board.started == ["原神"] and list(board.wait.waiting) == [str(second)]
    assert _near(queue.Cycle.NextRunAt, 60) or _near(queue.Cycle.NextRunAt, 59)
    await board.end(board.manager.task_handler[running])
    await _tick(board)
    await board.until(lambda: board.started == ["原神", "绝区零"])
    await board.end(*board.manager.task_handler.values())
    await _tick(board)
    assert not board.manager.task_handler


async def test_timed_and_cycle_on_the_same_minute_run_once(board, monkeypatch):
    monkeypatch.setattr(Config.setting.Timeline, "Enabled", True)
    monkeypatch.setattr("app.core.timeline.run_wait._LEAD", timedelta(minutes=1))
    planned = _this_minute() + timedelta(minutes=1)
    monkeypatch.setattr(timer, "_local_now", lambda: planned)
    _, queue = await _on(
        board,
        board.item["Info"]["ScriptId"],
        planned,
        Info={"CycleEnabled": True},
        Cycle={"IntervalMinutes": 120, "NextRunAtOverride": planned.isoformat()},
    )
    wait = _RunWait()
    await wait.check()
    await board.clock.timed_start()
    (run,) = board.manager.task_handler.values()
    assert run.task_info.info.trigger == TaskTriggerReason.TIMED
    assert queue.Cycle.NextRunAt == planned + timedelta(minutes=120)
    await board.end(run)


async def test_canceling_a_waiting_follower_does_not_leave_a_loop(
    desktop, on_the_minute
):
    board = desktop
    first, _ = await _on(board, board.first)
    second, queue = await _on(
        board, board.second, Info={"FollowQueueId": str(first), "FollowMinutes": 5}
    )
    await Config.update_queue(
        str(second),
        {
            "Info": {"CycleEnabled": True},
            "Cycle": {"NextRunAtOverride": _this_minute().isoformat()},
        },
    )
    running = await board.manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(first)}})
    await board.until(lambda: board.started == ["原神"])
    await _tick(board)
    assert await board.wait.cancel(str(second))
    assert not queue.Info.CycleEnabled
    await board.end(board.manager.task_handler[running], stop=True)


async def test_canceling_a_waiting_loop_still_counts_from_the_end(
    desktop, on_the_minute
):
    """取消时排的下次不是用户指定的，之后跑完照样重新数。"""
    board = desktop
    first, _ = await _on(board, board.first)
    loop, queue = await _on(
        board,
        board.second,
        Info={"CycleEnabled": True},
        Cycle={"IntervalMinutes": 30, "IntervalAnchor": "finish"},
    )
    await board.run(loop)
    await board.until(lambda: _near(queue.Cycle.NextRunAt, 30))
    queue.Cycle.NextRunAtOverride = _this_minute()
    await queue.commit()
    running = await board.manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(first)}})
    await board.until(lambda: board.started[-1] == "原神")
    await _tick(board)
    assert await board.wait.cancel(str(loop))
    canceled = queue.Cycle.NextRunAt
    assert _near(canceled, 30) or _near(canceled, 29)
    await board.end(board.manager.task_handler[running])
    await board.run(loop)
    await board.until(lambda: queue.Cycle.NextRunAt != canceled)
    assert _near(queue.Cycle.NextRunAt, 30)


async def _waiting_loop(board, minutes):
    """前一个占着桌面，这条从跑完算起的循环到了点、正排着。"""
    first, _ = await _on(board, board.first)
    loop, queue = await _on(
        board,
        board.second,
        Info={"CycleEnabled": True},
        Cycle={"IntervalMinutes": minutes, "IntervalAnchor": "finish"},
    )
    queue.Cycle.LastRunAt = _this_minute() - timedelta(minutes=2 * minutes)
    queue.Cycle.NextRunAtOverride = _this_minute()
    await queue.commit()
    running = await board.manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(first)}})
    await board.until(lambda: board.started == ["原神"])
    await _tick(board)
    assert board.wait.claimed(str(loop))
    return board.manager.task_handler[running], loop, queue


@pytest.mark.parametrize("how", ["cancel", "reset"])
async def test_short_loop_counts_from_now_when_its_wait_is_canceled(
    desktop, on_the_minute, how
):
    """排着时取消、重置计时：从现在数一个间隔，不因为刚才在排队就推到十分钟后。"""
    board = desktop
    running, loop, queue = await _waiting_loop(board, 3)
    if how == "cancel":
        assert await board.wait.cancel(str(loop))
    else:
        await queue.reset_cycle_timer()
    await board.end(running)
    await asyncio.sleep(0.05)
    # 推算的下次抹掉了秒
    assert _near(queue.Cycle.NextRunAt, 3) or _near(queue.Cycle.NextRunAt, 2)


@pytest.mark.parametrize("anchor", ["start", "finish"])
async def test_loop_paused_while_waiting_does_not_keep_the_pushed_back_next(
    desktop, on_the_minute, anchor
):
    """排着时停用：接手时推后的下次不留着，不然再启用就定在十分钟后。"""
    board = desktop
    running, loop, queue = await _waiting_loop(board, 60)
    queue.Cycle.IntervalAnchor = anchor
    await queue.commit()
    assert _near(queue.Cycle.NextRunAtOverride, 10)
    paused = {"CycleEnabled": False, "PausedTriggers": ["Cycle"]}
    await Config.update_queue(str(loop), {"Info": paused})
    # 页面存完马上读回来，再启用时照着读到的写
    assert queue.Cycle.NextRunAtOverride is None
    await board.wait.check()
    assert not board.wait.claimed(str(loop))
    await board.end(running)
    await asyncio.sleep(0.05)
    assert _near(queue.Cycle.NextRunAt, 60) or _near(queue.Cycle.NextRunAt, 59)


async def test_waiting_loop_whose_next_has_passed_is_not_opened_on_top(
    desktop, on_the_minute
):
    """排着时去掉指定的下次，算出来早过了点：定时器先看到，也不在前一个还跑着时另开。"""
    board = desktop
    running, loop, _ = await _waiting_loop(board, 30)
    await Config.update_queue(str(loop), {"Cycle": {"NextRunAtOverride": None}})
    await board.clock.timed_start()
    await asyncio.sleep(0.02)
    assert board.started == ["原神"]
    await board.end(running)


async def test_the_one_behind_is_on_its_own_once_the_head_is_deleted(board):
    """前一条删了：正等着的那次不跑了；自己打开循环能一直转下去。"""
    first, _ = await board.queue()
    second, queue = await board.queue(
        Info={"FollowQueueId": str(first), "FollowMinutes": 15}
    )
    await board.run(first)
    await board.until(lambda: queue.Info.CycleEnabled)
    await Config.del_queue(str(first))
    assert queue.Info.FollowQueueId is None and not queue.Info.CycleEnabled

    await Config.update_queue(str(second), {"Info": {"CycleEnabled": True}})
    queue.Cycle.NextRunAtOverride = datetime.now().astimezone()
    await queue.commit()
    await board.clock.timed_start()
    (run,) = board.manager.task_handler.values()
    await board.end(run)
    await asyncio.sleep(0.05)
    assert queue.Info.CycleEnabled


async def test_turning_a_trigger_on_ends_the_pause(board):
    """在新版里停用、接在别的后面的，旧页面打开了定时就算在用，前一条跑完照样接着跑。"""
    first, _ = await board.queue()
    second, queue = await board.queue(
        Info={
            "FollowQueueId": str(first),
            "FollowMinutes": 15,
            "PausedTriggers": [],
        }
    )
    await board.run(first)
    await asyncio.sleep(0.05)
    assert not queue.Info.CycleEnabled
    await Config.update_queue(str(second), {"Info": {"TimeEnabled": True}})
    await board.run(first)
    await board.until(lambda: queue.Info.CycleEnabled)
    assert _near(queue.Cycle.NextRunAt, 15)


async def test_moving_a_waiting_one_to_another_day_lets_it_go(desktop, on_the_minute):
    board = desktop
    first, _ = await _on(board, board.first)
    _, queue = await _on(board, board.second, _this_minute())
    running = await board.manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(first)}})
    await board.until(lambda: board.started == ["原神"])
    await _tick(board)
    assert board.wait.waiting
    (slot,) = queue.TimeSet.values()
    slot.Info.Days = [(_this_minute() + timedelta(days=1)).strftime("%A")]
    await slot.commit()
    await board.end(board.manager.task_handler[running])
    await _tick(board)
    assert not board.wait.waiting and board.started == ["原神"]


async def test_power_waits_for_the_one_some_minutes_behind(board, monkeypatch):
    power = core.Power
    monkeypatch.setattr(power, "set_power", lambda *_: asyncio.sleep(0))
    first, _ = await board.queue(Info={"AfterAccomplish": "Shutdown"})
    _, follower = await board.queue(
        Info={"FollowQueueId": str(first), "FollowMinutes": 10}
    )
    await board.run(first)
    await board.until(lambda: follower.Info.CycleEnabled)
    await board.until(lambda: power.power_task is None)
    assert power.signal == PowerSignal.SHUTDOWN


async def test_interval_from_the_end_counts_the_whole_string(desktop):
    board = desktop
    head, queue = await _on(
        board,
        board.first,
        Info={"CycleEnabled": True},
        Cycle={"IntervalMinutes": 3, "IntervalAnchor": "finish"},
    )
    await _on(
        board, board.second, Info={"FollowQueueId": str(head), "FollowMinutes": 0}
    )
    running = await board.manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(head)}})
    await board.until(lambda: _near(queue.Cycle.NextRunAt, 10))
    await board.end(board.manager.task_handler[running])
    await board.wait.check()
    await board.until(lambda: board.started == ["原神", "绝区零"])
    # 后面那条还在跑，下次继续往后推
    assert _near(queue.Cycle.NextRunAt, 10)
    await board.end(*board.manager.task_handler.values())
    await board.until(lambda: _near(queue.Cycle.NextRunAt, 3))


@pytest.mark.parametrize("weeks", [0, 1, 2])
async def test_once_slots_skip_the_same_weekday_before_their_date(
    board, monkeypatch, weeks
):
    """定在下周、下下周的，这周同一天到点不跑；到了那一周再把星期补回来。"""
    now = _this_minute()
    planned = now + timedelta(weeks=weeks)
    info = {"Time": now.isoformat(), "Days": [now.strftime("%A")]}
    _, queue = await board.queue(
        Info={"TimeEnabled": True},
        TimeSet=[{"Info": info | {"OnceDate": planned.date().isoformat()}}],
    )
    await settle_once_days()
    await board.clock.timed_start()
    assert len(board.manager.task_handler) == (weeks == 0)
    if weeks:
        (slot,) = queue.TimeSet.values()
        assert slot.Info.Days == []
        await settle_once_days(planned.replace(tzinfo=None) - timedelta(days=6))
        assert slot.Info.Days == info["Days"]
    else:
        await board.end(*board.manager.task_handler.values())


def _dated(planned, day, days):
    return {
        "Info": {
            "Time": planned.isoformat(),
            "OnceDate": day.isoformat(),
            "Days": days,
        }
    }


@pytest.mark.parametrize("timeline", [True, False])
@pytest.mark.parametrize("filled", [True, False])
@pytest.mark.parametrize("order", ["here first", "timer first"])
async def test_dated_slot_runs_once_when_the_computer_wakes_late(
    desktop, monkeypatch, timeline, filled, order
):
    """那天晚醒两分钟：星期填没填上、旁边和定时器谁先看、用不用新版，都正好跑一次。"""
    board = desktop
    monkeypatch.setattr(Config.setting.Timeline, "Enabled", timeline)
    planned = _this_minute() - timedelta(minutes=2)
    days = [planned.strftime("%A")] if filled else []
    uid, _ = await _on(
        board,
        board.first,
        Info={"TimeEnabled": True},
        TimeSet=[_dated(planned, planned.date(), days)],
    )
    asleep_since = planned - timedelta(minutes=5)
    board.clock._timed_cursor = board.wait._looked = asleep_since
    looks = [board.wait.check, settle_once_days, board.clock.timed_start]
    for _ in range(2):
        for look in looks if order == "here first" else reversed(looks):
            await look()
        await asyncio.sleep(0.02)
    await board.until(lambda: board.started == ["原神"])
    (run,) = board.manager.task_handler.values()
    assert run.task_info.info.trigger == TaskTriggerReason.TIMED
    await board.end(run)
    await _tick(board)
    assert board.started == ["原神"]
    await tidy_once_slots()
    assert uid not in Config.QueueConfig


async def test_dated_slot_set_after_its_time_is_not_made_up(desktop):
    """过了点才排上的不补，只补睡过去的。"""
    board = desktop
    planned = _this_minute() - timedelta(minutes=2)
    board.wait._looked = planned - timedelta(minutes=5)
    await _tick(board)
    await _on(
        board,
        board.first,
        Info={"TimeEnabled": True},
        TimeSet=[_dated(planned, planned.date(), [])],
    )
    await _tick(board)
    assert not board.manager.task_handler and not board.wait.claimed(board.first)


@pytest.mark.parametrize("weekly", [True, False])
async def test_dated_slot_left_over_does_not_run_a_week_later(board, weekly):
    """睡过了那天，下周同一时刻才醒，定时器比清理先看：不跑；同一条里按星期的照跑。"""
    planned = _this_minute() - timedelta(minutes=2)
    today = [planned.strftime("%A")]
    slots = [_dated(planned, planned.date() - timedelta(days=7), today)]
    if weekly:
        slots.append({"Info": {"Time": planned.isoformat(), "Days": today}})
    uid, queue = await board.queue(Info={"TimeEnabled": True}, TimeSet=slots)
    before = queue.Data.LastTimedStart
    board.clock._timed_cursor = planned - timedelta(minutes=5)
    await board.clock.timed_start()
    assert len(board.manager.task_handler) == weekly
    assert (queue.Data.LastTimedStart > before) == weekly
    for run in list(board.manager.task_handler.values()):
        await board.end(run)
    await tidy_once_slots()
    assert (uid in Config.QueueConfig) == weekly and len(queue.TimeSet) == weekly


@pytest.mark.parametrize("missed", [2, 10])
async def test_missed_weekly_slot_does_not_vouch_for_a_leftover_one(
    board, monkeypatch, missed
):
    """同一条里按星期的那个点，没开软件错过了、或者晚得不补了，不能替过期的那个放行。"""
    now = _this_minute()
    weekly = now - timedelta(minutes=missed)
    await board.queue(
        Info={"TimeEnabled": True},
        TimeSet=[
            _dated(now, now.date() - timedelta(days=7), [now.strftime("%A")]),
            {"Info": {"Time": weekly.isoformat(), "Days": [weekly.strftime("%A")]}},
        ],
    )
    if missed == 10:
        # 睡着的时候两个点都过了
        board.clock._timed_cursor = weekly - timedelta(minutes=5)
    asked = []
    start = board.manager.start

    async def counted(*args, **kwargs):
        asked.append(kwargs["trigger"])
        return await start(*args, **kwargs)

    monkeypatch.setattr(board.manager, "start", counted)
    for _ in range(3):
        await board.clock.timed_start()
    # 拦一次就够，这一分钟里不再每秒试一遍
    assert not board.manager.task_handler and len(asked) == 1


@pytest.mark.parametrize("dated", [False, True])
async def test_weekly_slot_still_starts_when_the_day_check_breaks(
    board, monkeypatch, dated
):
    """核对日期自己出了错，按星期的照样到点开；没有「只跑一次」的队列连核对都不走。"""
    now = _this_minute()
    slots = [{"Info": {"Time": now.isoformat(), "Days": [now.strftime("%A")]}}]
    if dated:
        slots.append(_dated(now, now.date() + timedelta(days=3), []))
    await board.queue(Info={"TimeEnabled": True}, TimeSet=slots)
    check = Mock(side_effect=AttributeError("改名了"))
    monkeypatch.setattr(run_wait, "_check_day", check)
    await board.clock.timed_start()
    (run,) = board.manager.task_handler.values()
    assert check.called == dated
    await board.end(run)


async def test_power_still_counts_down_when_our_bookkeeping_breaks(board, monkeypatch):
    """记结束时自己出了错，任务照常收尾，跑完关机照常倒计时。"""
    power = core.Power
    monkeypatch.setattr(power, "set_power", lambda *_: asyncio.sleep(0))
    broken = Mock(side_effect=RuntimeError("出错"))
    monkeypatch.setattr(run_watch.RunFollow, "finish", broken)
    uid, _ = await board.queue(Info={"AfterAccomplish": "Shutdown"})
    await board.run(uid)
    assert broken.called
    await board.until(lambda: power.power_task is not None)
    await power.cancel_power_task()


async def test_leftover_slot_does_not_jump_in_while_the_weekly_one_waits(desktop):
    """睡醒时按星期的那个点已经接过来在排队，过期的「只跑一次」不能再另开一个。"""
    board = desktop
    now = _this_minute()
    weekly = now - timedelta(minutes=2)
    first, _ = await _on(board, board.first)
    second, _ = await _on(
        board,
        board.second,
        Info={"TimeEnabled": True},
        TimeSet=[
            {"Info": {"Time": weekly.isoformat(), "Days": [weekly.strftime("%A")]}},
            _dated(now, now.date() - timedelta(days=7), [now.strftime("%A")]),
        ],
    )
    running = await board.manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(first)}})
    await board.until(lambda: board.started == ["原神"])
    board.clock._timed_cursor = board.wait._looked = weekly - timedelta(minutes=5)
    await _tick(board)
    assert board.started == ["原神"] and list(board.wait.waiting) == [str(second)]
    await board.end(board.manager.task_handler[running])


@pytest.mark.parametrize("restarted", [False, True])
async def test_interval_from_the_end_replaces_the_next_set_before(
    board, monkeypatch, restarted
):
    """开跑以前定下的下次，不管谁定的、有没有重开过软件，跑完都重新数；跑着时又改的才留着。"""
    uid, queue = await board.queue(
        Info={"CycleEnabled": True},
        Cycle={"IntervalMinutes": 3, "IntervalAnchor": "finish"},
    )
    await board.run(uid)
    await board.until(lambda: _near(queue.Cycle.NextRunAt, 3))
    if restarted:
        monkeypatch.setattr(run_watch, "RunFollow", _RunFollow())

    async def choose(hours):
        planned = _this_minute() + timedelta(hours=hours)
        cycle = {"NextRunAtOverride": planned.isoformat()}
        await Config.update_queue(str(uid), {"Cycle": cycle})
        return planned

    await choose(5)
    task = await board.manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(uid)}})
    await board.end(board.manager.task_handler[task])
    await board.until(lambda: _near(queue.Cycle.NextRunAt, 3))

    task = await board.manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(uid)}})
    run = board.manager.task_handler[task]
    await board.until(lambda: run.task_info.info.status == "running")
    planned = await choose(7)
    await board.end(run)
    await asyncio.sleep(0.05)
    assert queue.Cycle.NextRunAt == planned


async def test_running_only_the_one_behind_keeps_the_next_the_user_chose(desktop):
    board = desktop
    planned = _this_minute() + timedelta(hours=3)
    head, queue = await _on(
        board,
        board.first,
        Info={"CycleEnabled": True},
        Cycle={
            "IntervalMinutes": 480,
            "IntervalAnchor": "finish",
            "NextRunAtOverride": planned.isoformat(),
        },
    )
    behind, _ = await _on(
        board, board.second, Info={"FollowQueueId": str(head), "FollowMinutes": 0}
    )
    await board.run(behind)
    await asyncio.sleep(0.05)
    assert queue.Cycle.NextRunAt == planned

    # 整串跑过一轮，下次是跑完数出来的：再单独跑后面那条，也不重新数
    await board.run(head)
    await board.wait.check()
    await board.until(lambda: len(board.started) == 3)
    await board.end(*board.manager.task_handler.values())
    await board.until(lambda: _near(queue.Cycle.NextRunAt, 480))
    counted = queue.Cycle.NextRunAt
    await board.run(behind)
    await asyncio.sleep(0.05)
    assert queue.Cycle.NextRunAt == counted


@pytest.mark.parametrize("gone", ["cancelled", "refused", "moved"])
async def test_loop_goes_on_when_the_one_behind_never_finishes(
    desktop, monkeypatch, gone
):
    """后面那条没跑成、或者跑着时被挪走，前面的循环从那一刻数起，不会一直往后推。"""
    board = desktop
    head, queue = await _on(
        board,
        board.first,
        Info={"CycleEnabled": True},
        Cycle={"IntervalMinutes": 3, "IntervalAnchor": "finish"},
    )
    behind, _ = await _on(
        board, board.second, Info={"FollowQueueId": str(head), "FollowMinutes": 0}
    )
    running = await board.manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(head)}})
    await board.until(lambda: _near(queue.Cycle.NextRunAt, 10))
    await board.end(board.manager.task_handler[running])
    assert _near(queue.Cycle.NextRunAt, 10) and board.wait.claimed(str(behind))

    if gone == "cancelled":
        assert await board.wait.cancel(str(behind))
    elif gone == "refused":

        async def refuse(*_, **__):
            raise ValueError("执行会话正在关闭")

        with monkeypatch.context() as patched:
            patched.setattr(board.manager, "start", refuse)
            await board.wait.check()
    else:
        await board.wait.check()
        await board.until(lambda: board.started == ["原神", "绝区零"])
        await Config.update_queue(str(behind), {"Info": {"FollowQueueId": None}})
    await board.until(lambda: _near(queue.Cycle.NextRunAt, 3))

    board.started.clear()
    queue.Cycle.NextRunAtOverride = datetime.now().astimezone()
    await queue.commit()
    await board.clock.timed_start()
    await board.until(lambda: board.started == ["原神"])
    board.release.set()
    await board.until(lambda: not board.manager.task_handler)


@pytest.mark.parametrize("anchor", ["start", "finish"])
async def test_shorter_interval_while_running_waits_for_the_end(board, anchor):
    uid, queue = await board.queue(
        Info={"CycleEnabled": True},
        Cycle={"IntervalMinutes": 480, "IntervalAnchor": anchor},
    )
    queue.Cycle.NextRunAtOverride = datetime.now().astimezone()
    await queue.commit()
    await board.clock.timed_start()
    (run,) = board.manager.task_handler.values()
    await board.until(lambda: run.task_info.info.status == "running")
    # 当它已经跑了一个半小时
    queue.Cycle.LastRunAt = datetime.now().astimezone() - timedelta(minutes=90)
    await queue.commit()

    await Config.update_queue(
        str(uid), {"Cycle": {"IntervalMinutes": 60, "IntervalAnchor": "finish"}}
    )
    # 保存完就已经在后面了，不等旁边再看一眼
    assert _near(queue.Cycle.NextRunAt, 10)
    await board.clock.timed_start()
    assert len(board.manager.task_handler) == 1
    await board.end(run)
    await board.until(lambda: _near(queue.Cycle.NextRunAt, 60))


async def test_next_moved_along_with_the_interval_is_not_the_users(board):
    """手动开跑时下次还远着；改短间隔，页面把下次一起挪到了眼前，也要等跑完再数。"""
    uid, queue = await board.queue(
        Info={"CycleEnabled": True},
        Cycle={"IntervalMinutes": 480, "IntervalAnchor": "finish"},
    )
    await board.run(uid)
    await board.until(lambda: _near(queue.Cycle.NextRunAt, 480))
    task = await board.manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(uid)}})
    run = board.manager.task_handler[task]
    await board.until(lambda: run.task_info.info.status == "running")

    soon = datetime.now().astimezone() + timedelta(minutes=1)
    cycle = {"IntervalMinutes": 60, "NextRunAtOverride": soon.isoformat()}
    await Config.update_queue(str(uid), {"Cycle": cycle})
    assert _near(queue.Cycle.NextRunAt, 10)
    await board.end(run)
    await board.until(lambda: _near(queue.Cycle.NextRunAt, 60))


async def _pause(uid):
    await Config.update_queue(
        str(uid), {"Info": {"CycleEnabled": False, "PausedTriggers": ["Cycle"]}}
    )


async def _enable(uid, queue):
    """和时间轴一样，把现在记着的下次一起发回来。"""
    planned = queue.Cycle.NextRunAtOverride
    fields = {
        "Info": {"CycleEnabled": True, "PausedTriggers": None},
        "Cycle": {"NextRunAtOverride": planned.isoformat()},
    }
    await apply_queue_writes([{"op": "update", "queueId": uid, "queue": fields}])


async def test_loop_disabled_while_running_still_counts_from_the_end(board):
    uid, queue = await board.queue(
        Info={"CycleEnabled": True},
        Cycle={"IntervalMinutes": 3, "IntervalAnchor": "finish"},
    )
    task = await board.manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(uid)}})
    await board.until(lambda: _near(queue.Cycle.NextRunAt, 10))
    await _pause(uid)
    await board.end(board.manager.task_handler[task])
    await board.until(lambda: _near(queue.Cycle.NextRunAt, 3))
    assert not queue.Info.CycleEnabled
    await _enable(uid, queue)
    assert _near(queue.Cycle.NextRunAt, 3)


@pytest.mark.parametrize("minutes", [3, 480])
async def test_loop_paused_and_enabled_while_running_waits_for_the_end(
    board, monkeypatch, minutes
):
    """跑着时停用、快到下次了才启用：页面把停用前的下次原样发回来，也不叠着再跑一轮。"""
    uid, queue = await board.queue(
        Info={"CycleEnabled": True},
        Cycle={"IntervalMinutes": minutes, "IntervalAnchor": "finish"},
    )
    monkeypatch.setattr(run_follow, "_AHEAD", timedelta(seconds=2))
    task = await board.manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(uid)}})
    queue.Cycle.NextRunAtOverride = None
    queue.Cycle.LastRunAt = datetime.now().astimezone() - timedelta(minutes=minutes)
    await queue.commit()
    await board.until(lambda: queue.Cycle.NextRunAtOverride is not None)
    await _pause(uid)
    monkeypatch.setattr(run_follow, "_AHEAD", timedelta(minutes=10))
    before = queue.Cycle.NextRunAtOverride
    await _enable(uid, queue)
    assert before < queue.Cycle.NextRunAt and _near(queue.Cycle.NextRunAt, 10)
    await board.end(board.manager.task_handler[task])
    await board.until(lambda: _near(queue.Cycle.NextRunAt, minutes))


@pytest.mark.parametrize("anchor", ["start", "finish"])
async def test_enabling_after_the_next_has_passed_does_not_run_at_once(board, anchor):
    uid, queue = await board.queue(
        Info={"CycleEnabled": True},
        Cycle={"IntervalMinutes": 30, "IntervalAnchor": anchor},
    )
    await _pause(uid)
    queue.Cycle.NextRunAtOverride = datetime.now().astimezone() - timedelta(hours=1)
    await queue.commit()
    await _enable(uid, queue)
    await board.clock.timed_start()
    assert not board.manager.task_handler
    # 推算的下次抹掉了秒
    assert _near(queue.Cycle.NextRunAt, 30) or _near(queue.Cycle.NextRunAt, 29)


async def test_loop_turned_on_while_running_waits_for_the_end(board):
    uid, queue = await board.queue()
    task = await board.manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(uid)}})
    run = board.manager.task_handler[task]
    await board.until(lambda: run.task_info.info.status == "running")
    loop = {"IntervalMinutes": 1, "IntervalAnchor": "finish"}
    await Config.update_queue(str(uid), {"Info": {"CycleEnabled": True}, "Cycle": loop})
    assert _near(queue.Cycle.NextRunAt, 10)

    # 自己指定了下次的，照用户的来，跑完也不改
    planned = datetime.now().astimezone() + timedelta(minutes=5)
    await Config.update_queue(
        str(uid), {"Cycle": {"NextRunAtOverride": planned.isoformat()}}
    )
    assert queue.Cycle.NextRunAt == planned
    # 再改间隔，页面跟着挪，还算用户指定的
    planned += timedelta(hours=1)
    cycle = {"IntervalMinutes": 2, "NextRunAtOverride": planned.isoformat()}
    await Config.update_queue(str(uid), {"Cycle": cycle})
    await board.end(run)
    await asyncio.sleep(0.05)
    assert queue.Cycle.NextRunAt == planned


async def test_two_starts_at_once_do_not_both_take_the_desktop(desktop):
    board = desktop
    # 正在存别的设置，两个都得等一下才能受理
    async with config_manager.transaction():
        starting = [
            asyncio.create_task(board.wait.request(_pick(one)))
            for one in (board.first, board.second)
        ]
        await asyncio.sleep(0.01)
    started = await asyncio.gather(*starting)
    assert started.count(None) == 1 and len(board.wait.waiting) == 1
    board.release.set()
    await board.until(lambda: not board.manager.task_handler)


async def test_canceling_one_that_is_just_starting_is_too_late(desktop, monkeypatch):
    board = desktop
    running = await board.wait.request(_pick(board.first))
    assert await board.wait.request(_pick(board.second)) is None
    (waiting,) = board.wait.waiting
    await board.end(board.manager.task_handler[running])

    accepting, go = asyncio.Event(), asyncio.Event()
    start = board.manager.start

    async def slow(*args, **kwargs):
        accepting.set()
        await go.wait()
        return await start(*args, **kwargs)

    monkeypatch.setattr(board.manager, "start", slow)
    checking = asyncio.create_task(board.wait.check())
    await accepting.wait()
    canceling = asyncio.create_task(board.wait.cancel(waiting))
    await asyncio.sleep(0.01)
    go.set()
    await checking
    assert not await canceling
    await board.until(lambda: board.started == ["原神", "绝区零"])
    await board.end(*board.manager.task_handler.values())


async def test_running_once_keeps_a_queue_the_old_page_made(board):
    """时间轴上为这一次建的，跑完整条删掉；旧页面配好的只去掉时间，留成手动的。"""
    past = _this_minute() - timedelta(minutes=30)
    slot = {
        "Time": past.isoformat(),
        "Days": [past.strftime("%A")],
        "OnceDate": past.date().isoformat(),
    }
    info = {"TimeEnabled": True}
    made = await apply_queue_writes(
        [
            {
                "op": "create",
                "ref": "a",
                "queue": {
                    "Info": info,
                    "TimeSet": [{"Info": slot}],
                    "QueueItem": [board.item],
                },
            }
        ]
    )
    old, queue = await Config.add_queue(payload={"Info": info})
    await Config.add_time_set(str(old), payload={"Info": slot})
    await Config.add_queue_item(str(old), payload=board.item)
    assert len(made) == 1 and len(Config.QueueConfig) == 2
    await tidy_once_slots()
    assert list(Config.QueueConfig.keys()) == [old]
    assert not queue.TimeSet and not queue.Info.TimeEnabled


async def test_loop_never_piles_up_on_its_own_last_round(
    desktop, on_the_minute, monkeypatch
):
    """上一轮桌面那一项完了、后台那一项还在跑：接着等，也不挡别的队列用桌面。"""
    board = desktop
    gates = {name: asyncio.Event() for name in ("原神", "script", "绝区零")}

    async def run_script(self, script):
        name = script.info.name
        board.started.append(name)
        await script.set_state(status="运行")
        await gates[name].wait()
        gates[name].clear()
        await script.set_state(status="完成")

    monkeypatch.setattr(ScriptExpander, "_run_script", run_script)
    uid, queue = await create_queue(
        {
            "QueueItem": [{"Info": {"ScriptId": board.first}}, board.item],
            "Info": {"CycleEnabled": True},
            "Cycle": {"IntervalMinutes": 5},
        }
    )
    await board.manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(uid)}})
    await board.until(lambda: board.started == ["原神"])
    queue.Cycle.NextRunAtOverride = _this_minute()
    await queue.commit()
    await _tick(board)
    assert await board.wait.request(_pick(board.second)) is None

    gates["原神"].set()
    await board.until(lambda: board.started == ["原神", "script"])
    await _tick(board)
    await board.until(lambda: board.started == ["原神", "script", "绝区零"])
    assert board.wait.claimed(str(uid))

    for name in ("绝区零", "script"):
        gates[name].set()
    await board.until(lambda: not board.manager.task_handler)
    await _tick(board)
    await board.until(lambda: board.started[3:] == ["原神"])
    gates["原神"].set()
    gates["script"].set()
    await board.until(lambda: not board.manager.task_handler)
