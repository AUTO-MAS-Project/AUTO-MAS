"""时间轴在旁边做的事：跑完隔几分钟再跑、只跑一次。到点受理的都是原来的定时器。"""

import asyncio
from datetime import datetime, timedelta

import pytest
import pytest_asyncio

import app.core as core
import app.core.run_follow as run_follow
import app.core.run_watch as run_watch
from app.core import Config, timer
from app.core.once_slots import settle_once_days, tidy_once_slots
from app.core.run_follow import _RunFollow
from app.core.run_wait import _RunWait
from app.models.config import GeneralConfig, GeneralUserConfig
from app.models.schema import TaskSelectionNode
from app.models.task import TaskMode, TaskTriggerReason
from app.task.script_expander import ScriptExpander
from app.utils.contracts.power import PowerSignal
from tests.support.scheduler import scheduler as scheduler

pytestmark = pytest.mark.asyncio


class Board:
    def __init__(self, manager, script):
        self.manager = manager
        self.item = {"Info": {"ScriptId": str(script)}}
        self.release = asyncio.Event()
        self.clock = timer._MainTimer()

    async def queue(self, **fields):
        return await Config.create_queue({"QueueItem": [self.item], **fields})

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
    monkeypatch.setattr(run_watch, "RunFollow", _RunFollow())
    host = Board(manager, sid)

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
    monkeypatch.setattr(run_watch, "RunWait", board.wait)
    monkeypatch.setattr(run_follow, "RunWait", board.wait)
    return board


async def _on(board, script, planned=None, **fields):
    if planned is not None:
        slot = {"Time": planned.isoformat(), "Days": [planned.strftime("%A")]}
        fields["Info"] = {"TimeEnabled": True, **fields.get("Info", {})}
        fields["TimeSet"] = [{"Info": slot}]
    return await Config.create_queue(
        {"QueueItem": [{"Info": {"ScriptId": script}}], **fields}
    )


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
    monkeypatch.setattr("app.core.run_wait._LEAD", timedelta(seconds=0))

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(_this_minute().timestamp(), tz)

    monkeypatch.setattr("app.core.run_wait.datetime", Clock)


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

    # 跑完马上开；前一个的跑完关机，挪到这个后面
    await board.end(board.manager.task_handler[running])
    await board.until(lambda: power.power_task is not None)
    await _tick(board)
    await board.until(lambda: board.started == ["原神", "绝区零"])
    (run,) = board.manager.task_handler.values()
    assert run.target_id == str(second)
    assert run.task_info.info.trigger == TaskTriggerReason.TIMED
    assert not board.wait.waiting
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


async def test_manual_start_waits_for_a_busy_desktop(desktop):
    board = desktop

    def pick(script):
        return {
            0: TaskSelectionNode(uid="-", children={0: TaskSelectionNode(uid=script)})
        }

    first = await board.wait.request(pick(board.first))
    await board.until(lambda: board.started == ["原神"])
    assert await board.wait.request(pick(board.second)) is None
    assert await board.wait.request(pick(board.first)) is None
    first_waiting, second_waiting = board.wait.waiting
    # 后台的不占桌面，照样马上开
    assert await board.wait.request(pick(board.item["Info"]["ScriptId"]))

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
    monkeypatch.setattr("app.core.run_wait._LEAD", timedelta(minutes=1))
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


async def test_interval_from_the_end_after_a_restart(board, monkeypatch):
    uid, queue = await board.queue(
        Info={"CycleEnabled": True},
        Cycle={"IntervalMinutes": 3, "IntervalAnchor": "finish"},
    )
    queue.Cycle.NextRunAtOverride = _this_minute() + timedelta(hours=5)
    await queue.commit()
    # 重开过：不记得这个下次是自己写的
    monkeypatch.setattr(run_watch, "RunFollow", _RunFollow())
    await board.run(uid)
    await board.until(lambda: _near(queue.Cycle.NextRunAt, 3))
