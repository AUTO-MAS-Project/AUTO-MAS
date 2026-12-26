"""那一行还有任务没跑完，就先排在它后面，跑完马上开。

Windows 桌面和每个会话同一时间只适合跑一个；模拟器本来就会自己等，后台不用等，都不归这里管。
排着的有五种：

- 定时、循环：到点前几秒看一眼，要等的才接手。电脑睡过了点、一时卡住没赶上的，
  定时器每受理一条，就趁它还没看下一条，把同一个桌面的接过来。
  定时的先把「上次定时受理」写成这个点，循环的把下次往后推，定时器就不会再开。
  没开时间轴的不接手，和以前一样；
- 只跑一次的，电脑睡了一周多、醒来星期还没填上（见 `once_slots`）：定时器认不出来，
  不管桌面空不空都由这里开；
- 紧接在别的队列后面的（隔 0 分钟）：前一条跑完马上排进来，算作同一串，别的插不进中间；
- 在时间轴上点「开始」的。

不改定时器，也不碰受理和执行，轮到时照常走受理入口。
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

from app.config import FieldChangeEvent, config_manager
from app.core import Config, Startup
from app.core.change_drain import ChangeGate
from app.core.timeline.lanes import item_lane, lane_kind, script_lane
from app.core.timer import TIMED_START_GRACE
from app.models.config import QueueConfig, TimeSet
from app.models.schema import TaskSelectionNode
from app.models.task import TaskItem, TaskMode, TaskTriggerReason
from app.utils import get_logger
from app.utils.contracts.power import PowerSignal
from app.utils.remote_origin import (
    REMOTE_RESTART_QUEUE_UNAVAILABLE,
    remote_restart_unavailable,
)

logger = get_logger("排在后面等")

# 定时器一秒看一次，提前这么久接手才赶得上
_LEAD = timedelta(seconds=5)
# 等着的循环把下次写成这么久以后，剩不到一半再往后推；软件中途没了，重开时最多晚这么久接上
_AHEAD = timedelta(minutes=10)
# 等着的定时也隔一半存一次盘；重开时离上次存盘不超过这么久的接着等，再久就算错过
_RESUME_WITHIN = _AHEAD * 1.5

_TRIGGERS = {
    "timed": TaskTriggerReason.TIMED,
    "cycle": TaskTriggerReason.CYCLE,
    "follow": TaskTriggerReason.TIMED,
    "manual": TaskTriggerReason.MANUAL,
}


@dataclass
class Waiting:
    kind: Literal["timed", "cycle", "follow", "manual"]
    planned: datetime
    tasks: Mapping[int, TaskSelectionNode]
    # 手动点的只跑选中的那些，不一定是一条队列
    queue_id: str | None = None
    # 接手时写进队列的时间，定时是「上次受理」，循环是「下次」；
    # 和现在的不一样，就是用户改过，或者定时器已经替它开了
    held: datetime | None = None
    # 上次把「还在等」存盘的时刻
    seen: datetime | None = None
    # 轮到了、受理成的任务
    task_id: UUID | None = None
    # 星期还没填上、定时器认不出来的
    unseen: bool = False


async def postpone_power() -> bool:
    """前一个跑完时没有别的任务，关机倒计时会先开始，那以后不收新任务。

    接着还要跑的，先把倒计时收回来，等下一个也跑完再重新开始。
    """
    from app.core import Power

    if Power.power_task is None:
        return False
    # 刚建好的倒计时要先跑一步，才看得出是哪种操作
    await asyncio.sleep(0)
    signal, delay = Power.current_power_operation, Power.current_power_remaining
    if signal is None:
        return False
    await Power.cancel_power_task()
    return await Power.set_signal(signal, overwrite=True, delay=max(delay, 1))


def _one_at_a_time(lane: str | None) -> bool:
    return lane is not None and lane_kind(lane) in ("desktop", "session")


def _queue_lanes(
    queue: QueueConfig, day: str, only: set[str] | None = None
) -> set[str]:
    """这条队列今天会占哪几个桌面；``only`` 是只跑其中几项时的那几项。"""
    lanes = (
        item_lane(item, Config.ScriptConfig.get(item.Info.ScriptId))
        for uid, item in queue.QueueItem.items()
        if day in item.Schedule.Days and (not only or str(uid) in only)
    )
    return {lane for lane in lanes if lane is not None and _one_at_a_time(lane)}


def _lanes_of(tasks: Mapping[int, TaskSelectionNode], day: str) -> set[str]:
    (root,) = tasks.values()
    chosen = {child.uid for child in root.children.values()}
    if (queue := Config.QueueConfig.get(root.uid)) is not None:
        return _queue_lanes(queue, day, chosen)
    entries = (Config.ScriptConfig.get(uid) for uid in chosen)
    lanes = (script_lane(entry) for entry in entries if entry is not None)
    return {lane for lane in lanes if lane is not None and _one_at_a_time(lane)}


def glued_after(queue_id: str) -> list[str]:
    """紧接着它跑的队列。"""
    return [
        str(uid)
        for uid, queue in Config.QueueConfig.items()
        if queue.Info.FollowQueueId == UUID(queue_id)
        and queue.Info.FollowMinutes == 0
        and queue.Info.PausedTriggers is None
    ]


def head_of(queue_id: str) -> str:
    """它所在那一串的头一条；自己就是头的交回自己。"""
    seen = {queue_id}
    while (queue := Config.QueueConfig.get(queue_id)) is not None:
        ahead = str(queue.Info.FollowQueueId)
        if queue.Info.FollowMinutes != 0 or ahead in seen:
            break
        if ahead not in Config.QueueConfig:
            break
        seen.add(ahead)
        queue_id = ahead
    return queue_id


def string_from(queue_id: str) -> list[str]:
    """它自己，和紧接在后面的那一串。"""
    found = [queue_id]
    for one in found:
        found += [uid for uid in glued_after(one) if uid not in found]
    return found


def _chain_lanes(queue_id: str, day: str) -> set[str]:
    """紧接在后面的那一串还要占的桌面，先替它们留着。"""
    lanes: set[str] = set()
    for uid in string_from(queue_id)[1:]:
        lanes |= _queue_lanes(Config.QueueConfig[UUID(uid)], day)
    return lanes


def _task_lanes(task: TaskItem) -> set[str]:
    """这个任务还没跑完的部分占着哪几个桌面；轮到下一项了，前一项才算收拾完。"""
    lanes = set()
    for script in task.script_list[max(task.current_index, 0) :]:
        entry = Config.ScriptConfig.get(script.info.script_id)
        if entry is None or not task.scheduled_this_run(script):
            continue
        lane = script_lane(entry, script.info.execution_session)
        if lane is not None and _one_at_a_time(lane):
            lanes.add(lane)
    return lanes


def _busy_lanes(day: str) -> set[str]:
    from app.core import TaskManager

    lanes: set[str] = set()
    for run in TaskManager.task_handler.values():
        if run.task_info.mode != TaskMode.AUTO_PROXY:
            continue
        lanes |= _task_lanes(run.task_info)
        if run.target_id in Config.QueueConfig:
            lanes |= _chain_lanes(run.target_id, day)
    return lanes


def _rings(slot: TimeSet, planned: datetime) -> bool:
    """这个定时那一刻响不响：带日期的只认那一天，其余的认星期。"""
    info = slot.Info
    if not info.Enabled or info.Time.time() != planned.replace(tzinfo=None).time():
        return False
    if info.OnceDate is not None:
        return info.OnceDate == planned.date()
    return planned.strftime("%A") in info.Days


def _last_ring(slot: TimeSet, wall: datetime) -> datetime:
    """最近一次轮到这个钟点是什么时候，不管那天响不响。"""
    planned = datetime.combine(wall.date(), slot.Info.Time.time())
    return planned if planned <= wall else planned - timedelta(days=1)


def _due(
    uid: str, queue: QueueConfig, now: datetime, looked: datetime | None
) -> Iterator[Waiting]:
    """马上到点的定时和循环；已经过了点、定时器还没看过的也算。

    ``looked`` 是这里上次看的时刻，定时器认不出来的照它算。
    """
    from app.core import MainTimer

    tasks = {0: TaskSelectionNode(uid=uid)}
    if queue.Info.TimeEnabled:
        wall, until = now.replace(tzinfo=None), (now + _LEAD).replace(tzinfo=None)
        minute = wall.replace(second=0, microsecond=0) - timedelta(microseconds=1)
        cursor = MainTimer.ensure_timed_cursor(now)
        # 和定时器认的一样：这一分钟里才设好的也算，晚太多的不补
        floor = max(
            wall - TIMED_START_GRACE, queue.Data.LastTimedStart.replace(tzinfo=None)
        )
        due: dict[datetime, bool] = {}
        for slot in queue.TimeSet.values():
            planned = _last_ring(slot, until)
            if not _rings(slot, planned):
                continue
            unseen = planned.strftime("%A") not in slot.Info.Days
            seen = (looked or cursor if unseen else cursor).replace(tzinfo=None)
            if planned > max(min(seen, minute), floor):
                due[planned] = unseen
        if due:
            # 几个点都过了也只跑一次，按最晚的算，前面的一起算跑过
            planned = max(due).astimezone()
            unseen = all(due.values())
            yield Waiting("timed", planned, tasks, uid, unseen=unseen)
    if queue.Info.CycleEnabled:
        cycle = queue.Cycle.NextRunAt
        if cycle is not None and cycle <= now + _LEAD:
            yield Waiting("cycle", cycle, tasks, uid)


def _scheduled_at(queue: QueueConfig, planned: datetime) -> bool:
    return queue.Info.TimeEnabled and any(
        _rings(slot, planned) for slot in queue.TimeSet.values()
    )


class _WrongDay(ValueError):
    """只跑一次的定时已经过了那一天。"""


def _check_day(queue: QueueConfig, before: datetime) -> None:
    """定时器认成今天该跑的，其实都是别的日期的，就不受理。

    电脑睡过了那一天，下周同一时刻才醒：过期的还没来得及清掉，星期却对得上。
    只看定时器这一次真认上的那几个：它没看到的、晚得不补的，不能替过期的放行。
    """
    from app.core import MainTimer

    now = datetime.now().astimezone()
    wall = now.replace(tzinfo=None)
    minute = wall.replace(second=0, microsecond=0) - timedelta(microseconds=1)
    cursor = MainTimer.ensure_timed_cursor(now).replace(tzinfo=None)
    # 存的是 UTC，换成现在的本地偏移，和定时器读到的一样
    last = before.astimezone(now.tzinfo).replace(tzinfo=None)
    since = max(min(cursor, minute), last)
    rung = {
        key: _rings(slot, planned)
        for uid, slot in queue.TimeSet.items()
        if slot.Info.Enabled
        and (planned := _last_ring(slot, wall)) > since
        and planned.strftime("%A") in slot.Info.Days
        and (key := (str(queue.uid), str(uid), planned)) not in MainTimer._timed_fired
    }
    if rung and not any(rung.values()):
        # 记成处理过了，不然这一分钟里它每秒都要再试一次
        MainTimer._timed_fired.update(rung)
        raise _WrongDay("只跑一次的定时已经过了那一天，这次不开")


def _written(queue: QueueConfig, kind: str) -> datetime | None:
    """接手定时、循环时写的是哪个时间。"""
    if kind == "timed":
        return queue.Data.LastTimedStart
    return queue.Cycle.NextRunAtOverride


def _still_wanted(waiting: Waiting) -> bool:
    """等的时候用户可能关掉、挪走或者改了时间，那就不再替它开。"""
    if waiting.queue_id is None:
        return True
    queue = Config.QueueConfig.get(waiting.queue_id)
    if queue is None:
        return False
    if waiting.kind == "follow":
        return (
            queue.Info.FollowQueueId is not None
            and queue.Info.FollowMinutes == 0
            and queue.Info.PausedTriggers is None
        )
    if _written(queue, waiting.kind) != waiting.held:
        return False
    if waiting.kind == "timed":
        return _scheduled_at(queue, waiting.planned)
    return queue.Info.CycleEnabled


class _RunWait:
    def __init__(self) -> None:
        # 队列自己到点的用队列 ID，手动点的另起一个
        self._waiting: dict[str, Waiting] = {}
        self._looked: datetime | None = None
        self._task: asyncio.Task[None] | None = None
        self._changed = asyncio.Event()
        # 从看桌面空不空到受理完，这里的几个入口互相插不进来；定时器和别处直接开的拦不住
        self._turn = asyncio.Lock()
        # 正在这里写队列的那个协程：写的时候也会收到受理通知，不用再接一遍
        self._writer: asyncio.Task[object] | None = None

    @property
    def waiting(self) -> dict[str, Waiting]:
        """到了点还在等的，按先后；循环一接手下次就推走了，提前那几秒也要交出去。"""
        now = datetime.now().astimezone()
        return {
            uid: one
            for uid, one in self._in_order()
            if one.kind == "cycle" or one.planned <= now
        }

    def _in_order(self) -> list[tuple[str, Waiting]]:
        """一串开了头就一口气跑完，后面几条总排在最前；其余的先到先跑。"""
        return sorted(
            self._waiting.items(),
            key=lambda entry: (entry[1].kind != "follow", entry[1].planned),
        )

    def claimed(self, queue_id: str) -> bool:
        return queue_id in self._waiting

    def planned_at(self, task_id: UUID) -> datetime | None:
        """这个任务排过队的话，原定几点。"""
        return next(
            (one.planned for one in self._waiting.values() if one.task_id == task_id),
            None,
        )

    async def let_go(self, queue: QueueConfig) -> None:
        """排着队的循环停用、关掉了，和取消一样从现在数；调用方已在事务里。

        接手时推后的下次不是用户定的，留着的话，再启用就定在那一刻。
        """
        waiting = self._waiting.get(str(queue.uid))
        if (
            waiting is not None
            and waiting.kind == "cycle"
            and waiting.held == queue.Cycle.NextRunAtOverride
        ):
            queue.advance_cycle_timer()
            await queue.commit()

    def task_ended(self) -> None:
        self._changed.set()

    def follow(self, queue_id: str) -> None:
        """这条队列跑完了，把紧接在它后面的排进来。"""
        now = datetime.now().astimezone()
        for uid in glued_after(queue_id):
            tasks = {0: TaskSelectionNode(uid=uid)}
            self._waiting.setdefault(uid, Waiting("follow", now, tasks, uid))

    async def request(self, tasks: Mapping[int, TaskSelectionNode]) -> UUID | None:
        """手动开始：桌面空着就马上开，交回任务；有人在跑就排着，交回空。"""
        async with self._turn:
            return await self._request(tasks)

    async def _request(self, tasks: Mapping[int, TaskSelectionNode]) -> UUID | None:
        from app.core import TaskManager

        now = datetime.now().astimezone()
        day = now.strftime("%A")
        lanes = _lanes_of(tasks, day)
        taken = _busy_lanes(day)
        for waiting in self._waiting.values():
            taken |= _lanes_of(waiting.tasks, day)
        if not lanes & taken:
            return await TaskManager.start(TaskMode.AUTO_PROXY, tasks)
        (root,) = tasks.values()
        queue = Config.QueueConfig.get(root.uid)
        if (
            queue is not None
            and queue.Info.AfterAccomplish == PowerSignal.RESTART_SELF
            and remote_restart_unavailable()
        ):
            # 轮到时已经不知道是谁点的，和受理入口一样，点的时候就拦
            raise RuntimeError(REMOTE_RESTART_QUEUE_UNAVAILABLE)
        self._waiting[str(uuid4())] = Waiting("manual", now, tasks)
        return None

    async def cancel(self, waiting_id: str) -> bool:
        """这次不等了：按星期的定时不变，只跑一次的随后删掉，循环从现在重新数。"""
        async with self._turn:
            if waiting_id not in self._waiting:
                return False
            await self._drop(waiting_id, datetime.now().astimezone())
            return True

    async def start(self) -> None:
        await self._resume()
        self._task = asyncio.create_task(self._loop())

    async def _loop(self) -> None:
        await Startup.wait()
        while True:
            try:
                await self.check()
            except Exception as error:
                logger.opt(exception=True).warning(f"没排上：{error}")
            self._changed.clear()
            try:
                await asyncio.wait_for(self._changed.wait(), 1)
            except TimeoutError:
                pass

    async def check(self) -> None:
        async with self._turn:
            await self._check()

    async def _check(self) -> None:
        from app.core import TaskManager

        now = datetime.now().astimezone()
        if not ChangeGate.accepting:
            # 正等着更新、重启：不开新的，但定时、循环要记着还在等，重开才接得上
            for waiting in self._waiting.values():
                if _still_wanted(waiting):
                    await self._keep(waiting, now)
            return
        if TaskManager.stopping_all:
            # 停止全部：等着的也不要了
            for uid in list(self._waiting):
                await self._drop(uid, now)
            return
        if not self._paused():
            await self._claim(now)
        self._looked = now
        await self._release(now)

    @staticmethod
    def _paused() -> bool:
        # 开发后端默认不让队列自己跑，这里跟着定时器来
        return bool(
            os.getenv("AUTO_MAS_BACKEND_REPO")
            and os.getenv("AUTO_MAS_DEVELOPER_AUTOMATION") != "1"
        )

    def _takes_over(self) -> bool:
        return Config.setting.Timeline.Enabled and not self._paused()

    def check_day(self, queue: QueueConfig, before: datetime) -> None:
        from app.core import TaskManager

        # 只管定时器正在受理的；这里自己开的早照日期认过了
        if not TaskManager.creating_count or self._writer is asyncio.current_task():
            return
        if any(slot.Info.OnceDate for slot in queue.TimeSet.values()):
            _check_day(queue, before)

    async def accepted(self, queue: QueueConfig, *, looped: bool) -> None:
        """定时器一口气把到点的全开了：它刚受理一条，趁还没看下一条，先接过来。

        已经在受理的事务里了，别处要写也得等，所以不用再拿 ``_turn``。
        """
        from app.core import TaskManager

        # 自己写的、只是改设置碰到这几个时间的，都不用
        if (
            not self._takes_over()
            or not TaskManager.creating_count
            or self._writer is asyncio.current_task()
        ):
            return
        now = datetime.now().astimezone()
        async with config_manager.transaction(new_boundary=True):
            if not looped:
                # 它自己别的触发也到点了：并成一次，不接着再开一个
                for again in _due(str(queue.uid), queue, now, self._looked):
                    await self._merge(queue, again, now)
            await self._claim(now, queue)

    async def look(self) -> None:
        """刚改成马上就到点的，要排队的在同一个事务里接过来，不给定时器先开的机会。"""
        if self._takes_over() and ChangeGate.accepting:
            await self._claim(datetime.now().astimezone())

    @contextmanager
    def _writing(self) -> Iterator[None]:
        before, self._writer = self._writer, asyncio.current_task()
        try:
            yield
        finally:
            self._writer = before

    async def _claim(self, now: datetime, accepted: QueueConfig | None = None) -> None:
        """``accepted`` 是刚受理、还没登记成任务的那一条，它要用的桌面也算占着。"""
        day = now.strftime("%A")
        busy = _busy_lanes(day)
        if accepted is not None:
            busy |= _queue_lanes(accepted, day) | _chain_lanes(str(accepted.uid), day)
        for waiting in self._waiting.values():
            busy |= _lanes_of(waiting.tasks, day)
        due = [
            (waiting, _queue_lanes(queue, day))
            for uid, queue in Config.QueueConfig.items()
            if accepted is None or uid != accepted.uid
            for waiting in _due(str(uid), queue, now, self._looked)
            # 没开时间轴的，只管定时器认不出来的
            if waiting.unseen or Config.setting.Timeline.Enabled
        ]
        for waiting, lanes in due:
            uid = waiting.queue_id
            assert uid is not None
            queue = Config.QueueConfig[UUID(uid)]
            # 同一条队列的定时和循环一起到点，也只跑一次
            both = waiting.kind == "cycle" and any(
                other.queue_id == uid and other.kind == "timed" for other, _ in due
            )
            if both or uid in self._waiting:
                await self._merge(queue, waiting, now)
                continue
            others = (theirs for other, theirs in due if other.queue_id != uid)
            # 同一分钟到点的也算撞上，一起接过来，一个一个开
            if not waiting.unseen and not lanes & busy.union(*others):
                continue
            async with config_manager.transaction():
                # 等着写的这一会儿，定时器可能已经把它开了
                if waiting not in _due(uid, queue, now, self._looked):
                    continue
                if waiting.kind == "timed":
                    queue.Data.LastTimedStart = waiting.planned
                    queue.Data.WaitingSeenAt = waiting.seen = now
                else:
                    queue.Cycle.NextRunAtOverride = now + _AHEAD
                with self._writing():
                    await queue.commit()
                waiting.held = _written(queue, waiting.kind)
            self._waiting[uid] = waiting

    async def _merge(self, queue: QueueConfig, again: Waiting, now: datetime) -> None:
        """已经在排队时又到点，并成一次，不让定时器另开一个。"""
        async with config_manager.transaction():
            if again not in _due(str(queue.uid), queue, now, self._looked):
                return
            waiting = self._waiting.get(str(queue.uid))
            if again.kind == "timed":
                queue.Data.LastTimedStart = again.planned
            elif waiting is not None and waiting.kind == "cycle":
                # 下次本来推到了后面，是用户又挪到了现在：还是这一次，接着等
                queue.Cycle.NextRunAtOverride = now + _AHEAD
            elif queue.Info.FollowQueueId is not None:
                queue.Info.CycleEnabled = False
            else:
                queue.advance_cycle_timer(max(now, again.planned))
            with self._writing():
                await queue.commit()
            if waiting is not None and waiting.kind == again.kind:
                waiting.held = _written(queue, waiting.kind)

    async def _release(self, now: datetime) -> None:
        from app.core import TaskManager

        day = now.strftime("%A")
        ahead: set[str] = set()
        for uid, waiting in self._in_order():
            if not _still_wanted(waiting):
                await self._forget(uid)
                continue
            if waiting.kind == "cycle" and any(
                run.target_id == uid for run in TaskManager.task_handler.values()
            ):
                # 自己上一轮还有别的项没跑完，不和自己叠着跑，也不替自己占着桌面
                await self._keep(waiting, now)
                continue
            lanes = _lanes_of(waiting.tasks, day)
            if waiting.planned <= now and not lanes & (ahead | _busy_lanes(day)):
                await self._run(uid, waiting, now)
                continue
            # 先到的先跑，后面的不能插到它前头
            ahead |= lanes
            await self._keep(waiting, now)

    async def _keep(self, waiting: Waiting, now: datetime) -> None:
        """定时和循环隔一阵存一次，软件中途没了，重开时才接得上；其余的不存。"""
        if waiting.queue_id is None:
            return
        queue = Config.QueueConfig[UUID(waiting.queue_id)]
        if waiting.kind == "cycle" and waiting.held is not None:
            if waiting.held < now + _AHEAD / 2:
                waiting.held = await self._hold(queue, now + _AHEAD)
        elif waiting.seen is not None and waiting.seen < now - _AHEAD / 2:
            waiting.seen = now
            await self._mark(queue, now)

    @staticmethod
    async def _hold(queue: QueueConfig, planned: datetime) -> datetime | None:
        async with config_manager.transaction():
            queue.Cycle.NextRunAtOverride = planned
            await queue.commit()
        return queue.Cycle.NextRunAtOverride

    @staticmethod
    async def _mark(queue: QueueConfig, seen: datetime | None) -> None:
        async with config_manager.transaction():
            queue.Data.WaitingSeenAt = seen
            await queue.commit()

    async def _forget(self, uid: str) -> None:
        waiting = self._waiting.pop(uid)
        queue = Config.QueueConfig.get(uid)
        if waiting.seen is not None and queue is not None:
            await self._mark(queue, None)

    async def _resume(self) -> None:
        """上次退出时还在等的定时，接着等；隔得太久的算错过。"""
        now = datetime.now().astimezone()
        for uid, queue in list(Config.QueueConfig.items()):
            if (seen := queue.Data.WaitingSeenAt) is None:
                continue
            planned = queue.Data.LastTimedStart
            # 跨了零点的不补：队列项按当天星期挑，补了也可能一项都不跑
            late = now - seen > _RESUME_WITHIN or planned.date() != now.date()
            if late or not _scheduled_at(queue, planned):
                logger.info(f"队列 {uid} 没等到前一个跑完，这一次不补了")
                await self._mark(queue, None)
                continue
            tasks = {0: TaskSelectionNode(uid=str(uid))}
            self._waiting[str(uid)] = Waiting(
                "timed", planned, tasks, str(uid), held=planned, seen=seen
            )

    async def _run(self, uid: str, waiting: Waiting, now: datetime) -> None:
        from app.core import Power, TaskManager

        if waiting.kind == "cycle":
            waiting.held = await self._hold(Config.QueueConfig[UUID(uid)], now)
        postponed = await postpone_power()
        started = False
        try:
            with self._writing():
                task_id = await TaskManager.start(
                    TaskMode.AUTO_PROXY, waiting.tasks, trigger=_TRIGGERS[waiting.kind]
                )
            waiting.task_id = task_id
            started = True
            # 等它真的开跑再划掉，画面上才不会有一瞬两边都没有它
            for _ in range(50):
                run = TaskManager.task_handler.get(task_id)
                if run is None or run.task_info.info.status != "pending":
                    break
                await asyncio.sleep(0.01)
        except Exception as error:
            logger.opt(exception=error).error(f"等到了却没开起来：{uid}")
        finally:
            await self._forget(uid)
            if postponed and not started and TaskManager.idle:
                await Power.start_power_task()

    async def _drop(self, uid: str, now: datetime) -> None:
        waiting = self._waiting[uid]
        if waiting.kind == "cycle" and _still_wanted(waiting):
            queue = Config.QueueConfig[UUID(uid)]
            if queue.Info.FollowQueueId is not None:
                # 接在别的后面的，平时循环是关着的
                await Config.update_queue(uid, {"Info": {"CycleEnabled": False}})
            else:
                async with config_manager.transaction():
                    queue.advance_cycle_timer(now)
                    await queue.commit()
        await self._forget(uid)


RunWait = _RunWait()


@QueueConfig.connect(phase="runtime", group="Data", field="LastStartupTime")
@QueueConfig.connect(phase="runtime", group="Data", field="LastTimedStart")
@QueueConfig.connect(phase="runtime", group="Cycle", field="LastRunAt")
async def _accepted(sender: object, event: FieldChangeEvent) -> None:
    """受理一条队列时会写这几个时间。

    日期不对的在这里拦下；除此以外，出错只是少核对、少排一次，不能连累正在受理的那条。
    """
    if not isinstance(event.node, QueueConfig):
        return
    if event.field == "LastTimedStart" and isinstance(event.old_value, datetime):
        try:
            RunWait.check_day(event.node, event.old_value)
        except _WrongDay:
            raise
        except Exception as error:
            logger.opt(exception=True).warning(f"没核对成日期，照定时器的开：{error}")
    try:
        await RunWait.accepted(event.node, looped=event.group == "Cycle")
    except Exception as error:
        logger.opt(exception=True).warning(f"没排上：{error}")


__all__ = ["RunWait", "Waiting", "head_of", "postpone_power", "string_from"]
