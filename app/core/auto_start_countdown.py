"""自动队列倒计时。由每秒的调度扫描驱动，不阻塞其他队列或日历。"""

from dataclasses import dataclass
from datetime import datetime
from math import ceil
from time import monotonic
from typing import Literal
from uuid import uuid4

from app.core.ws import protocol
from app.models.schema import AutoStartCountdownItem, AutoStartCountdownSnapshot
from app.models.task import TaskTriggerReason

type Decision = Literal["run", "skip"]
type TimedSlot = tuple[str, datetime]
# 排期以启动模式、定时时段集合或下次循环时间标识，编辑排期后旧选择自动失效。
type TriggerKey = tuple[
    str, TaskTriggerReason, str | tuple[TimedSlot, ...] | datetime | None
]


@dataclass
class _Pending:
    item: AutoStartCountdownItem
    deadline: float
    decision: Decision | None = None


class AutoStartCountdowns:
    def __init__(self) -> None:
        self._pending: dict[TriggerKey, _Pending] = {}
        self._published = False

    def timed_batches(
        self, uid: str, due: list[TimedSlot], expired: set[TimedSlot]
    ) -> list[list[TimedSlot]]:
        """同次扫描补跑的时段仍合并；已有倒计时不能被下一分钟到期的时段重置。"""
        if not due:
            return []
        batches: list[list[TimedSlot]] = []
        for key, entry in list(self._pending.items()):
            owner, reason, schedule = key
            if (
                owner == uid
                and reason == TaskTriggerReason.TIMED
                and isinstance(schedule, tuple)
            ):
                matched = [slot for slot in due if slot in schedule]
                if matched:
                    # 仅自然过期时沿用原截止时间；改期则重新倒计时。
                    # 已受理的跳过仍只消费原批次剩余时段，不包含新到期的时段。
                    remaining = tuple(matched)
                    if remaining != schedule and (
                        entry.decision == "skip"
                        or set(schedule) - set(matched) <= expired
                    ):
                        self._pending[owner, reason, remaining] = self._pending.pop(key)
                    batches.append(matched)
                    due = [slot for slot in due if slot not in schedule]
        if due:
            batches.append(due)
        return batches

    def timed_slot_duration(self, uid: str, slot: TimedSlot) -> int:
        """只返回该时段已启动的倒计时秒数，后续设置变更不影响本轮。"""
        for (owner, reason, schedule), entry in self._pending.items():
            if (
                owner == uid
                and reason == TaskTriggerReason.TIMED
                and isinstance(schedule, tuple)
                and slot in schedule
            ):
                return entry.item.duration
        return 0

    def decide(self, token: str, action: Decision) -> bool:
        # 只受理本次尚未到期的第一次点击，重连前的旧弹窗不得操作下一轮。
        for entry in self._pending.values():
            if (
                entry.item.token == token
                and entry.decision is None
                and monotonic() < entry.deadline
            ):
                entry.decision = action
                return True
        return False

    def check(self, key: TriggerKey, name: str, seconds: int) -> Decision | None:
        entry = self._pending.get(key)
        now = monotonic()
        if entry is not None:
            entry.item.name = name
            if entry.decision is None and now < entry.deadline:
                return None
            del self._pending[key]
            return entry.decision or "run"
        if not seconds:
            return "run"
        self._pending[key] = _Pending(
            deadline=now + seconds,
            item=AutoStartCountdownItem(
                token=uuid4().hex,
                name=name,
                trigger=key[1],
                remaining=seconds,
                duration=seconds,
            ),
        )
        return None

    def snapshot(self) -> AutoStartCountdownSnapshot:
        now = monotonic()
        return AutoStartCountdownSnapshot(
            items=[
                entry.item.model_copy(update={"remaining": ceil(entry.deadline - now)})
                for entry in self._pending.values()
                if entry.decision is None and entry.deadline > now
            ]
        )

    async def pause(self) -> None:
        # 暂停接单不代表排期失效。撤下弹窗，仅保留已受理的跳过，恢复扫描时按原排期核对。
        await self.publish(
            {key for key, entry in self._pending.items() if entry.decision == "skip"}
        )

    async def publish(self, waiting: set[TriggerKey]) -> None:
        # 本轮不再到期（禁用、删除或改期）的入口直接失效。
        for key in self._pending.keys() - waiting:
            del self._pending[key]
        snapshot = self.snapshot()
        if not snapshot.items and not self._published:
            return
        from app.core import Publisher

        self._published = bool(snapshot.items)
        await Publisher.send(protocol.ID_MAIN, protocol.AUTO_START_COUNTDOWN, snapshot)
