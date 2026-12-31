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

"""后端唯一五态生命周期内核与 ASGI 默认拒绝门禁。

整个后端进程只由一个 `phase` 驱动对外准入：
    starting -> running <-> draining -> closing -> stopped

- 只有 `running` 对外接受新业务请求、自动调度、电源意图和桌面会话操作。
- `starting` 期间由 `boot` 描述初始化进度（loading / ready / failed），
  即使业务已加载完、等待监督器放行，数据面依然默认拒绝（503）。
- `draining` 期间由 `ChangeGate.active`（变更封口）与 `quit_op`（退出预检/回执）
  描述谁占着门；二者可并存（更新重启），退出回执过期只清 `quit_op`，不放开变更封口。
- `closing` 不可逆：任何路径（取消启动、普通退出、更新退出、系统信号）进入时
  同步关闭准入与会话打开，teardown 失败时停留在 `closing` 允许同原因重试。
"""

import asyncio
import json
from contextlib import nullcontext, suppress
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Awaitable, Callable, Literal, Optional
from uuid import uuid4

from app.core.change_drain import ChangeConflict, ChangeGate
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

Phase = Literal["starting", "running", "draining", "closing", "stopped"]
BootStage = Literal["loading", "ready", "failed"]
ExitReason = Literal["normal", "restart", "update_restart"]
QuitStatus = Literal["preparing", "prepared", "claimed"]
Teardown = Callable[[], Awaitable[None]]

_PREPARE_TIMEOUT = 90
_HANDOFF_TIMEOUT = 120
_CLAIM_TIMEOUT = 60

# 控制面（侧门）：始终放行，不计入业务在途计数，由各自路由负责本机鉴权与状态校验。
CONTROL_EXACT_PATHS: frozenset[str] = frozenset(
    {
        "/api/core/health",
        "/api/core/close",
        "/api/core/startup/activate",
        "/internal/execution-session/quit/prepare",
        "/internal/execution-session/quit/abort",
        "/internal/execution-session/quit/pending",
        "/internal/execution-session/quit/claim",
        "/openapi.json",
    }
)
CONTROL_PREFIX_PATHS: tuple[str, ...] = ("/api/core/change-drain",)

# 只读诊断与静态资源：允许在 starting / running / draining 访问，closing / stopped 拒绝。
DIAGNOSTIC_READ_PATHS: frozenset[str] = frozenset()
STATIC_READ_PREFIXES: tuple[str, ...] = ("/api/res/materials/", "/api/res/sounds/")

_ALLOWED_TRANSITIONS: dict[Phase, frozenset[Phase]] = {
    "starting": frozenset({"running", "closing"}),
    "running": frozenset({"draining", "closing"}),
    "draining": frozenset({"running", "closing"}),
    "closing": frozenset({"stopped"}),
    "stopped": frozenset(),
}


def is_control_path(path: str) -> bool:
    return path in CONTROL_EXACT_PATHS or path.startswith(CONTROL_PREFIX_PATHS)


def is_diagnostic_or_static_path(path: str) -> bool:
    return path in DIAGNOSTIC_READ_PATHS or path.startswith(STATIC_READ_PREFIXES)


@dataclass(frozen=True)
class BootDetail:
    """starting 阶段的初始化详情；不参与数据面准入判断。"""

    stage: BootStage = "loading"
    message: str | None = None
    error: str | None = None
    failure: Any = None
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class PreparedQuit:
    """对外交接的退出准备凭证。"""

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


@dataclass(frozen=True)
class QuitOp:
    """排空期唯一的退出操作状态：显式区分预检中 / 已签发 / 已被监督器领取。"""

    status: QuitStatus
    reason: ExitReason
    instance_id: str
    preparation_id: str | None = None
    backend_initiated: bool = False
    logoff_sessions: bool = False
    keep_sessions: bool = False
    expires_at: float | None = None

    @property
    def key(self) -> tuple[ExitReason, bool, bool, bool]:
        return (
            self.reason,
            self.backend_initiated,
            self.logoff_sessions,
            self.keep_sessions,
        )

    def to_prepared(self) -> PreparedQuit:
        assert self.preparation_id is not None
        return PreparedQuit(
            reason=self.reason,
            instance_id=self.instance_id,
            preparation_id=self.preparation_id,
            backend_initiated=self.backend_initiated,
            logoff_sessions=self.logoff_sessions,
            keep_sessions=self.keep_sessions,
        )


