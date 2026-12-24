"""跑完以后隔几分钟再跑。

只改循环队列自己的「下次运行时间」，到点照旧由定时器受理，不碰受理和执行：

- 间隔从跑完算起的循环：跑着的时候把下次往后推，跑完再写成「现在 + 间隔」。
- 接在别的队列后面的：平时循环关着，前一条跑完时打开并写上「现在 + 几分钟」，
  自己一开跑就再关上；紧接着的（0 分钟）不等定时器，直接排进 `run_wait`。
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID

from app.config import config_manager
from app.core import Config
from app.core.run_wait import RunWait, glued_after, head_of, postpone_power
from app.models.task import TaskTriggerReason
from app.utils import get_logger

if TYPE_CHECKING:
    from app.models.config import QueueConfig

logger = get_logger("跑完后再跑")

# 跑着的时候下次至少在这么久以后；软件中途没了，重新打开时最多晚这么久接上
_AHEAD = timedelta(minutes=10)


def _loops_from_finish(queue: QueueConfig) -> bool:
    return queue.Info.CycleEnabled and queue.Cycle.IntervalAnchor == "finish"


class _RunFollow:
    def __init__(self) -> None:
        self._work: set[asyncio.Task[None]] = set()
        # 正在跑几个、推着下次的那个循环
        self._running: dict[str, int] = {}
        self._holding: dict[str, asyncio.Task[None]] = {}
        # 这里写进去的下次；和现在的不一样，就是用户自己改过，不覆盖
        self._written: dict[str, datetime] = {}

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
        if queue.Info.FollowQueueId is not None:
            if trigger == TaskTriggerReason.CYCLE:
                self._spawn(self._disarm(queue_id))
        elif _loops_from_finish(queue) and queue_id not in self._holding:
            if (planned := queue.Cycle.NextRunAtOverride) is not None:
                # 重开软件后不知道这个下次是谁写的，当成上回自己写的
                self._written.setdefault(queue_id, planned)
            self._holding[queue_id] = self._spawn(self._hold(queue_id))

    def finish(self, queue_id: str, *, cancelled: bool) -> None:
        left = self._running.get(queue_id, 1) - 1
        if left > 0:
            self._running[queue_id] = left
        else:
            self._running.pop(queue_id, None)
        # 后面还紧接着别的，就等整串跑完再数间隔，在那以前一直把下次往后推
        going_on = not cancelled and bool(glued_after(queue_id))
        head = head_of(queue_id)
        if not going_on and head not in self._running:
            if holding := self._holding.pop(head, None):
                holding.cancel()
        if not cancelled:
            RunWait.follow(queue_id)
        ended = datetime.now().astimezone()
        if not going_on:
            self._spawn(self._count_from(head, ended))
        if not cancelled:
            self._spawn(self._after(queue_id, ended))

    async def _write(self, queue: QueueConfig, planned: datetime) -> None:
        """调用方已在事务里；用户自己改过的下次不动。"""
        key = str(queue.uid)
        current = queue.Cycle.NextRunAtOverride
        if current is not None and current != self._written.get(key):
            return
        queue.Cycle.NextRunAtOverride = planned
        await queue.commit()
        self._written[key] = queue.Cycle.NextRunAtOverride or planned

    async def _hold(self, queue_id: str) -> None:
        while True:
            async with config_manager.transaction():
                queue = Config.QueueConfig.get(queue_id)
                if queue is None or not _loops_from_finish(queue):
                    return
                now = datetime.now().astimezone()
                planned = queue.Cycle.NextRunAt
                if planned is None or planned < now + _AHEAD:
                    await self._write(queue, now + _AHEAD)
            await asyncio.sleep(_AHEAD.total_seconds() / 2)

    async def _count_from(self, queue_id: str, ended: datetime) -> None:
        async with config_manager.transaction():
            queue = Config.QueueConfig.get(queue_id)
            if queue is None or queue_id in self._running:
                return
            if _loops_from_finish(queue):
                interval = timedelta(minutes=queue.Cycle.IntervalMinutes)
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


__all__ = ["RunFollow"]
