"""环境变更期间的进程内准入与实时排空快照。"""

import asyncio
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Literal, TypeVar
from uuid import uuid4

from app.config import config_manager
from app.utils import get_logger

ChangePolicy = Literal["wait", "stop"]
ChangeSource = Literal["change", "legacy_plugin", "legacy_restart"]
_T = TypeVar("_T")
logger = get_logger("环境变更")


class TaskAdmissionClosed(RuntimeError):
    def __init__(
        self,
        reason: Literal["environment_change_pending"] = "environment_change_pending",
        message: str = "后端正在准备重启或其他环境变更，暂不接受新任务，请稍后重试。",
    ) -> None:
        self.reason = reason
        super().__init__(message)


class ChangeConflict(RuntimeError):
    def __init__(self, reason: str, message: str) -> None:
        self.reason = reason
        super().__init__(message)


@dataclass(frozen=True)
class ActiveChange:
    owner_id: str
    policy: ChangePolicy
    sealed_at: datetime = field(default_factory=lambda: datetime.now().astimezone())
    source: ChangeSource = "change"
    lease_id: str = field(default_factory=lambda: str(uuid4()))


class _ManualCommunitySignScope:
    """隔离手动社区签到的可取消网络阶段与必须完成的落盘阶段。"""

    def __init__(self, gate: "_ChangeGate") -> None:
        self._gate = gate
        self._cancelled_by_change = False

    @property
    def cancelled_by_change(self) -> bool:
        return self._cancelled_by_change

    async def run_cancellable(self, awaitable: Awaitable[_T]) -> _T:
        task = asyncio.ensure_future(awaitable)
        if self._gate.active is not None and self._gate.active.policy == "stop":
            self._cancelled_by_change = True
            task.cancel()
        else:
            self._gate._manual_community_sign_tasks[task] = self
        try:
            return await task
        finally:
            self._gate._manual_community_sign_tasks.pop(task, None)


