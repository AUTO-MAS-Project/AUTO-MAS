"""环境变更期间的进程内准入与实时排空快照。"""

import asyncio
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal
from uuid import uuid4

from app.config import config_manager
from app.utils import get_logger

ChangePolicy = Literal["wait", "stop"]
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


class _ChangeGate:
    def __init__(self) -> None:
        self._instance_id = str(uuid4())
        self._active: ActiveChange | None = None

    @property
    def instance_id(self) -> str:
        return self._instance_id

    @property
    def active(self) -> ActiveChange | None:
        return self._active

    def check_accepting(self) -> None:
        if self.active is not None:
            raise TaskAdmissionClosed()

    @property
    def is_drained(self) -> bool:
        from app.core import TaskManager

        return (
            TaskManager.idle
            and not TaskManager.finishing_count
            and not config_manager.active_trigger_count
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
            "stoppingAll": TaskManager.stopping_all,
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

    def _owned(self, owner_id: str) -> ActiveChange:
        if self.active is None or self.active.owner_id != owner_id:
            raise ChangeConflict("change_in_progress", "当前请求未持有环境变更资格")
        return self.active

    def begin(
        self, owner_id: str, policy: ChangePolicy, *, require_idle: bool = False
    ) -> ActiveChange | Literal[False]:
        from app.core import Power

        self._check_exit()
        if Power.power_task is not None:
            raise ChangeConflict("power_countdown_active", "电源倒计时已开始")
        if self.active is not None:
            return self._owned(owner_id)
        if require_idle and not self.is_drained:
            return False

        # 与 L1 受理及 trigger 登记共用事件循环，检查到安装封口之间没有 await。
        from app.core.timer import _local_now

        self._active = ActiveChange(owner_id, "wait", sealed_at=_local_now())
        config_manager.set_change_pending(True)
        Power.clear_pending_signal()
        return self.upgrade_to_stop(owner_id) if policy == "stop" else self._active

    def upgrade_to_stop(self, owner_id: str) -> ActiveChange:
        from app.core import TaskManager

        current = self._owned(owner_id)
        if current.policy == "stop":
            return current
        self._active = ActiveChange(owner_id, "stop", sealed_at=current.sealed_at)
        TaskManager.begin_stop_all().add_done_callback(self._stop_finished)
        config_manager.cancel_active_triggers()
        return self._active

    @staticmethod
    def _stop_finished(task: asyncio.Task[None]) -> None:
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.opt(exception=error).error("变更前停止任务失败")

    def abort(self, owner_id: str) -> None:
        self._check_exit()
        self._owned(owner_id)
        self._active = None
        config_manager.set_change_pending(False)


ChangeGate = _ChangeGate()
