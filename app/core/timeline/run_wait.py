"""那一行还有任务没跑完，就先排在它后面，跑完马上开。

Windows 桌面和每个会话同一时间只适合跑一个；模拟器本来就会自己等，后台不用等，都不归这里管。
排着的有四种：

- 定时、循环：到点前几秒看一眼，要等的才接手。定时的先把「上次定时受理」写成这个点，
  循环的把下次往后推，定时器就不会再开。没开时间轴的不接手，和以前一样；
- 紧接在别的队列后面的（隔 0 分钟）：前一条跑完马上排进来，算作同一串，别的插不进中间；
- 在时间轴上点「开始」的。

不改定时器，也不碰受理和执行，轮到时照常走受理入口。
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Literal
from uuid import UUID, uuid4

from app.config import config_manager
from app.core import Config, Startup
from app.core.change_drain import ChangeGate
from app.core.timeline.lanes import item_lane, lane_kind, script_lane
from app.models.schema import TaskSelectionNode
from app.models.task import TaskItem, TaskMode, TaskTriggerReason
from app.utils import get_logger
from app.utils.contracts.power import PowerSignal
from app.utils.remote_origin import (
    REMOTE_RESTART_QUEUE_UNAVAILABLE,
    remote_restart_unavailable,
)

if TYPE_CHECKING:
    from app.models.config import QueueConfig

logger = get_logger("排在后面等")

# 定时器一秒看一次，提前这么久接手才赶得上
_LEAD = timedelta(seconds=5)
# 等着的循环下次至少在这么久以后；软件中途没了，重新打开时最多晚这么久接上。
# 等着的定时重开后隔得不比这久就接着等，再久就算错过，和定时器补跑的时限一样
_AHEAD = timedelta(minutes=10)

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
    # 等着的是哪个定时
    slot: UUID | None = None
    # 替循环写进去的下次；和现在的不一样，就是用户自己改过
    held: datetime | None = None
    # 上次把「还在等」存盘的时刻
    seen: datetime | None = None
    # 轮到了、受理成的任务
    task_id: UUID | None = None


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


def _due(uid: str, queue: QueueConfig, now: datetime) -> Iterator[Waiting]:
    """马上到点的定时和循环。"""
    tasks = {0: TaskSelectionNode(uid=uid)}
    if queue.Info.TimeEnabled:
        last = queue.Data.LastTimedStart.replace(tzinfo=None)
        wall = (now + _LEAD).replace(tzinfo=None)
        for slot_id, slot in queue.TimeSet.items():
            planned = datetime.combine(wall.date(), slot.Info.Time.time())
            if (
                slot.Info.Enabled
                and planned.strftime("%A") in slot.Info.Days
                # 只管马上到的；睡过头要补跑的由定时器自己来
                and wall - _LEAD - timedelta(seconds=1) < planned <= wall
                and planned > last
            ):
                yield Waiting("timed", planned.astimezone(), tasks, uid, slot=slot_id)
                break
    if queue.Info.CycleEnabled:
        cycle = queue.Cycle.NextRunAt
        if cycle is not None and cycle <= now + _LEAD:
            yield Waiting("cycle", cycle, tasks, uid)


def _still_wanted(waiting: Waiting) -> bool:
    """等的时候用户可能关掉、挪走或者改了时间，那就不再替它开。"""
    if waiting.queue_id is None:
        return True
    queue = Config.QueueConfig.get(waiting.queue_id)
    if queue is None:
        return False
    match waiting.kind:
        case "cycle":
            return (
                queue.Info.CycleEnabled
                and queue.Cycle.NextRunAtOverride == waiting.held
            )
        case "follow":
            return (
                queue.Info.FollowQueueId is not None
                and queue.Info.FollowMinutes == 0
                and queue.Info.PausedTriggers is None
            )
        case "timed":
            slot = queue.TimeSet.get(waiting.slot) if waiting.slot else None
            return (
                queue.Info.TimeEnabled
                and slot is not None
                and slot.Info.Enabled
                and slot.Info.Time.time() == waiting.planned.replace(tzinfo=None).time()
                and waiting.planned.strftime("%A") in slot.Info.Days
                and slot.Info.OnceDate in (None, waiting.planned.date())
            )
    return True


class _RunWait:
    def __init__(self) -> None:
        # 队列自己到点的用队列 ID，手动点的另起一个
        self._waiting: dict[str, Waiting] = {}
        self._task: asyncio.Task[None] | None = None
        self._changed = asyncio.Event()
        # 看桌面空不空到受理完是一口气，中间不能插进别的
        self._turn = asyncio.Lock()

    @property
    def waiting(self) -> dict[str, Waiting]:
        """到了点还在等的，按先后。"""
        now = datetime.now().astimezone()
        return {uid: one for uid, one in self._in_order() if one.planned <= now}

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
        """这次不等了；排好的时间不变。"""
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
            # 正等着更新、重启：不开新的，但要记着还在等，重开才接得上
            for waiting in self._waiting.values():
                if _still_wanted(waiting):
                    await self._keep(waiting, now)
            return
        if TaskManager.stopping_all:
            # 停止全部：等着的也不要了
            for uid in list(self._waiting):
                await self._drop(uid, now)
            return
        # 开发后端默认不让队列自己跑，这里跟着定时器来
        paused = (
            os.getenv("AUTO_MAS_BACKEND_REPO")
            and os.getenv("AUTO_MAS_DEVELOPER_AUTOMATION") != "1"
        )
        if Config.setting.Timeline.Enabled and not paused:
            await self._claim(now)
        await self._release(now)

    async def _claim(self, now: datetime) -> None:
        day = now.strftime("%A")
        busy = _busy_lanes(day)
        for waiting in self._waiting.values():
            busy |= _lanes_of(waiting.tasks, day)
        due = [
            (waiting, _queue_lanes(queue, day))
            for uid, queue in Config.QueueConfig.items()
            for waiting in _due(str(uid), queue, now)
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
            if not lanes & busy.union(*others):
                continue
            async with config_manager.transaction():
                if waiting.kind == "timed":
                    queue.Data.LastTimedStart = waiting.planned
                    queue.Data.WaitingSeenAt = waiting.seen = now
                else:
                    queue.Cycle.NextRunAtOverride = now + _AHEAD
                await queue.commit()
            waiting.held = queue.Cycle.NextRunAtOverride
            self._waiting[uid] = waiting

    @staticmethod
    async def _merge(queue: QueueConfig, again: Waiting, now: datetime) -> None:
        """已经在排队时又到点，并成一次，不让定时器另开一个。"""
        async with config_manager.transaction():
            if again.kind == "timed":
                queue.Data.LastTimedStart = again.planned
            elif queue.Info.FollowQueueId is not None:
                queue.Info.CycleEnabled = False
            else:
                queue.advance_cycle_timer(max(now, again.planned))
            await queue.commit()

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
        """隔一阵存一次，软件中途没了，重开时才知道它还在等。"""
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
            clock = planned.replace(tzinfo=None).time()
            slot = next(
                (
                    key
                    for key, s in queue.TimeSet.items()
                    if s.Info.Time.time() == clock
                ),
                None,
            )
            # 跨了零点的不补：队列项按当天星期挑，补了也可能一项都不跑
            late = now - seen > _AHEAD * 1.5 or planned.date() != now.date()
            if slot is None or late:
                logger.info(f"队列 {uid} 没等到前一个跑完，这一次不补了")
                await self._mark(queue, None)
                continue
            tasks = {0: TaskSelectionNode(uid=str(uid))}
            self._waiting[str(uid)] = Waiting(
                "timed", planned, tasks, str(uid), slot=slot, seen=seen
            )

    async def _run(self, uid: str, waiting: Waiting, now: datetime) -> None:
        from app.core import Power, TaskManager

        if waiting.kind == "cycle":
            waiting.held = await self._hold(Config.QueueConfig[UUID(uid)], now)
        postponed = await postpone_power()
        started = False
        try:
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


__all__ = ["RunWait", "Waiting", "head_of", "postpone_power", "string_from"]
