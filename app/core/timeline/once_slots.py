"""只跑一次的定时：照星期正常触发，跑完或者过了点没跑成，就把这个时间删掉。

在时间轴上单独建的一块、没有别的触发的，连队列一起删。

到点仍由定时器判断。这里隔一会儿看一眼：那天还在 7 天以后的先不给星期，进了 7 天内再填上；
跑过的不删，下周同一天会再跑一次。
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from app.config import config_manager
from app.core import Config
from app.core.timeline.run_wait import RunWait
from app.core.timer import TIMED_START_GRACE
from app.utils import get_logger

if TYPE_CHECKING:
    from app.models.config import QueueConfig, TimeSet

logger = get_logger("只跑一次的定时")

_CHECK_SECONDS = 60


def _is_over(queue: QueueConfig, slot: TimeSet, now: datetime) -> bool:
    if slot.Info.OnceDate is None:
        return False
    planned = datetime.combine(slot.Info.OnceDate, slot.Info.Time.time())
    ran = queue.Data.LastTimedStart.replace(tzinfo=None) >= planned
    # 晚一点到的定时器会补跑，过了补跑的时限才算没跑成
    return ran or now > planned + TIMED_START_GRACE


def _followers(uid: UUID) -> dict[UUID, QueueConfig]:
    """接在它后面的，连同接在那些后面的。"""
    found: dict[UUID, QueueConfig] = {}
    pending = [uid]
    while pending:
        ahead = pending.pop()
        for other, queue in Config.QueueConfig.items():
            if queue.Info.FollowQueueId == ahead and other not in found | {uid: None}:
                found[other] = queue
                pending.append(other)
    return found


def _only_this_run(queue: QueueConfig, followers: dict[UUID, QueueConfig]) -> bool:
    """在时间轴上建的，整串就一块、也没有别的触发：是为这一次排的，跑完就没用了。

    别处建的、好几块的多半是配好的队列，删了找不回来，只去掉时间，留成手动的。
    """
    info = queue.Info
    return (
        queue.Data.FromTimeline
        and not followers
        and len(queue.QueueItem) <= 1
        and not info.CycleEnabled
        and info.StartUpMode == "Never"
        and info.PausedTriggers is None
        and info.FollowQueueId is None
    )


async def settle_once_days(now: datetime | None = None) -> None:
    """定时器只认星期：那天还在 7 天以后的先不给星期，不然这周同一天就跑了。"""
    today = (now or datetime.now()).date()
    for uid, queue in list(Config.QueueConfig.items()):
        if not queue.time_editable:
            continue
        for key, slot in queue.TimeSet.items():
            if (once := slot.Info.OnceDate) is None or once < today:
                continue
            days = [once.strftime("%A")] if (once - today).days < 7 else []
            if slot.Info.Days != days:
                await Config.update_time_set(
                    str(uid), str(key), {"Info": {"Days": days}}
                )


async def tidy_once_slots(now: datetime | None = None) -> None:
    from app.core import TaskManager

    now = now or datetime.now()
    await settle_once_days(now)
    running = {run.target_id for run in TaskManager.task_handler.values()}

    def going(uid: UUID) -> bool:
        # 到了点还在等前一个跑完的，等它跑过再删
        return str(uid) in running or RunWait.claimed(str(uid))

    for uid, queue in list(Config.QueueConfig.items()):
        if uid not in Config.QueueConfig or not queue.time_editable or going(uid):
            continue
        over = [
            key for key, slot in queue.TimeSet.items() if _is_over(queue, slot, now)
        ]
        if not over:
            continue
        followers = _followers(uid)
        if any(going(key) or nxt.Info.CycleEnabled for key, nxt in followers.items()):
            continue
        async with config_manager.transaction():
            for key in over:
                await Config.del_time_set(str(uid), str(key))
            if queue.TimeSet:
                continue
            if _only_this_run(queue, followers):
                await Config.del_queue(str(uid))
            else:
                await Config.update_queue(str(uid), {"Info": {"TimeEnabled": False}})


class _OnceSlots:
    def __init__(self) -> None:
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        self._task = asyncio.create_task(self._loop())

    @staticmethod
    async def _loop() -> None:
        while True:
            try:
                await tidy_once_slots()
            except Exception as error:
                logger.opt(exception=True).warning(f"没删掉跑过的定时：{error}")
            await asyncio.sleep(_CHECK_SECONDS)


OnceSlots = _OnceSlots()


__all__ = ["OnceSlots", "settle_once_days", "tidy_once_slots"]