class BackendLifecycle:
    """后端唯一生命周期协调器（启动、运行、排空、关闭、停机）。"""

    def __init__(self, *, initial_phase: Phase = "running") -> None:
        start_lifecycle_logging()
        self._phase: Phase = initial_phase
        self._boot = BootDetail(
            stage="ready" if initial_phase != "starting" else "loading"
        )
        self._deferred = False
        self._start_reason: ExitReason = "normal"
        self._timed_resume_from: datetime | None = None
        self._activation_event = asyncio.Event()
        if initial_phase != "starting":
            self._activation_event.set()

        self._quit_op: QuitOp | None = None
        self._prepare_task: asyncio.Task[PreparedQuit] | None = None
        self._quit_trace: LifecycleTrace | None = None
        self._handoff_deadline: asyncio.TimerHandle | None = None
        self._owner_intent: PreparedQuit | None = None
        self._owner_notice: asyncio.Task[None] | None = None

        self._exit_reason: ExitReason | None = None
        self._exit_task: asyncio.Task[None] | None = None
        self._teardown: Optional[Teardown] = None
        self._lock = asyncio.Lock()
        self._done = False
        self._inflight_http = 0

    # ==================== 只读状态视图 ====================

    @property
    def phase(self) -> Phase:
        return self._phase

    @property
    def accepts_new_work(self) -> bool:
        """唯一业务准入判定：只有 running 接受新任务、新电源意图与新桌面操作。"""
        return self._phase == "running"

    @property
    def boot(self) -> BootDetail:
        return self._boot

    @property
    def boot_ready(self) -> bool:
        return self._boot.stage == "ready"

    @property
    def is_deferred(self) -> bool:
        return self._deferred

    @property
    def start_reason(self) -> ExitReason:
        return self._start_reason

    @property
    def timed_resume_from(self) -> datetime | None:
        return self._timed_resume_from

    @property
    def startup_activation(self) -> Literal["pending", "active", "closed"]:
        """投影给 Runtime 协议的 startupActivation 字段。"""
        if self._phase == "starting":
            return "pending" if self._deferred else "active"
        if self._phase in ("closing", "stopped"):
            return "closed"
        return "active"

    @property
    def inflight_http(self) -> int:
        return self._inflight_http

    @property
    def exit_reason(self) -> ExitReason | None:
        return self._exit_reason

    @property
    def quit_op(self) -> QuitOp | None:
        self.expire_prepared()
        return self._quit_op

    @property
    def quit_active(self) -> bool:
        """当前是否正在退出预检、持有有效回执或已进入关闭。"""
        self.expire_prepared()
        return self._quit_op is not None or self._phase in ("closing", "stopped")

    @property
    def prepared(self) -> PreparedQuit | None:
        op = self.quit_op
        if op is None or op.status == "preparing":
            return None
        return op.to_prepared()

    @property
    def owner_handoff(self) -> bool:
        return is_supervised() and control_enabled()

    # ==================== 启动阶段 ====================

    def _transition(self, target: Phase) -> None:
        if target == self._phase:
            return
        if target not in _ALLOWED_TRANSITIONS[self._phase]:
            raise ChangeConflict(
                "invalid_phase_transition",
                f"非法生命周期转移: {self._phase} -> {target}",
            )
        self._phase = target

    def prepare_boot(
        self,
        *,
        deferred: bool,
        start_reason: ExitReason = "normal",
        timed_resume_from: datetime | None = None,
    ) -> None:
        """进入 starting，旧的激活等待者按取消结束。"""
        self._activation_event.set()
        self._activation_event = asyncio.Event()
        self._clear_quit_op()
        self._phase = "starting"
        self._boot = BootDetail(stage="loading", message="正在初始化配置与插件")
        self._deferred = deferred
        self._start_reason = start_reason
        self._timed_resume_from = timed_resume_from
        self._exit_reason = None
        self._done = False
        if not deferred:
            self._activation_event.set()

    def set_boot_message(self, message: str | None) -> None:
        self._boot = replace(self._boot, message=message)

    def set_boot_warnings(self, warnings: list[str] | tuple[str, ...]) -> None:
        self._boot = replace(self._boot, warnings=tuple(warnings))

    def mark_boot_ready(self) -> None:
        if self._phase != "starting":
            return
        self._boot = replace(self._boot, stage="ready", message=None, error=None)
        if not self._deferred:
            self._transition("running")
            self._activation_event.set()

    def mark_boot_failed(self, *, error: str | None, failure: Any = None) -> None:
        if self._phase in ("closing", "stopped"):
            return
        self._boot = replace(self._boot, stage="failed", error=error, failure=failure)

    def mark_boot_cancelled(self) -> None:
        if self._phase == "starting":
            self._boot = replace(self._boot, stage="failed", error="启动已取消")
        self._activation_event.set()

    def activate(self) -> None:
        """仅在 starting 且业务已 ready 时推进到 running；已 running 幂等。"""
        if self._phase == "running":
            return
        if self._phase in ("closing", "stopped"):
            raise RuntimeError("后端正在关闭，无法启动自动业务")
        if self._phase == "draining":
            return
        if self._boot.stage != "ready":
            raise RuntimeError("后端尚未就绪")
        self._transition("running")
        self._activation_event.set()

    async def wait_activated(self) -> None:
        """等待后端进入 running；若启动被取消或进入关闭则抛 CancelledError。"""
        if self._phase == "running":
            return
        event = self._activation_event
        await event.wait()
        if event is not self._activation_event or self._phase in ("closing", "stopped"):
            raise asyncio.CancelledError

    def project_health(self) -> dict[str, Any]:
        """防腐层：把内部五态模型单向投影为旧 Runtime/Electron 约定的 /health 字段。"""
        activation = self.startup_activation
        business_status = {
            "loading": "starting",
            "ready": "ready",
            "failed": "failed",
        }[self._boot.stage]
        # deferred 模式在核心接口可用时向 Runtime 报 ready，避免插件慢启动触发健康超时；
        # 真实业务阶段仍通过 businessStatus / phase 如实上报。
        core_ready = activation == "pending" and (
            self._boot.stage in ("loading", "ready")
            or (self._boot.stage == "failed" and self._boot.failure is not None)
        )
        return {
            "backgroundStatus": "ready" if core_ready else business_status,
            "businessStatus": business_status,
            "businessMessage": self._boot.message,
            "backgroundError": None if core_ready else self._boot.error,
            "businessFailure": (
                self._boot.failure.to_health()
                if self._boot.failure is not None
                else None
            ),
            "backgroundWarnings": list(self._boot.warnings),
            "startupActivation": activation,
        }

    # ==================== 排空期同步（变更封口） ====================

    def sync_draining(self, *, has_change: bool) -> None:
        """由 ChangeGate.begin / abort 同步调用，确保 phase 永远是唯一真相源。"""
        if has_change:
            if self._phase == "running":
                self._transition("draining")
        elif self._phase == "draining" and self._quit_op is None:
            self._transition("running")

    # ==================== 在途 HTTP 追踪 ====================

    def enter_http(self) -> None:
        self._inflight_http += 1

    def leave_http(self) -> None:
        self._inflight_http = max(0, self._inflight_http - 1)

    # ==================== 退出预检与回执 ====================

    async def prepare(
        self,
        reason: ExitReason,
        *,
        keep_power: bool = False,
        backend_initiated: bool = False,
        logoff_sessions: bool = False,
        keep_sessions: bool = False,
    ) -> PreparedQuit:
        """进入 draining 并执行退出前收尾，成功后将 quit_op 推进至 prepared。"""
        if logoff_sessions and keep_sessions:
            raise ValueError("logoff_sessions and keep_sessions are mutually exclusive")
        self.expire_prepared()
        if self._phase in ("closing", "stopped"):
            raise ChangeConflict("exit_pending", "后端已开始退出")
        if self._phase == "starting":
            raise ChangeConflict("quit_not_prepared", "后端尚未完成启动")

        key = (reason, backend_initiated, logoff_sessions, keep_sessions)
        op = self._quit_op
        if op is not None:
            if op.key != key:
                raise ChangeConflict("quit_conflict", "正在准备另一种退出操作")
            if op.status == "preparing":
                assert self._prepare_task is not None
                return await asyncio.shield(self._prepare_task)
            return op.to_prepared()

        self._enter_quit_preparing(
            reason,
            backend_initiated=backend_initiated,
            logoff_sessions=logoff_sessions,
            keep_sessions=keep_sessions,
        )
        task = asyncio.create_task(
            self._prepare(
                reason,
                keep_power=keep_power,
                backend_initiated=backend_initiated,
                logoff_sessions=logoff_sessions,
                keep_sessions=keep_sessions,
            ),
            name="application-prepare-quit",
        )
        self._prepare_task = task
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if keep_power and not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
                if self._prepare_task is task:
                    # 协程可能尚未执行到 _prepare 的 finally，这里兜底回退。
                    self._prepare_task = None
                    self._rollback_quit_op()
            raise

    def _enter_quit_preparing(
        self,
        reason: ExitReason,
        *,
        backend_initiated: bool,
        logoff_sessions: bool,
        keep_sessions: bool,
    ) -> None:
        from app.config import config_manager
        from app.execution_session import sessions

        if ChangeGate.backup_in_progress:
            raise ChangeConflict("backup_in_progress", "正在备份操作数据")
        self._transition("draining")
        self._quit_op = QuitOp(
            status="preparing",
            reason=reason,
            instance_id=ChangeGate.instance_id,
            backend_initiated=backend_initiated,
            logoff_sessions=logoff_sessions,
            keep_sessions=keep_sessions,
        )
        sessions.prepare_quit()
        config_manager.set_change_pending(True)

    def _rollback_quit_op(self) -> None:
        from app.config import config_manager
        from app.execution_session import sessions

        self._clear_quit_op()
        if self._phase in ("closing", "stopped"):
            # 已不可逆进入关闭，绝不能因为被取消的预检任务而放开会话与变更封口。
            return
        sessions.abort_quit()
        config_manager.set_change_pending(ChangeGate.active is not None)
        if self._phase == "draining" and ChangeGate.active is None:
            self._transition("running")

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
        step = "cancel_triggers"
        try:
            async with asyncio.timeout(_PREPARE_TIMEOUT):
                Power.clear_pending_signal()
                config_manager.cancel_active_triggers()
                child_provider.cancel_prompt()
                step = "stop_tasks"
                await asyncio.shield(TaskManager.begin_stop_all(keep_power=keep_power))
                step = "drain_changes"
                while not ChangeGate.quit_work_drained:
                    await asyncio.sleep(0.05)
                step = "close_sessions"
                trace.emit("quit_work_drained")
                with use_lifecycle_trace(trace):
                    if logoff_sessions:
                        await sessions.shutdown(mode="logoff")
                    elif keep_sessions:
                        await sessions.shutdown(mode="disconnect")
                    else:
                        await sessions.shutdown()
        except BaseException as error:
            self._rollback_quit_op()
            trace.emit(
                "quit_prepare_failed",
                phase=step,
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

        if self._phase in ("closing", "stopped"):
            raise ChangeConflict("exit_pending", "后端已开始退出")

        preparation_id = uuid4().hex
        expires_at = asyncio.get_running_loop().time() + _HANDOFF_TIMEOUT
        op = QuitOp(
            status="prepared",
            reason=reason,
            instance_id=ChangeGate.instance_id,
            preparation_id=preparation_id,
            backend_initiated=backend_initiated,
            logoff_sessions=logoff_sessions,
            keep_sessions=keep_sessions,
            expires_at=expires_at,
        )
        self._quit_op = op
        self._quit_trace = trace
        self._arm_deadline(op, _HANDOFF_TIMEOUT)
        trace.emit("quit_prepared")
        return op.to_prepared()

    def _arm_deadline(self, op: QuitOp, seconds: float) -> None:
        if self._handoff_deadline is not None:
            self._handoff_deadline.cancel()
        assert op.preparation_id is not None
        expires_at = asyncio.get_running_loop().time() + seconds
        self._quit_op = replace(op, expires_at=expires_at)
        self._handoff_deadline = asyncio.get_running_loop().call_later(
            seconds,
            self.abort_quit,
            op.reason,
            op.instance_id,
            op.preparation_id,
        )

    def expire_prepared(self) -> None:
        op = self._quit_op
        if (
            op is not None
            and op.status in ("prepared", "claimed")
            and op.expires_at is not None
            and op.expires_at <= asyncio.get_running_loop().time()
        ):
            self.abort(op.to_prepared())

    def abort(self, receipt: PreparedQuit) -> bool:
        """校验凭证并撤销退出回执；仅在无变更封口时退回 running。"""
        op = self._quit_op
        if (
            self._phase != "draining"
            or op is None
            or op.status == "preparing"
            or op.to_prepared() != receipt
        ):
            return False
        if self._quit_trace:
            self._quit_trace.emit("quit_preparation_aborted")
        self._rollback_quit_op()
        return True

    def abort_quit(
        self, reason: ExitReason, instance_id: str, preparation_id: str
    ) -> bool:
        prepared = self.prepared
        if prepared is None or not prepared.matches(
            reason, instance_id, preparation_id
        ):
            return False
        return self.abort(prepared)

    def _clear_quit_op(self) -> None:
        if self._handoff_deadline is not None:
            self._handoff_deadline.cancel()
            self._handoff_deadline = None
        self._quit_op = None
        self._quit_trace = None
        self._owner_intent = None
        if self._owner_notice is not None:
            self._owner_notice.cancel()
            self._owner_notice = None

    def check_prepared(self, prepared: PreparedQuit) -> None:
        if prepared != self.prepared:
            raise ChangeConflict("quit_not_prepared", "退出准备已经失效")

    def requires_owner_claim(self, prepared: PreparedQuit) -> bool:
        op = self._quit_op
        return prepared.backend_initiated and (op is None or op.status != "claimed")

    def pending_owner_quit(self) -> PreparedQuit | None:
        return self.prepared and self._owner_intent if self.owner_handoff else None

    def claim_owner_quit(
        self, reason: ExitReason, instance_id: str, preparation_id: str
    ) -> bool:
        prepared = self.pending_owner_quit()
        op = self._quit_op
        if (
            prepared is None
            or op is None
            or not prepared.matches(reason, instance_id, preparation_id)
        ):
            return False
        if op.status != "claimed":
            expires_at = asyncio.get_running_loop().time() + _CLAIM_TIMEOUT
            updated = replace(op, status="claimed", expires_at=expires_at)
            self._quit_op = updated
            if self._quit_trace:
                self._quit_trace.emit("quit_claimed")
            # 确认一次，允许监督器完成停止协议；同一回执重试不延长等待。
            self._arm_deadline(updated, _CLAIM_TIMEOUT)
        return True

    async def finish_prepared_exit(self, prepared: PreparedQuit) -> None:
        self.check_prepared(prepared)
        if self.owner_handoff:
            if not prepared.backend_initiated or prepared.reason == "update_restart":
                raise ChangeConflict("quit_not_prepared", "未确认后端发起的退出意图")
            if self._owner_intent is not None:
                return
            self._owner_intent = prepared
            if self._quit_trace:
                self._quit_trace.emit("quit_handoff_available")
            self._owner_notice = asyncio.create_task(
                self._send_owner_notice(prepared.reason), name="application-quit-notice"
            )
        else:
            self.commit(prepared, notify_frontend=True)

    async def _send_owner_notice(self, reason: ExitReason) -> None:
        try:
            await self._notify_frontend(reason)
        except Exception:
            logger.warning("退出展示通知未送达，等待主进程领取退出意图")

    # ==================== 进入不可逆 closing ====================

    def commit(self, receipt: PreparedQuit, *, notify_frontend: bool = False) -> bool:
        if self._phase not in ("closing", "stopped"):
            self.check_prepared(receipt)
        return self._enter_closing(receipt.reason, notify_frontend=notify_frontend)

    def cancel_startup(self) -> bool:
        """starting 阶段允许回环空体直接原子进入 closing；门禁原本关闭且保持关闭。"""
        if self._phase != "starting" or ChangeGate.active is not None:
            raise ChangeConflict("quit_not_prepared", "尚未确认退出前收尾")
        return self._enter_closing("normal", notify_frontend=False)

    def retry_exit(self, reason: ExitReason) -> bool:
        if self._phase not in ("closing", "stopped"):
            raise ChangeConflict("quit_not_prepared", "尚未确认退出前收尾")
        return self._enter_closing(reason, notify_frontend=False)

    def _enter_closing(
        self, reason: ExitReason, *, notify_frontend: bool = False
    ) -> bool:
        from app.config import config_manager
        from app.execution_session import sessions

        if ChangeGate.backup_in_progress:
            raise ChangeConflict("backup_in_progress", "正在备份操作数据")
        if self._phase in ("closing", "stopped"):
            if reason not in ("normal", self._exit_reason):
                raise ChangeConflict("exit_pending", "后端已开始另一种退出操作")
            task = self._exit_task
            if (
                self._phase == "stopped"
                or task is None
                or not task.done()
                or (not task.cancelled() and task.exception() is None)
            ):
                return False
            assert self._exit_reason is not None
            reason = self._exit_reason

        # 原子切换至 closing 并同步关死所有业务入口与会话打开。
        self._transition("closing")
        self._exit_reason = reason
        self._activation_event.set()
        sessions.prepare_quit()
        config_manager.set_change_pending(True)
        if self._prepare_task is not None and not self._prepare_task.done():
            self._prepare_task.cancel()

        trace = self._quit_trace
        with use_lifecycle_trace(trace) if trace else nullcontext():
            self._exit_task = asyncio.create_task(
                self._exit(reason, notify_frontend), name="application-exit"
            )
        self._exit_task.add_done_callback(self._finished)
        if trace:
            trace.emit("quit_commit", accepted=True)
        self._clear_quit_op()
        return True

    @staticmethod
    def _finished(task: asyncio.Task[None]) -> None:
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.opt(exception=error).error("应用退出收尾失败")

    async def _exit(self, reason: ExitReason, notify_frontend: bool) -> None:
        from app.core import Config, Publisher
        from app.core.ws import protocol

        if notify_frontend and reason != "update_restart":
            await self._notify_frontend(reason)
        await self.run_teardown()
        await Publisher.send(id=protocol.ID_MAIN, type=protocol.BACKEND_SHUTDOWN_READY)
        lifecycle_event("quit_teardown_ready")
        if Config.server is not None:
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
        self._teardown = teardown

    async def run_teardown(self) -> None:
        """幂等执行完整 teardown；成功后进入 stopped，失败停留在 closing 以允许重试。"""
        from app.config import config_manager
        from app.execution_session import sessions

        if self._phase not in ("closing", "stopped"):
            self._transition("closing")
            self._exit_reason = self._exit_reason or "normal"
            self._activation_event.set()
            sessions.prepare_quit()
            config_manager.set_change_pending(True)
            if self._prepare_task is not None and not self._prepare_task.done():
                self._prepare_task.cancel()
        async with self._lock:
            if self._done:
                return
            await ChangeGate.wait_session_operations()
            if self._teardown is None:
                logger.warning("未注册 teardown，跳过后端清理")
                self._done = True
                self._transition("stopped")
                return
            await self._teardown()
            self._done = True
            self._transition("stopped")


_ShutdownCoordinator = BackendLifecycle
ShutdownCoordinator = BackendLifecycle()


class LifecycleGateMiddleware:
    """纯 ASGI 默认拒绝门禁（挂在 CORSMiddleware 内层，确保 503/409 带 CORS 头）。"""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if scope.get("method") == "OPTIONS":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if is_control_path(path):
            await self.app(scope, receive, send)
            return

        phase = ShutdownCoordinator.phase
        if is_diagnostic_or_static_path(path):
            if phase in ("closing", "stopped"):
                await self._reject(send, 409, "后端正在关闭", f"backend_{phase}")
                return
            await self.app(scope, receive, send)
            return

        if phase == "starting":
            message = ShutdownCoordinator.boot.message or "业务初始化尚未完成"
            await self._reject(send, 503, message, "backend_starting")
            return
        if phase in ("closing", "stopped"):
            await self._reject(send, 409, "后端正在关闭", f"backend_{phase}")
            return

        # running 与 draining（如等待型更新排空期间的只读查看/停任务）追踪在途请求，
        # 具体新任务/新电源意图准入由 ChangeGate.check_accepting() 统一拦截。
        ShutdownCoordinator.enter_http()
        try:
            await self.app(scope, receive, send)
        finally:
            ShutdownCoordinator.leave_http()

    @staticmethod
    async def _reject(send: Any, status: int, message: str, reason: str) -> None:
        body = json.dumps(
            {
                "code": status,
                "message": message,
                "detail": {"reason": reason, "message": message},
            },
            ensure_ascii=False,
        ).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"application/json; charset=utf-8"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


__all__ = [
    "BackendLifecycle",
    "BootDetail",
    "BootStage",
    "CONTROL_EXACT_PATHS",
    "CONTROL_PREFIX_PATHS",
    "DIAGNOSTIC_READ_PATHS",
    "ExitReason",
    "LifecycleGateMiddleware",
    "Phase",
    "PreparedQuit",
    "QuitOp",
    "QuitStatus",
    "STATIC_READ_PREFIXES",
    "ShutdownCoordinator",
    "is_control_path",
    "is_diagnostic_or_static_path",
]
