#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2024-2025 DLmaster361
#   Copyright © 2025 MoeSnowyFox
#   Copyright © 2025-2026 AUTO-MAS Team

#   This file is part of AUTO-MAS.

#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of
#   the License, or (at your option) any later version.

#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty
#   of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See
#   the GNU Affero General Public License for more details.

#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.

#   Contact: DLmaster_361@163.com


import asyncio
from contextlib import suppress
from dataclasses import dataclass
from typing import Awaitable, Callable, Literal, Optional
from uuid import uuid4

from app.core.change_drain import ActiveChange, ChangeConflict, ChangeGate
from app.core.local_control_auth import control_enabled
from app.execution_session.errors import SessionUnavailable
from app.execution_session.lifecycle_log import (
    LifecycleTrace,
    lifecycle_event,
    start_lifecycle_logging,
    use_lifecycle_trace,
)
from app.utils import get_logger, is_supervised

logger = get_logger("生命周期")

ExitReason = Literal["normal", "restart", "update_restart"]
Teardown = Callable[[], Awaitable[None]]
_PREPARE_TIMEOUT = 90
_HANDOFF_TIMEOUT = 120
_CLAIM_TIMEOUT = 60


@dataclass(frozen=True)
class PreparedQuit:
    reason: ExitReason
    instance_id: str
    preparation_id: str
    backend_initiated: bool = False
    logoff_sessions: bool = False
    keep_sessions: bool = False

    def matches(
        self, reason: ExitReason, instance_id: str, preparation_id: str
    ) -> bool:
        return (self.reason, self.instance_id, self.preparation_id) == (
            reason,
            instance_id,
            preparation_id,
        )


