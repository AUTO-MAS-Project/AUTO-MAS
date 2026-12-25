"""环境变更期间的进程内准入与实时排空快照。"""

import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field, replace
from typing import Literal
from uuid import uuid4

from app.config import config_manager
from app.utils import get_logger

ChangePolicy = Literal["wait", "stop"]
ChangeSource = Literal["change", "legacy_plugin"]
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
    source: ChangeSource = "change"
    lease_id: str = field(default_factory=lambda: str(uuid4()))
    update_exit_prepared: bool = False
    lifecycle_committed: bool = False


class _ChangeGate:
    def __init__(self) -> None:
        self._instance_id = str(uuid4())
        self._active: ActiveChange | None = None
        self._stop_task: asyncio.Task[None] | None = None
        self._stop_error: str | None = None
        self._session_operations = 0
        self._plugin_operations = 0
        self._draining_sessions: asyncio.Task[None] | None = None
        self._quitting = False
        self.backup_in_progress = False

    @property
    def instance_id(self) -> str:
        return self._instance_id

    @property
    def active(self) -> ActiveChange | None:
        return self._active

    @property
    def accepting(self) -> bool:
        return self.active is None and not self._quitting

    def check_accepting(self) -> None:
        if not self.accepting:
            raise TaskAdmissionClosed()

    def begin_quit(self) -> None:
        from app.execution_session import sessions

        if self.backup_in_progress:
            raise ChangeConflict("backup_in_progress", "正在备份操作数据")
        self._quitting = True
        sessions.prepare_quit()
        config_manager.set_change_pending(True)

    def abort_quit(self) -> None:
        from app.execution_session import sessions

        self._quitting = False
        sessions.abort_quit()
        config_manager.set_change_pending(self.active is not None)

    @property
    def quit_work_drained(self) -> bool:
        return self._work_drained and self._draining_sessions is None

    @asynccontextmanager
    async def session_operation(self) -> AsyncIterator[None]:
        """独立诊断和手动预览不计入队列，排空时仍需等当前操作结束。"""
        from app.core import ShutdownCoordinator

        if ShutdownCoordinator.exit_reason is not None:
            raise TaskAdmissionClosed()
        self.check_accepting()
        self._session_operations += 1
        try:
            yield
        finally:
            self._session_operations -= 1

    async def wait_session_operations(self) -> None:
        """已受理的会话/系统操作结算后再继续退出或清理。"""
        while self._session_operations:
            await asyncio.sleep(0.02)

    @asynccontextmanager
    async def plugin_operation(self) -> AsyncIterator[None]:
        """登记插件正在执行的一轮真实业务；常驻循环和等待下一轮不计数。"""
        self.check_accepting()
        self._plugin_operations += 1
        try:
            yield
        finally:
            self._plugin_operations -= 1

    @property
    def _work_drained(self) -> bool:
        from app.core import TaskManager

        return (
            TaskManager.idle
            and not self._session_operations
            and not self._plugin_operations
            and not TaskManager.finishing_count
            and not config_manager.active_trigger_count
        )

    @property
    def is_drained(self) -> bool:
        return self._drained(close_sessions=True)

    def _drained(self, *, close_sessions: bool) -> bool:
        from app.execution_session import sessions

        if not self._work_drained or self._draining_sessions:
            return False
        if not sessions.active:
            return True
        if (
            close_sessions
            and self.active
            and not self._stop_error
            and not self._quitting
        ):
            self._draining_sessions = asyncio.create_task(
                self._close_sessions(self.active)
            )
        return False

    async def _close_sessions(self, change: ActiveChange) -> None:
        from app.execution_session import sessions

        try:
            if self.active is change:
                await sessions.shutdown()
        except Exception as exc:
            logger.exception("排空执行会话失败")
            if self.active is change:
                self._stop_error = str(exc)
        finally:
            self._draining_sessions = None

    def snapshot(self, *, close_sessions: bool = True) -> dict[str, object]:
        from app.core import MainTimer, ShutdownCoordinator, TaskManager

        active = self.active
        resume_from = MainTimer.timed_resume_from
        return {
            "instanceId": self.instance_id,
            "active": active is not None,
            "ownerId": active.owner_id if active else None,
            "leaseId": active.lease_id if active else None,
            "policy": active.policy if active else None,
            "isDrained": self._drained(close_sessions=close_sessions),
            "creatingCount": TaskManager.creating_count,
            "runningCount": TaskManager.running_count,
            "finishingCount": TaskManager.finishing_count,
            "activeTriggerCount": config_manager.active_trigger_count,
            "stoppingAll": TaskManager.stopping_all,
            "stopError": self._stop_error,
            "exitReason": ShutdownCoordinator.exit_reason,
            "timedResumeFrom": resume_from.isoformat()
            if resume_from is not None
            else None,
        }

    def _check_exit(self) -> None:
        from app.core import ShutdownCoordinator

        if (
            self._quitting
            or ShutdownCoordinator.exit_reason is not None
            or (self.active and self.active.update_exit_prepared)
        ):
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
        MainTimer.ensure_timed_cursor()
        self._active = ActiveChange(owner_id, "wait", source=source)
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
        from app.core import TaskManager

        self._check_exit()
        current = self._owned(owner_id, source)
        if current.lifecycle_committed:
            raise ChangeConflict("lifecycle_committed", "插件已开始拆卸，不能撤销封口")
        if self.backup_in_progress:
            raise ChangeConflict("backup_in_progress", "正在备份操作数据")
        # 重试先清除上次失败并取消登录等待，空闲或已在停止时也必须执行。
        self._stop_error = None
        config_manager.cancel_active_triggers()
        from app.execution_session import child_provider

        child_provider.cancel_prompt()
        if current.policy == "stop":
            # 此处只检查业务任务，执行会话收尾统一由排空查询发起。
            if TaskManager.stopping_all or self._work_drained:
                return current
        else:
            current = replace(current, policy="stop")
        task = TaskManager.begin_stop_all()
        self._active = current
        self._stop_task = task
        task.add_done_callback(self._stop_finished)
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

    @contextmanager
    def backup_window(self, owner_id: str) -> Iterator[None]:
        self._check_exit()
        self._owned(owner_id, "change")
        if (
            self.backup_in_progress
            or not self.is_drained
            or self._stop_error
            or self._stop_task is not None
        ):
            raise ChangeConflict("backup_not_drained", "尚未完成排空或备份正在进行")
        self.backup_in_progress = True
        try:
            yield
        finally:
            self.backup_in_progress = False

    def check_update_exit(self, lease_id: str) -> None:
        """同名操作重新封口也会更换租约；校验后立即锁存退出原因。"""
        self._check_exit()
        current = self.active
        if (
            current is None
            or current.lease_id != lease_id
            or current.source != "change"
        ):
            raise ChangeConflict("change_in_progress", "本轮升级的封口已失效")
        if self._stop_task is not None or self._stop_error is not None:
            raise ChangeConflict("change_not_drained", "停止在途任务尚未成功")

    def prepare_update_exit(self, lease_id: str) -> None:
        """只预留已排空租约的退出原因；启动 teardown 的仍是 Runtime 的 /close。"""
        self.check_update_exit(lease_id)
        if not self.is_drained:
            raise ChangeConflict("change_not_drained", "仍有任务正在执行或收尾")
        assert self.active is not None
        self._active = replace(self.active, update_exit_prepared=True)

    def commit_lifecycle(self, owner_id: str, lease_id: str) -> None:
        """一旦授权执行，当前实例只能受控退出，禁止恢复接单。"""
        current = self._owned(owner_id, "change")
        if current.lease_id != lease_id:
            raise ChangeConflict("change_in_progress", "变更租约已变化")
        self._active = replace(current, lifecycle_committed=True)

    async def abort_online(self, owner_id: str, lease_id: str | None) -> None:
        """先等已经发出的停止和会话关闭请求收尾，不能带着旧关闭请求重新接单。"""
        self._check_exit()
        current = self._owned(owner_id, "change")
        if lease_id is not None and current.lease_id != lease_id:
            raise ChangeConflict("change_in_progress", "本轮升级的封口已失效")
        while pending := [
            task
            for task in (self._stop_task, self._draining_sessions)
            if task is not None and not task.done()
        ]:
            await asyncio.wait(pending)
            if self.active is not current:
                raise ChangeConflict("change_in_progress", "排空期间封口已变化")
        self.abort(owner_id, lease_id=current.lease_id)

    def abort(
        self,
        owner_id: str,
        *,
        source: ChangeSource = "change",
        lease_id: str | None = None,
    ) -> None:
        self._check_exit()
        current = self._owned(owner_id, source)
        if current.lifecycle_committed:
            raise ChangeConflict("lifecycle_committed", "插件已开始拆卸，不能撤销封口")
        if self.backup_in_progress:
            raise ChangeConflict("backup_in_progress", "正在备份操作数据")
        if lease_id is not None and current.lease_id != lease_id:
            raise ChangeConflict("change_in_progress", "环境变更资格已由新请求持有")
        self._active = None
        self._stop_task = None
        self._stop_error = None
        config_manager.set_change_pending(False)


ChangeGate = _ChangeGate()
