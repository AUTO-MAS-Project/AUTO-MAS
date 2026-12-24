"""跑完以后隔几分钟再跑。

只改循环的「下次运行时间」和开关，不碰受理和执行；到点由定时器受理，要排队的由 `run_wait` 受理。

- 间隔从跑完算起的循环：跑着的时候把下次往后推，跑完再写成「现在 + 间隔」。
- 接在别的队列后面的：平时循环关着，前一条跑完时打开并写上「现在 + 几分钟」，
  关机倒计时也先收回来；到点开跑时再关上，手动、定时开跑的不关。
  紧接着的（0 分钟）不等定时器，直接排进 `run_wait`。

在哪个页面改队列都走原来的保存，这里订阅改动，在同一个事务里跟着收拾。
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from app.config import (
    CollectionChangeEvent,
    ConfigCollection,
    FieldChangeEvent,
    config_manager,
)
from app.core import Config
from app.core.timeline.run_wait import RunWait, head_of, postpone_power, string_from
from app.models.config import QueueConfig
from app.models.task import TaskTriggerReason
from app.utils import get_logger

logger = get_logger("跑完后再跑")

# 跑着的时候，下次剩不到这么久的一半就推到这么久以后；软件中途没了，重开时最多晚这么久接上
_AHEAD = timedelta(minutes=10)
# 跑着的时候隔这么多秒看一眼跑完没有，只看内存
_GLANCE = 3


def _loops_from_finish(queue: QueueConfig) -> bool:
    """在时间轴上停用的也算：跑完照样数好下次，再启用时才接得上。"""
    return (
        (queue.Info.CycleEnabled or "Cycle" in (queue.Info.PausedTriggers or ()))
        and queue.Cycle.IntervalAnchor == "finish"
        and queue.Info.FollowQueueId is None
    )


class _RunFollow:
    def __init__(self) -> None:
        self._work: set[asyncio.Task[None]] = set()
        # 正在跑几个、推着下次的那个循环
        self._running: dict[str, int] = {}
        self._holding: dict[str, asyncio.Task[None]] = {}
        # 头一条跑过的那几串；只跑了后面的，前面那条的下次不用重新数
        self._begun: set[str] = set()
        # 开跑时的下次，和这一轮里写进去过的下次：跑完都重新数；不在里面的，就是跑着时用户又改过。
        # 只记最后一个不够：跑着时停用再启用，页面会把停用前的那个原样发回来
        self._written: dict[str, set[datetime]] = {}
        # 刚改了间隔的，那时写着的下次；接着通知的下次是同一个，就是跟着间隔一起挪的
        self._spaced: dict[str, datetime | None] = {}

    def _spawn(self, work: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        async def guarded() -> None:
            try:
                await work
            except Exception as error:
                logger.opt(exception=True).warning(f"没改成下次运行时间：{error}")

        task = asyncio.create_task(guarded())
        self._work.add(task)
        task.add_done_callback(self._work.discard)
        return task

    def begin(self, queue_id: str, trigger: TaskTriggerReason) -> None:
        self._running[queue_id] = self._running.get(queue_id, 0) + 1
        queue = Config.QueueConfig.get(queue_id)
        if queue is None:
            return
        if queue.Info.FollowQueueId is not None and trigger == TaskTriggerReason.CYCLE:
            self._spawn(self._disarm(queue_id))
        head = head_of(queue_id)
        if head == queue_id:
            self._begun.add(head)
        queue = Config.QueueConfig[UUID(head)]
        if not _loops_from_finish(queue) or head in self._holding:
            return
        planned = queue.Cycle.NextRunAtOverride
        if head == queue_id:
            self._written[head] = {planned} if planned is not None else set()
        self._holding[head] = self._spawn(self._hold(head))

    def finish(self, queue_id: str, *, cancelled: bool) -> None:
        left = self._running.get(queue_id, 1) - 1
        if left > 0:
            self._running[queue_id] = left
        else:
            self._running.pop(queue_id, None)
        if not cancelled:
            RunWait.follow(queue_id)
        ended = datetime.now().astimezone()
        # 后面还紧接着别的，就等整串跑完再数间隔，在那以前一直把下次往后推
        head = head_of(queue_id)
        if not self._going(head):
            if holding := self._holding.pop(head, None):
                holding.cancel()
            self._spawn(self._count_from(head, ended))
        if not cancelled:
            self._spawn(self._after(queue_id, ended))

    def _going(self, head: str) -> bool:
        """这一串还有没有在跑、在排队的。"""
        return any(
            uid in self._running or RunWait.claimed(uid) for uid in string_from(head)
        )

    def _mine(self, queue: QueueConfig) -> bool:
        """下次是推算的、这里写的，或者开跑以前就定下的；跑着时用户又改的不动。"""
        planned = queue.Cycle.NextRunAtOverride
        return planned is None or planned in self._written.get(str(queue.uid), ())

    async def _write(self, queue: QueueConfig, planned: datetime) -> None:
        """调用方已在事务里。"""
        queue.Cycle.NextRunAtOverride = planned
        await queue.commit()
        written = self._written.setdefault(str(queue.uid), set())
        written.add(queue.Cycle.NextRunAtOverride or planned)

    @staticmethod
    def _soon(planned: datetime | None) -> bool:
        return planned is None or planned < datetime.now().astimezone() + _AHEAD / 2

    def _too_soon(self, queue: QueueConfig) -> bool:
        return (
            queue.Info.CycleEnabled
            and _loops_from_finish(queue)
            and self._mine(queue)
            and self._soon(queue.Cycle.NextRunAt)
        )

    async def edited(self, queue: QueueConfig, event: FieldChangeEvent) -> None:
        """循环的设置变了；一次保存改了几样的，通知到第一样时别的也都是新的了。"""
        key = str(queue.uid)
        if event.field == "IntervalMinutes":
            self._spaced[key] = queue.Cycle.NextRunAtOverride
        elif event.field == "NextRunAtOverride" and (
            self._spaced.pop(key, None) == event.value
        ):
            self._respaced(queue, event.old_value)
        await self._keep_back(queue)

    def _respaced(self, queue: QueueConfig, before: object) -> None:
        """改间隔时页面把下次一起挪了，那不是用户指定的，跑完照样重新数。

        原来就是用户指定的还算用户的，除非挪到了眼前。
        """
        key, planned = str(queue.uid), queue.Cycle.NextRunAtOverride
        if planned in (None, before) or not _loops_from_finish(queue):
            return
        written = self._written.setdefault(key, set())
        if before is None or before in written or self._soon(planned):
            written.add(planned)

    async def _keep_back(self, queue: QueueConfig) -> None:
        """改了间隔、打开了循环，推算出来的下次可能已经过了；调用方已在事务里。

        定时器每秒看一次，要和改动一起写好，跑着的才不会马上再来一轮。
        """
        key = str(queue.uid)
        if not _loops_from_finish(queue) or not self._going(key):
            return
        if key not in self._holding:
            self._holding[key] = self._spawn(self._hold(key))
        if not self._too_soon(queue):
            return
        now, planned = datetime.now().astimezone(), queue.Cycle.NextRunAt
        running = any(
            uid in self._running or (uid != key and RunWait.claimed(uid))
            for uid in string_from(key)
        )
        # 只是自己在排队：取消、重置后重新数出来的下次照它的，过了点的才推，不让定时器另开
        if running or planned is None or planned <= now:
            await self._write(queue, now + _AHEAD)

    async def _hold(self, queue_id: str) -> None:
        """这一串还在跑就把下次往后推；后面的取消了、没开起来、被挪走了，也算跑完。"""
        while self._going(queue_id):
            queue = Config.QueueConfig.get(queue_id)
            if queue is not None and self._too_soon(queue):
                async with config_manager.transaction():
                    await self._keep_back(queue)
            await asyncio.sleep(_GLANCE)
        self._holding.pop(queue_id, None)
        await self._count_from(queue_id, datetime.now().astimezone())

    async def _count_from(self, queue_id: str, ended: datetime) -> None:
        async with config_manager.transaction():
            queue = Config.QueueConfig.get(queue_id)
            if queue is None or self._going(queue_id):
                return
            begun = queue_id in self._begun
            self._begun.discard(queue_id)
            if not begun and not self._soon(queue.Cycle.NextRunAt):
                return
            if _loops_from_finish(queue) and self._mine(queue):
                interval = timedelta(minutes=queue.Cycle.IntervalMinutes)
                self._written.pop(queue_id, None)
                await self._write(queue, ended + interval)

    async def _after(self, queue_id: str, ended: datetime) -> None:
        for uid, queue in list(Config.QueueConfig.items()):
            if (
                queue.Info.FollowQueueId != UUID(queue_id)
                or queue.Info.FollowMinutes == 0
                or queue.Info.PausedTriggers is not None
            ):
                continue
            planned = ended + timedelta(minutes=queue.Info.FollowMinutes)
            await Config.update_queue(
                str(uid),
                {
                    "Info": {"CycleEnabled": True},
                    "Cycle": {"NextRunAtOverride": planned.isoformat()},
                },
            )
            # 后面还有一条，隔着的这几分钟里不能先关机
            await postpone_power()

    async def _disarm(self, queue_id: str) -> None:
        queue = Config.QueueConfig.get(queue_id)
        # 前一条又跑完了一次，已经排上了下一次的不关
        if queue is None or queue.Cycle.NextRunAtOverride is not None:
            return
        await Config.update_queue(queue_id, {"Info": {"CycleEnabled": False}})


RunFollow = _RunFollow()


@QueueConfig.connect(phase="runtime", group="Info")
@QueueConfig.connect(phase="runtime", group="Cycle")
async def _edited(sender: object, event: FieldChangeEvent) -> None:
    """这里出错只是没跟着收拾，不能让用户存不进去。"""
    queue = event.node
    if not isinstance(queue, QueueConfig):
        return
    info = queue.Info
    try:
        async with config_manager.transaction(new_boundary=True):
            if info.PausedTriggers is not None and (
                info.TimeEnabled or info.CycleEnabled or info.StartUpMode != "Never"
            ):
                # 停用时三种触发都关着；哪一种又打开了，就不算停用了
                info.PausedTriggers = None
                await queue.commit()
            if event.field == "CycleEnabled" and not info.CycleEnabled:
                await RunWait.let_go(queue)
            await RunFollow.edited(queue, event)
    except Exception as error:
        logger.opt(exception=True).warning(f"没跟着改好循环：{error}")


@ConfigCollection[QueueConfig].connect(phase="runtime", kind="remove")
async def _removed(sender: object, event: CollectionChangeEvent) -> None:
    """接在它后面的不接了，替它们临时打开的循环也关上。"""
    async with config_manager.transaction():
        for queue in Config.QueueConfig.values():
            if queue.Info.FollowQueueId == event.uid:
                queue.Info.FollowQueueId = None
                queue.Info.CycleEnabled = False
                await queue.commit()


__all__ = ["RunFollow"]
