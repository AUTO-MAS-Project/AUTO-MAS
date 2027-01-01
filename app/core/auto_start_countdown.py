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
    scan_from: datetime | None = None
    decision: Decision | None = None
    suspended: bool = False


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
                    # 未改期的时段保留原截止时间和已受理的选择，不能因同批其他
                    # 时段过期或改期重复等待。用户改期时仅废弃旧弹窗的操作令牌。
                    remaining = tuple(matched)
                    if remaining != schedule:
                        if set(schedule).difference(remaining, expired):
                            entry.item.token = uuid4().hex
                        self._pending[owner, reason, remaining] = self._pending.pop(key)
                    batches.append(matched)
                    due = [slot for slot in due if slot not in schedule]
        if due:
            batches.append(due)
        return batches

    def timed_slots(
        self, uid: str, time_set_id: str
    ) -> dict[datetime, tuple[int, datetime]]:
        """仅复核该队列该时段已命中的计划，保留本轮倒计时长度和最初扫描起点。"""
        slots = {}
        for (owner, reason, schedule), entry in self._pending.items():
            if (
                owner == uid
                and reason == TaskTriggerReason.TIMED
                and isinstance(schedule, tuple)
                and entry.scan_from is not None
            ):
                for slot_id, planned in schedule:
                    if slot_id == time_set_id:
                        slots[planned] = (entry.item.duration, entry.scan_from)
        return slots

    def decide(self, token: str, action: Decision) -> bool:
        # 只受理本次尚未到期的第一次点击，重连前的旧弹窗不得操作下一轮。
        for entry in self._pending.values():
            if (
                entry.item.token == token
                and not entry.suspended
                and entry.decision is None
                and monotonic() < entry.deadline
            ):
                entry.decision = action
                return True
        return False

    def check(
        self,
        key: TriggerKey,
        name: str,
        seconds: int,
        *,
        scan_from: datetime | None = None,
    ) -> Decision | None:
        entry = self._pending.get(key)
        now = monotonic()
        if entry is not None:
            entry.item.name = name
            if entry.decision is None and now < entry.deadline:
                if entry.suspended:
                    # 只有重新命中原排期才恢复展示，暂停前的弹窗不能再操作它。
                    entry.item.token = uuid4().hex
                    entry.suspended = False
                return None
            if key[1] == TaskTriggerReason.CYCLE and entry.decision != "skip":
                # 已到期或已选择立即运行。由本次扫描结束时的 publish 清除已受理的轮次。
                entry.decision = "run"
                return "run"
            del self._pending[key]
            return entry.decision or "run"
        if not seconds:
            return "run"
        self._pending[key] = _Pending(
            deadline=now + seconds,
            scan_from=scan_from,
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
                if not entry.suspended
                and entry.decision is None
                and entry.deadline > now
            ]
        )

    async def pause(self) -> None:
        # 游标已越过命中的定时时段。暂停只撤下弹窗，保留原截止和补跑起点，
        # 恢复后仍由正常扫描剔除禁用、改期或超出宽限的时段。
        waiting: set[TriggerKey] = set()
        for key, entry in self._pending.items():
            if entry.decision == "skip":
                waiting.add(key)
            elif key[1] == TaskTriggerReason.TIMED and entry.decision is None:
                entry.suspended = True
                waiting.add(key)
        await self.publish(waiting)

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