class _ChangeGate:
    def __init__(self) -> None:
        self._instance_id = str(uuid4())
        self._active: ActiveChange | None = None
        self._manual_community_sign_count = 0
        self._manual_community_sign_tasks: dict[
            asyncio.Task[object], _ManualCommunitySignScope
        ] = {}
        self._stop_task: asyncio.Task[None] | None = None
        self._stop_error: str | None = None

    @property
    def instance_id(self) -> str:
        return self._instance_id

    @property
    def active(self) -> ActiveChange | None:
        return self._active

    def check_accepting(self) -> None:
        if self.active is not None:
            raise TaskAdmissionClosed()

    @asynccontextmanager
    async def manual_community_sign(self) -> AsyncIterator[_ManualCommunitySignScope]:
        self.check_accepting()
        scope = _ManualCommunitySignScope(self)
        self._manual_community_sign_count += 1
        try:
            yield scope
        finally:
            self._manual_community_sign_count -= 1

    @property
    def active_community_sign_count(self) -> int:
        from app.core import MainTimer

        return self._manual_community_sign_count + int(MainTimer.community_sign_active)

    @property
    def is_drained(self) -> bool:
        from app.core import TaskManager

        return (
            TaskManager.idle
            and not TaskManager.finishing_count
            and not config_manager.active_trigger_count
            and not self.active_community_sign_count
        )

    def snapshot(self) -> dict[str, object]:
        from app.core import MainTimer, ShutdownCoordinator, TaskManager

        active = self.active
        resume_from = MainTimer.timed_resume_from or (
            active.sealed_at if active is not None else None
        )
        return {
            "instanceId": self.instance_id,
            "active": active is not None,
            "ownerId": active.owner_id if active else None,
            "policy": active.policy if active else None,
            "isDrained": self.is_drained,
            "creatingCount": TaskManager.creating_count,
            "runningCount": TaskManager.running_count,
            "finishingCount": TaskManager.finishing_count,
            "activeTriggerCount": config_manager.active_trigger_count,
            "activeCommunitySignCount": self.active_community_sign_count,
            "stoppingAll": TaskManager.stopping_all,
            "stopError": self._stop_error,
            "exitReason": ShutdownCoordinator.exit_reason,
            "timedResumeFrom": resume_from.isoformat()
            if resume_from is not None
            else None,
        }

    @staticmethod
    def _check_exit() -> None:
        from app.core import ShutdownCoordinator

        if ShutdownCoordinator.exit_reason is not None:
            raise ChangeConflict("exit_pending", "后端已开始退出")

    def _owned(self, owner_id: str, source: ChangeSource) -> ActiveChange:
        if self.active is None or (self.active.owner_id, self.active.source) != (
            owner_id,
            source,
        ):
            raise ChangeConflict("change_in_progress", "当前请求未持有环境变更资格")
        return self.active

    def begin(
        self,
        owner_id: str,
        policy: ChangePolicy,
        *,
        require_idle: bool = False,
        source: ChangeSource = "change",
    ) -> ActiveChange | Literal[False]:
        from app.core import MainTimer, Power

        self._check_exit()
        if Power.power_task is not None:
            raise ChangeConflict("power_countdown_active", "电源倒计时已开始")
        current = self._owned(owner_id, source) if self.active is not None else None
        if require_idle and not self.is_drained:
            return False
        if current is not None:
            if current.policy == policy:
                return current
            if current.policy == "wait" and policy == "stop":
                return self.upgrade_to_stop(owner_id, source=source)
            raise ChangeConflict(
                "policy_downgrade", "已进入停止排空，不能降级为等待排空"
            )

        # 与 L1 受理及 trigger 登记共用事件循环，检查到安装封口之间没有 await。
        from app.core.timer import _local_now

        self._active = ActiveChange(
            owner_id, "wait", sealed_at=_local_now(), source=source
        )
        MainTimer.remember_change_seal(self._active.sealed_at)
        config_manager.set_change_pending(True)
        Power.clear_pending_signal()
        return (
            self.upgrade_to_stop(owner_id, source=source)
            if policy == "stop"
            else self._active
        )

    def upgrade_to_stop(
        self, owner_id: str, *, source: ChangeSource = "change"
    ) -> ActiveChange:
        from app.core import MainTimer, TaskManager

        self._check_exit()
        current = self._owned(owner_id, source)
        if current.policy == "stop":
            if TaskManager.stopping_all or self.is_drained:
                return current
        else:
            current = replace(current, policy="stop")
        task = TaskManager.begin_stop_all()
        self._active = current
        self._stop_task = task
        self._stop_error = None
        task.add_done_callback(self._stop_finished)
        config_manager.cancel_active_triggers()
        MainTimer.cancel_community_sign()
        for sign_task, scope in list(self._manual_community_sign_tasks.items()):
            scope._cancelled_by_change = True
            if not sign_task.done() and not sign_task.cancelling():
                sign_task.cancel()
        return current

    def _stop_finished(self, task: asyncio.Task[None]) -> None:
        error = None if task.cancelled() else task.exception()
        if error is not None:
            logger.opt(exception=error).error("变更前停止任务失败")
        if self._stop_task is task:
            self._stop_task = None
            if task.cancelled():
                self._stop_error = "停止任务已取消"
            elif error is not None:
                self._stop_error = str(error) or type(error).__name__

    def abort(
        self,
        owner_id: str,
        *,
        source: ChangeSource = "change",
        lease_id: str | None = None,
    ) -> None:
        self._check_exit()
        current = self._owned(owner_id, source)
        if lease_id is not None and current.lease_id != lease_id:
            raise ChangeConflict("change_in_progress", "环境变更资格已由新请求持有")
        self._active = None
        self._stop_task = None
        self._stop_error = None
        config_manager.set_change_pending(False)


ChangeGate = _ChangeGate()