class _ShutdownCoordinator:
    """后端关闭协调器。

    完整的非 WS teardown（停止任务、定时器、遥测等）只执行一次，
    供 `/close` 关闭流程与 uvicorn lifespan 收尾共用：
    - `/close` 先跑完整 teardown，成功后才向前端发 backend.shutdown.ready，
      再置 `should_exit`，避免前端在清理途中触发强制关闭。
    - lifespan yield 后再次调用（幂等），覆盖 taskkill 等未经 `/close` 的退出路径。
    """

    def __init__(self) -> None:
        start_lifecycle_logging()
        self._teardown: Optional[Teardown] = None
        self._lock = asyncio.Lock()
        self._done = False
        self._exit_task: asyncio.Task[None] | None = None
        self._exit_reason: ExitReason | None = None
        self._prepare_task: asyncio.Task[PreparedQuit] | None = None
        self._preparing: tuple[ExitReason, bool, bool, bool] | None = None
        self._prepared: PreparedQuit | None = None
        self._quit_trace: LifecycleTrace | None = None
        self._handoff_deadline: asyncio.TimerHandle | None = None
        self._owner_intent: PreparedQuit | None = None
        self._owner_claimed = False
        self._owner_notice: asyncio.Task[None] | None = None

    @property
    def exit_reason(self) -> ExitReason | None:
        return self._exit_reason

    @property
    def owner_handoff(self) -> bool:
        return is_supervised() and control_enabled()

    async def prepare_quit(
        self,
        reason: ExitReason,
        *,
        keep_power: bool = False,
        backend_initiated: bool = False,
        logoff_sessions: bool = False,
        keep_sessions: bool = False,
    ) -> PreparedQuit:
        """HTTP/WS 仍可用时先封口、排空，验证分身收尾，再交还监督器。"""
        if logoff_sessions and keep_sessions:
            raise ValueError("logoff_sessions and keep_sessions are mutually exclusive")
        self._expire_prepared()
        if self._exit_reason is not None:
            raise ChangeConflict("exit_pending", "后端已开始退出")
        if self._exit_task is not None and not self._exit_task.done():
            raise ChangeConflict("close_in_progress", "后端正在清理")
        if self._prepared is not None:
            if (reason, backend_initiated, logoff_sessions, keep_sessions) != (
                self._prepared.reason,
                self._prepared.backend_initiated,
                self._prepared.logoff_sessions,
                self._prepared.keep_sessions,
            ):
                raise ChangeConflict("quit_conflict", "正在准备另一种退出操作")
            return self._prepared
        if self._prepare_task is not None:
            if (
                reason,
                backend_initiated,
                logoff_sessions,
                keep_sessions,
            ) != self._preparing:
                raise ChangeConflict("quit_conflict", "正在准备另一种退出操作")
            return await asyncio.shield(self._prepare_task)
        if reason == "update_restart":
            if ChangeGate.active is None:
                raise ChangeConflict("change_not_sealed", "尚未封口环境变更")
            if not ChangeGate.is_drained:
                raise ChangeConflict("change_not_drained", "环境变更尚未排空")

        ChangeGate.begin_quit()
        self._preparing = (reason, backend_initiated, logoff_sessions, keep_sessions)
        self._prepare_task = asyncio.create_task(
            self._prepare(
                reason,
                keep_power=keep_power,
                backend_initiated=backend_initiated,
                logoff_sessions=logoff_sessions,
                keep_sessions=keep_sessions,
            ),
            name="application-prepare-quit",
        )
        task = self._prepare_task
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if keep_power and not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
                if self._prepare_task is task:
                    # 可能在协程首次运行前就取消，届时 _prepare 的 finally 不会执行。
                    self._prepare_task = None
                    self._preparing = None
                    ChangeGate.abort_quit()
            raise

    async def _prepare(
        self,
        reason: ExitReason,
        *,
        keep_power: bool,
        backend_initiated: bool,
        logoff_sessions: bool,
        keep_sessions: bool,
    ) -> PreparedQuit:
        from app.config import config_manager
        from app.core import Power, TaskManager
        from app.execution_session import child_provider, sessions

        trace = LifecycleTrace("application_exit")
        trace.emit(
            "quit_prepare_start",
            reason=reason,
            backendInitiated=backend_initiated,
            keepPower=keep_power,
        )
        phase = "cancel_triggers"
        try:
            async with asyncio.timeout(_PREPARE_TIMEOUT):
                Power.clear_pending_signal()
                config_manager.cancel_active_triggers()
                child_provider.cancel_prompt()
                # 发出关机/退出意图的倒计时本身不能被这一轮停止流程回等。
                phase = "stop_tasks"
                await asyncio.shield(TaskManager.begin_stop_all(keep_power=keep_power))
                phase = "drain_changes"
                while not ChangeGate.quit_work_drained:
                    await asyncio.sleep(0.05)
                phase = "close_sessions"
                trace.emit("quit_work_drained")
                with use_lifecycle_trace(trace):
                    if logoff_sessions:
                        await sessions.shutdown(mode="logoff")
                    elif keep_sessions:
                        await sessions.shutdown(mode="disconnect")
                    else:
                        await sessions.shutdown()
        except BaseException as error:
            ChangeGate.abort_quit()
            trace.emit(
                "quit_prepare_failed",
                phase=phase,
                outcome="timeout"
                if isinstance(error, TimeoutError)
                else "session_close_unverified"
                if isinstance(error, SessionUnavailable)
                else "cancelled"
                if isinstance(error, asyncio.CancelledError)
                else "error",
            )
            if isinstance(error, TimeoutError):
                raise ChangeConflict("quit_timeout", "等待退出前收尾超时") from error
            if isinstance(error, SessionUnavailable):
                logger.warning("退出前未能核实执行会话收尾：{}", str(error))
                raise ChangeConflict(
                    "session_close_unverified", "未能确认桌面分身完成收尾"
                ) from error
            if isinstance(error, Exception):
                logger.exception("退出准备失败")
                raise ChangeConflict("quit_failed", "退出前收尾失败") from error
            raise
        finally:
            self._prepare_task = None
            self._preparing = None

        prepared = PreparedQuit(
            reason,
            ChangeGate.instance_id,
            uuid4().hex,
            backend_initiated,
            logoff_sessions,
            keep_sessions,
        )
        self._prepared = prepared
        self._quit_trace = trace
        self._arm_deadline(prepared, _HANDOFF_TIMEOUT)
        trace.emit("quit_prepared")
        return prepared

    def _arm_deadline(self, prepared: PreparedQuit, seconds: float) -> None:
        if self._handoff_deadline is not None:
            self._handoff_deadline.cancel()
        self._handoff_deadline = asyncio.get_running_loop().call_later(
            seconds,
            self.abort_quit,
            prepared.reason,
            prepared.instance_id,
            prepared.preparation_id,
        )

    def _expire_prepared(self) -> None:
        prepared, deadline = self._prepared, self._handoff_deadline
        if (
            prepared is not None
            and deadline is not None
            and deadline.when() <= asyncio.get_running_loop().time()
        ):
            self.abort_quit(
                prepared.reason, prepared.instance_id, prepared.preparation_id
            )

    def abort_quit(
        self, reason: ExitReason, instance_id: str, preparation_id: str
    ) -> bool:
        prepared = self._prepared
        if (
            self._exit_reason is not None
            or prepared is None
            or not prepared.matches(reason, instance_id, preparation_id)
        ):
            return False
        if self._quit_trace:
            self._quit_trace.emit("quit_preparation_aborted")
        self._clear_prepared()
        ChangeGate.abort_quit()
        return True

    def _clear_prepared(self) -> None:
        if self._handoff_deadline is not None:
            self._handoff_deadline.cancel()
            self._handoff_deadline = None
        self._prepared = None
        self._quit_trace = None
        self._owner_intent = None
        self._owner_claimed = False
        if self._owner_notice is not None:
            self._owner_notice.cancel()
            self._owner_notice = None

    def check_prepared(self, prepared: PreparedQuit) -> None:
        self._expire_prepared()
        if prepared != self._prepared:
            raise ChangeConflict("quit_not_prepared", "退出准备已经失效")

    def pending_owner_quit(self) -> PreparedQuit | None:
        self._expire_prepared()
        return self._owner_intent if self.owner_handoff else None

    def claim_owner_quit(
        self, reason: ExitReason, instance_id: str, preparation_id: str
    ) -> bool:
        prepared = self.pending_owner_quit()
        if prepared is None or not prepared.matches(
            reason, instance_id, preparation_id
        ):
            return False
        if not self._owner_claimed:
            self._owner_claimed = True
            if self._quit_trace:
                self._quit_trace.emit("quit_claimed")
            # 确认一次，允许监督器完成原有停止协议；同一回执重试不延长等待。
            self._arm_deadline(prepared, _CLAIM_TIMEOUT)
        return True

    async def finish_prepared_exit(self, prepared: PreparedQuit) -> None:
        self.check_prepared(prepared)
        if self.owner_handoff:
            if not prepared.backend_initiated or prepared.reason == "update_restart":
                raise ChangeConflict("quit_not_prepared", "未确认后端发起的退出意图")
            # 主进程独立领取已核对的退出；渲染端通知仅作展示，不承担交接。
            if self._owner_intent is not None:
                return
            self._owner_intent = prepared
            if self._quit_trace:
                self._quit_trace.emit("quit_handoff_available")
            # 展示连接不能让原倒计时占用继续存在，也不能撤回已交给主进程的意图。
            self._owner_notice = asyncio.create_task(
                self._send_owner_notice(prepared.reason), name="application-quit-notice"
            )
        else:
            self._commit_prepared(prepared, notify_frontend=True)

    async def _send_owner_notice(self, reason: ExitReason) -> None:
        try:
            await self._notify_frontend(reason)
        except Exception:
            logger.warning("退出展示通知未送达，等待主进程领取退出意图")

    def _commit_prepared(
        self, prepared: PreparedQuit, *, notify_frontend: bool
    ) -> bool:
        if self._exit_reason is None:
            self.check_prepared(prepared)
        trace = self._quit_trace
        if trace is not None:
            with use_lifecycle_trace(trace):
                accepted = self._schedule_exit(
                    prepared.reason, notify_frontend=notify_frontend
                )
            trace.emit("quit_commit", accepted=accepted)
        else:
            accepted = self._schedule_exit(
                prepared.reason, notify_frontend=notify_frontend
            )
        if accepted:
            self._clear_prepared()
        return accepted

    async def _standalone_exit(
        self, reason: ExitReason, *, notify_frontend: bool
    ) -> bool:
        from app.core import Power

        if self._exit_reason is not None:
            return self._schedule_exit(reason, notify_frontend=notify_frontend)
        prepared = await self.prepare_quit(
            reason, keep_power=asyncio.current_task() is Power.power_task
        )
        return self._commit_prepared(prepared, notify_frontend=notify_frontend)

    async def request_exit(
        self, *, restart: bool = False, reason: ExitReason | None = None
    ) -> bool:
        """独立后端先验证分身收尾，再通知前端并退出。"""
        if self.owner_handoff:
            raise ChangeConflict("quit_not_prepared", "退出需要先交还桌面监督器")
        return await self._standalone_exit(
            reason or ("restart" if restart else "normal"), notify_frontend=True
        )

    async def request_close(
        self,
        reason: ExitReason,
        *,
        preserve_backend: bool,
        runtime_loopback: bool = False,
    ) -> bool:
        """前端或监督器已请求关闭；留驻开发后端只清理当前业务。"""
        if self.owner_handoff:
            if not runtime_loopback:
                raise ChangeConflict("quit_owner_required", "退出由桌面监督器完成")
            self._expire_prepared()
            if self._exit_reason is not None:
                if reason not in ("normal", self._exit_reason):
                    raise ChangeConflict("exit_pending", "后端已开始另一种退出操作")
                return self._schedule_exit(self._exit_reason, notify_frontend=False)
            prepared = self._prepared
            if prepared is None or reason not in ("normal", prepared.reason):
                raise ChangeConflict("quit_not_prepared", "尚未确认退出前收尾")
            if prepared.backend_initiated and not self._owner_claimed:
                raise ChangeConflict("quit_not_claimed", "桌面监督器尚未领取退出意图")
            # 旧版 Runtime 的正常关闭没有请求体，使用已核验的退出原因。
            return self._commit_prepared(prepared, notify_frontend=False)
        if preserve_backend and reason != "update_restart":
            if self._prepare_task is not None or self._prepared is not None:
                raise ChangeConflict("quit_conflict", "后端正在准备退出")
            return self._schedule_exit(None, notify_frontend=False)
        return await self._standalone_exit(reason, notify_frontend=False)

    def _schedule_exit(
        self, reason: ExitReason | None, *, notify_frontend: bool
    ) -> bool:
        if ChangeGate.backup_in_progress:
            raise ChangeConflict("backup_in_progress", "正在备份操作数据")
        if self._exit_reason is not None and reason != self._exit_reason:
            if reason == "update_restart":
                raise ChangeConflict(
                    "exit_pending", "后端已开始退出，无法切换为更新退出。"
                )
            return False
        task = self._exit_task
        if task is not None and not task.done():
            if self._exit_reason is None and reason is not None:
                raise ChangeConflict(
                    "close_in_progress", "开发后端正在清理，请稍后重试退出。"
                )
            return False
        if self._exit_reason is not None and (
            task is None or (not task.cancelled() and task.exception() is None)
        ):
            return False
        self._exit_reason = reason
        sealed = ChangeGate.active if reason is None else None
        self._exit_task = asyncio.create_task(
            self._exit(reason, notify_frontend, sealed), name="application-exit"
        )
        self._exit_task.add_done_callback(self._finished)
        return True

    @staticmethod
    def _finished(task: asyncio.Task[None]) -> None:
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.opt(exception=error).error("应用退出收尾失败")

    async def _exit(
        self,
        reason: ExitReason | None,
        notify_frontend: bool,
        sealed: ActiveChange | None,
    ) -> None:
        from app.core import Config, Power, Publisher, TaskManager
        from app.core.ws import protocol

        if reason is None:
            await ChangeGate.wait_session_operations()
            await TaskManager.stop_task("ALL")
            with suppress(RuntimeError):
                await Power.cancel_power_task()
            active = ChangeGate.active
            if (
                self._exit_reason is None
                and sealed is not None
                and active is not None
                and active.lease_id == sealed.lease_id
            ):
                ChangeGate.abort(
                    sealed.owner_id, source=sealed.source, lease_id=sealed.lease_id
                )
        else:
            if notify_frontend and reason != "update_restart":
                await self._notify_frontend(reason)
            await self.run_teardown()
        await Publisher.send(id=protocol.ID_MAIN, type=protocol.BACKEND_SHUTDOWN_READY)
        lifecycle_event("quit_teardown_ready")
        if reason is not None and Config.server is not None:
            Config.server.should_exit = True

    @staticmethod
    async def _notify_frontend(reason: ExitReason) -> bool:
        from app.core import Publisher
        from app.core.ws import protocol
        from app.models.schema import WSFrontendCloseRequestedData

        return await Publisher.send(
            id=protocol.ID_MAIN,
            type=protocol.FRONTEND_RESTART_REQUESTED
            if reason == "restart"
            else protocol.FRONTEND_CLOSE_REQUESTED,
            data=WSFrontendCloseRequestedData(),
        )

    def set_teardown(self, teardown: Teardown) -> None:
        """注册完整 teardown 步骤（应用启动时调用一次）。"""
        self._teardown = teardown

    async def run_teardown(self) -> None:
        """执行完整 teardown，幂等：并发/重复调用只真正执行一次。

        Raises:
            Exception: teardown 步骤抛出的异常向上传播，供调用方决定是否发送
                完成信号。
        """
        if self._exit_reason is None:
            self._exit_reason = "normal"
        async with self._lock:
            if self._done:
                return
            # 后端主动退出、重启或进程收尾都要先等已受理的本地会话操作结算。
            await ChangeGate.wait_session_operations()
            if self._teardown is None:
                logger.warning("未注册 teardown，跳过后端清理")
                self._done = True
                return
            # 仅在完整成功后置位：清理中途失败时保留可重试性，
            # 各 teardown 步骤本身幂等，重试不会重复副作用
            await self._teardown()
            self._done = True


ShutdownCoordinator = _ShutdownCoordinator()


__all__ = ["ExitReason", "PreparedQuit", "ShutdownCoordinator"]
