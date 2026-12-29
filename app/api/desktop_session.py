"""仅供本机 Electron 预览外壳使用的命令。远程 Web 暂不开放。"""

import asyncio
import re
import sys
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from app.core.change_drain import ChangeConflict, ChangeGate, TaskAdmissionClosed
from app.core.lifecycle import ExitReason
from app.core.local_control_auth import CONTROL_HEADER, authenticated
from app.execution_session import child_provider as provider
from app.execution_session import sessions
from app.execution_session.child_session.provider import ChildSessionProvider
from app.execution_session.child_session.unmanaged import LogoffConfirmation
from app.execution_session.errors import SessionConflict, SessionUnavailable
from app.execution_session.lifecycle_log import lifecycle_scope
from app.execution_session.local_user_session.settings import LocalSessionMode
from app.execution_session.preview_requests import RetiredPreviewRequests
from app.execution_session.temporary import (
    CHILD,
    TemporaryPlanChanged,
    launch,
    plan_revision,
    preview,
    structure_matches,
)
from app.execution_session.types import (
    CloseResult,
    ExecutionSessionSpec,
    SessionControlMode,
)
from app.utils.windows.rdp_status import RdpStatus, read_rdp_status

from .local_user_preview import router as local_preview_router


def authorize(request: Request) -> None:
    if (
        request.client is None
        or request.client.host not in ("127.0.0.1", "::1")
        or not authenticated(request.headers.get(CONTROL_HEADER))
    ):
        raise HTTPException(status_code=403)


router = APIRouter(
    prefix="/internal/execution-session",
    include_in_schema=False,
    dependencies=[Depends(authorize)],
)
router.include_router(local_preview_router)
quit_router = APIRouter(
    prefix="/internal/execution-session/quit",
    include_in_schema=False,
    dependencies=[Depends(authorize)],
)


def install_control(app: FastAPI, *, include_preview: bool = True) -> None:
    app.include_router(quit_router)
    if include_preview:
        app.include_router(router)


class PrepareQuit(BaseModel):
    reason: ExitReason
    logoffSessions: bool = False
    keepSessions: bool = False

    @model_validator(mode="after")
    def validate_session_policy(self):
        if self.logoffSessions and self.keepSessions:
            raise ValueError("logoffSessions and keepSessions are mutually exclusive")
        return self


class QuitReceiptIn(PrepareQuit):
    instanceId: str
    preparationId: str


@quit_router.post("/prepare")
async def prepare_quit(request: PrepareQuit) -> dict[str, str | bool]:
    from app.core import ShutdownCoordinator

    if not ShutdownCoordinator.owner_handoff:
        return {"prepared": False, "code": "owner_unavailable"}
    try:
        receipt = await ShutdownCoordinator.prepare_quit(
            request.reason,
            logoff_sessions=request.logoffSessions,
            keep_sessions=request.keepSessions,
        )
    except ChangeConflict as error:
        return {"prepared": False, "code": error.reason}
    return {
        "prepared": True,
        "instanceId": receipt.instance_id,
        "preparationId": receipt.preparation_id,
    }


@quit_router.post("/abort")
async def abort_quit(request: QuitReceiptIn) -> dict[str, bool]:
    from app.core import ShutdownCoordinator

    return {
        "aborted": ShutdownCoordinator.owner_handoff
        and ShutdownCoordinator.abort_quit(
            request.reason, request.instanceId, request.preparationId
        )
    }


@quit_router.post("/pending")
async def pending_quit() -> dict[str, str | bool]:
    from app.core import ShutdownCoordinator

    receipt = ShutdownCoordinator.pending_owner_quit()
    if receipt is None:
        return {"pending": False}
    return {
        "pending": True,
        "reason": receipt.reason,
        "instanceId": receipt.instance_id,
        "preparationId": receipt.preparation_id,
    }


@quit_router.post("/claim")
async def claim_quit(request: QuitReceiptIn) -> dict[str, bool]:
    from app.core import ShutdownCoordinator

    return {
        "claimed": ShutdownCoordinator.claim_owner_quit(
            request.reason, request.instanceId, request.preparationId
        )
    }


@router.get("/rdp-status", response_model=RdpStatus)
async def rdp_status() -> RdpStatus:
    return await asyncio.to_thread(read_rdp_status)


class LocalModeUpdate(BaseModel):
    mode: LocalSessionMode
    expectedMode: LocalSessionMode
    checkOnly: bool = False


def _mode_feature_enabled(mode: LocalSessionMode) -> bool | None:
    """只读确认旧模式已停用；不安装、恢复或修改系统设置。"""
    if mode == "desktop-session":
        from app.execution_session.child_session.native import child_sessions_enabled

        return child_sessions_enabled()
    from app.utils.windows.local_rdp.recovery import pending_recovery
    from app.utils.windows.local_rdp.system import transaction_root

    if pending_recovery(transaction_root()) is not None:
        return None
    owner = read_rdp_status().ownership
    return None if owner == "unknown" else owner == "external"


@router.get("/local-mode")
async def local_mode() -> dict[str, Any]:
    try:
        return {"mode": sessions.local_mode(), "busy": sessions.local_mode_busy()}
    except SessionUnavailable as error:
        return {"code": str(error)}


@router.post("/local-mode")
async def set_local_mode(update: LocalModeUpdate) -> dict[str, Any]:
    try:
        async with ChangeGate.session_operation():
            await sessions.set_local_mode(
                update.mode,
                expected=update.expectedMode,
                feature_enabled=_mode_feature_enabled,
                check_only=update.checkOnly,
            )
    except TaskAdmissionClosed:
        return {"code": "busy"}
    except SessionUnavailable as error:
        return {"code": str(error)}
    return await local_mode()


def _read_child_state() -> tuple[bool, int | None]:
    from app.execution_session.child_session import native

    return native.child_sessions_enabled(), native.child_session()


@router.get("/local-mode/child")
async def child_session_state() -> dict[str, bool | str]:
    """Windows 功能开关、实际子会话与 MAS 持有的登录分别核对。"""
    if sys.platform != "win32":
        return {"code": "unsupported_environment"}
    try:
        enabled, child = await asyncio.to_thread(_read_child_state)
    except (ImportError, AttributeError, OSError, RuntimeError):
        return {"code": "session_mode_unknown"}
    if not isinstance(enabled, bool):
        return {"code": "session_mode_unknown"}
    current = provider.session
    if (
        current is not None
        and current.session_id == child
        and provider.is_active()
        and sessions.close_token(CHILD)
    ):
        state = "connected"
    elif sessions.local_mode_busy():
        state = "busy"
    else:
        state = "unmanaged" if child is not None else "none"
    return {"enabled": enabled, "session": state}


class ChildSessionMode(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expectedMode: Literal["desktop-session"]


def _set_child_sessions(*, target: bool) -> dict[str, bool | str]:
    """只切换 Windows 子会话，不更改 RDP 服务、修复计划或会话模式。"""
    if sys.platform != "win32":
        return {"code": "unsupported_environment"}

    try:
        from app.execution_session.child_session import native

        # An externally opened child session is not necessarily in the MAS manager.
        if native.child_session() is not None:
            return {"code": "local_session_mode_busy"}
        enabled = native.child_sessions_enabled()
    except (ImportError, AttributeError, OSError, RuntimeError):
        return {"code": "session_mode_unknown"}
    result: dict[str, bool | str] = {"enabled" if target else "disabled": True}
    if enabled is target:
        return result
    if not isinstance(enabled, bool):
        return {"code": "session_mode_unknown"}
    operation = "enable" if target else "disable"
    try:
        native.set_child_sessions_enabled(enabled=target)
    except OSError as error:
        if isinstance(error, PermissionError) or getattr(error, "winerror", None) in (
            5,
            1314,
        ):
            return {"code": f"child_session_{operation}_denied"}
        return {"code": f"child_session_{operation}_failed"}
    except (AttributeError, RuntimeError):
        return {"code": f"child_session_{operation}_failed"}
    try:
        actual = native.child_sessions_enabled()
    except (AttributeError, OSError, RuntimeError):
        return {"code": "session_mode_unknown"}
    if actual is target:
        return result
    return {
        "code": f"child_session_{operation}_failed"
        if isinstance(actual, bool)
        else "session_mode_unknown"
    }


@router.post("/local-mode/disable-child")
async def disable_child_for_switch(request: ChildSessionMode) -> dict[str, bool | str]:
    return await _change_child_sessions(request, target=False)


@router.post("/local-mode/enable-child")
async def enable_child(request: ChildSessionMode) -> dict[str, bool | str]:
    return await _change_child_sessions(request, target=True)


async def _change_child_sessions(
    request: ChildSessionMode, *, target: bool
) -> dict[str, bool | str]:
    async def guarded() -> dict[str, bool | str]:
        try:
            async with ChangeGate.session_operation():
                settings = sessions.configured_settings()
                if settings is None:
                    return {"code": "unsupported_environment"}
                if settings.mode != request.expectedMode:
                    return {"code": "session_mode_changed"}
                with sessions.rdp_environment_operation(
                    expected_mode=request.expectedMode
                ):
                    return await asyncio.to_thread(_set_child_sessions, target=target)
        except TaskAdmissionClosed:
            return {"code": "session_app_transition"}
        except SessionUnavailable:
            return {"code": "local_session_mode_busy"}

    # A disconnected renderer cannot release admission while the OS write is outstanding.
    return await asyncio.shield(guarded())


class TemporaryStart(BaseModel):
    targets: list[UUID] = Field(min_length=1, max_length=100)
    channelId: str | None = Field(default=None, min_length=1, pattern=r"^[^:\s]+$")
    preview: bool = False
    confirmedMain: set[tuple[UUID, UUID]] = Field(default_factory=set)
    mainOnly: bool = False
    expectedRevisions: dict[UUID, str] = Field(default_factory=dict, max_length=100)


@router.post("/temporary")
async def temporary_start(selection: TemporaryStart) -> dict[str, Any]:
    from app.core import Config
    from app.core.task_manager import script_config_name

    session = (
        ExecutionSessionSpec(kind="local_user", channel_id=selection.channelId)
        if selection.channelId is not None
        else CHILD
    )
    if selection.channelId is not None:
        try:
            sessions.check_work_admission(session, require_listed=True)
        except SessionUnavailable:
            return {"code": "local_channel_unavailable"}
    results = []
    for uid in dict.fromkeys(selection.targets):
        queue = Config.QueueConfig.get(uid)
        script = Config.ScriptConfig.get(uid) if queue is None else None
        row: dict[str, Any] = dict(
            queueId=str(uid),
            taskId="",
            code="",
            targetKind="queue"
            if queue is not None
            else "script"
            if script is not None
            else "unknown",
            label=queue.Info.Name
            if queue is not None
            else script_config_name(script)
            if script is not None
            else str(uid),
        )
        results.append(row)
        if queue is None and script is None:
            row["code"] = "target_missing"
            continue
        try:
            if selection.preview:
                items = await preview(uid, session)
                row["planRevision"] = plan_revision(uid, session, items)
                if not items:
                    row["code"] = "no_runnable_tasks"
                elif any(item.reason == "plugin_unavailable" for item in items):
                    row.update(code="unsupported_target", reason="plugin_unavailable")
                row["items"] = [
                    dict(
                        itemId=str(item.item_id),
                        scriptId=str(item.script_id),
                        label=f"{row['label']} · {item.label}"
                        if queue is not None
                        else item.label,
                        reason=item.reason,
                    )
                    for item in items
                ]
            else:
                ChangeGate.check_accepting()
                if uid not in selection.expectedRevisions:
                    raise TemporaryPlanChanged()
                task = await launch(
                    uid,
                    selection.confirmedMain,
                    session=session,
                    main_only=selection.mainOnly,
                    expected_revision=selection.expectedRevisions[uid],
                )
                if task is None:
                    row["code"] = "unsupported_target"
                else:
                    row["taskId"] = str(task)
                    if selection.mainOnly:
                        row["executionSession"] = "main"
        except TemporaryPlanChanged:
            row["code"] = "temporary_plan_changed"
        except TaskAdmissionClosed as e:
            row.update(code="dispatch_failed", reason=e.reason)
        except (ValueError, RuntimeError):
            row["code"] = "dispatch_failed"
    if selection.preview:
        # 后一个目标探测期间，先前的候选也可能已被删除或跨过执行日。
        for row in results:
            if row["code"]:
                continue
            try:
                if not structure_matches(
                    UUID(row["queueId"]), session, row["planRevision"]
                ):
                    row.update(code="temporary_plan_changed", items=[])
                    row.pop("planRevision")
            except SessionUnavailable:
                row.update(code="dispatch_failed", items=[])
                row.pop("planRevision")
    if selection.channelId is not None:
        return {"channelId": selection.channelId, "results": results}
    return {"results": results}


class View(BaseModel):
    # A legacy shell cannot prove which window it later wants to retire. Reject it before login.
    attachmentId: str = Field(pattern=r"^[0-9a-f]{32}$")
    owner: int = Field(gt=0)
    bounds: tuple[int, int, int, int]
    resolution: Literal["primary", "1080p", "1440p"]
    forTask: bool = False
    expectedRevisions: dict[UUID, str] | None = Field(default=None, max_length=100)


async def _watch_preview_disconnect(request: Request, stop: asyncio.Event) -> None:
    while (await request.receive())["type"] != "http.disconnect":
        pass
    stop.set()


_opening_views: dict[str, tuple[asyncio.Event, asyncio.Event]] = {}
_retired_views = RetiredPreviewRequests()


@router.post("/attach")
async def attach(view: View, request: Request) -> dict[str, Any]:
    stop, finished = asyncio.Event(), asyncio.Event()
    if (
        _retired_views.contains(view.attachmentId)
        or view.attachmentId in _opening_views
    ):
        return {"code": "login_cancelled"}
    _opening_views[view.attachmentId] = stop, finished
    watcher = asyncio.create_task(_watch_preview_disconnect(request, stop))
    try:
        async with ChangeGate.session_operation():
            # 仅临时任务传入版本。手动预览和已受理任务的自动连接不走此分支。
            if view.expectedRevisions is not None and not any(
                structure_matches(uid, CHILD, version)
                for uid, version in view.expectedRevisions.items()
            ):
                return {"code": "temporary_plan_changed"}
            created = not sessions.active
            with provider.prepare_preview(view.resolution):
                lease = await sessions.acquire_session_lease(
                    CHILD, preview=True, for_task=view.forTask, cancel_event=stop
                )
            attached = False
            try:
                if stop.is_set():
                    return {"code": "login_cancelled"}
                applied = await provider.preview_command(
                    "attach",
                    owner=view.owner,
                    bounds=view.bounds,
                    attachmentId=view.attachmentId,
                )
                if applied is False:
                    return {"code": "session_changed"}
                if stop.is_set():
                    await provider.preview_command(
                        "detach", attachmentId=view.attachmentId
                    )
                    return {"code": "login_cancelled"}
                sessions.preview(CHILD, True)
                attached = True
                return {
                    "attachmentId": view.attachmentId,
                    "sessionId": lease.session.session_id,
                    "size": provider.size,
                    "adopted": provider.adopted,
                    "controlMode": sessions.control_mode(CHILD),
                }
            finally:
                lease.release(abandoned=created and not attached)
    except asyncio.CancelledError:
        if not stop.is_set():
            raise
        return {"code": "login_cancelled"}
    except TimeoutError:
        return {"code": "connect_timeout"}
    except TaskAdmissionClosed:
        return {"code": "session_app_transition"}
    except OSError:
        return {"code": "host_unavailable"}
    except SessionUnavailable as error:
        from app.execution_session.errors import SessionConflict, SessionReadyTimeout

        if isinstance(error, SessionReadyTimeout):
            return {"code": "connect_timeout"}
        if isinstance(error, SessionConflict):
            # Preserve the fixed admission reason; arbitrary provider messages stay private.
            return {
                "code": {
                    "session_closing": "session_preview_closing",
                    "local_session_mode_busy": "session_mode_unavailable",
                }.get(str(error), "busy")
            }
        code = str(error)
        return {
            "code": code
            if code.isascii() and code.isidentifier()
            else "connection_failed"
        }
    finally:
        watcher.cancel()
        try:
            await asyncio.gather(watcher, return_exceptions=True)
        finally:
            _opening_views.pop(view.attachmentId, None)
            finished.set()


class ViewUpdate(BaseModel):
    attachmentId: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    action: Literal["detach", "bounds", "volume", "window"]
    bounds: tuple[int, int, int, int] | None = None
    state: Literal["hidden", "visible", "minimized"] | None = None
    volume: int | None = Field(default=None, ge=0, le=100)


@router.post("/view")
async def update_view(view: ViewUpdate) -> dict[str, Any]:
    if view.action == "detach" and view.attachmentId is not None:
        _retired_views.retire(view.attachmentId)
        if opening := _opening_views.get(view.attachmentId):
            stop, finished = opening
            stop.set()
            await finished.wait()
    target = provider.session
    if target is None:
        return {"outcome": "absent", "attachmentId": view.attachmentId}
    applied = await provider.preview_command(
        expected=target, **view.model_dump(exclude_none=True)
    )
    if view.action == "detach" and applied and provider.session is target:
        sessions.preview(CHILD, False)
    return {
        "outcome": "applied" if applied else "stale",
        "attachmentId": view.attachmentId,
    }


class ControlModeUpdate(BaseModel):
    sessionId: int = Field(gt=0)
    mode: SessionControlMode


@router.post("/status")
async def status() -> dict[str, Any]:
    session = provider.session
    return {
        "sessionId": session.session_id if session else None,
        "controlMode": sessions.control_mode(CHILD),
        **sessions.work_status(CHILD),
    }


@router.post("/control-mode")
async def set_control_mode(update: ControlModeUpdate) -> dict[str, Any]:
    try:
        async with ChangeGate.session_operation():
            if not provider.session or provider.session.session_id != update.sessionId:
                return {"code": "session_changed"}
            await sessions.set_control_mode(CHILD, update.mode)
    except TaskAdmissionClosed:
        return {"code": "busy"}
    except (SessionUnavailable, OSError, TimeoutError):
        return {"code": "host_unavailable"}
    return await status()


class StartupGuardRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    retry: StrictBool = False


@router.post("/startup-guard")
async def startup_guard_state(request: StartupGuardRequest) -> dict[str, str]:
    if sys.platform != "win32":
        return {"state": "unsupported"}
    from app.execution_session.child_session import startup_guard
    from app.utils.windows.host import is_admin

    if request.retry and not is_admin():
        return {"state": "blocked", "code": "child_admin_required"}
    read = (
        startup_guard.recover_startup if request.retry else startup_guard.startup_status
    )
    state = await asyncio.to_thread(read)
    return {"state": state, "notice": provider.startup_notice}


@router.post("/credentials/clear")
async def clear_credentials() -> dict[str, bool | str]:
    if sys.platform != "win32":
        return {"code": "unsupported_environment"}

    from app.execution_session.child_session import credentials

    try:
        return {"cleared": await credentials.clear()}
    except credentials.CredentialError as error:
        return {"code": error.code}
    except Exception:
        return {"code": "credential_save_failed"}


class Diagnostics(BaseModel):
    repairs: (
        list[
            Literal[
                "child_enabled",
                "rdp_local_disabled",
                "term_service_disabled",
                "term_service_stopped",
            ]
        ]
        | None
    ) = None
    allowPreservePendingReboot: StrictBool = False
    undoRepair: UUID | None = None

    @model_validator(mode="after")
    def validate_operation(self):
        if self.undoRepair is not None and self.repairs is not None:
            raise ValueError("undo and repair are mutually exclusive")
        if self.allowPreservePendingReboot and not self.repairs:
            raise ValueError("preserve requires an approved repair plan")
        if self.repairs is not None and (
            not self.repairs or len(set(self.repairs)) != len(self.repairs)
        ):
            raise ValueError("repair plan must contain distinct actions")
        return self


@router.post("/diagnostics")
async def diagnostics(request: Diagnostics) -> dict[str, Any]:
    from app.core import Config

    try:
        if request.repairs is not None or request.undoRepair is not None:
            # 请求断开不能在现有操作收尾前释放会话模式占位。
            return await asyncio.shield(_change_desktop_environment(request))
        async with ChangeGate.session_operation():
            return await _inspect(request, ChildSessionProvider(), Config.work_path)
    except TaskAdmissionClosed:
        return {"code": "session_app_transition"}


async def _change_desktop_environment(request: Diagnostics) -> dict[str, Any]:
    from app.core import Config

    try:
        async with ChangeGate.session_operation():
            with sessions.rdp_environment_operation(expected_mode="desktop-session"):
                return await _inspect(request, ChildSessionProvider(), Config.work_path)
    except SessionConflict:
        return {"code": "session_mode_unavailable"}


async def _inspect(
    request: Diagnostics, inspector: ChildSessionProvider, work_path: Path
) -> dict[str, Any]:
    try:
        async with asyncio.timeout(120):
            await inspector._open()
            if request.repairs:
                return await inspector._command(
                    "repair",
                    "repair_finished",
                    approvedRepairs=request.repairs,
                    allowPreservePendingReboot=request.allowPreservePendingReboot,
                )
            if request.undoRepair is not None:
                return await inspector._command(
                    "undo_repair",
                    "undo_repair_finished",
                    recordId=request.undoRepair.hex,
                )
            result = await inspector._command("check", "diagnostics")
            return {
                "checks": result["checks"],
                "repairPlan": result["repairs"],
                "logFolder": str(work_path / "debug" / "desktop-session"),
                **{
                    key: result[key]
                    for key in ("pendingReboot", "code")
                    if key in result
                },
            }
    finally:
        await inspector._shutdown()


# 主进程串行展示注销确认。只保留最近一次手动检查，令牌不进入渲染进程。
_manual_confirmation: LogoffConfirmation | None = None


async def _unmanaged_risk() -> dict[str, Any]:
    global _manual_confirmation
    with sessions.rdp_environment_operation(expected_mode="desktop-session"):
        check = await asyncio.to_thread(LogoffConfirmation.inspect, CHILD)
    _manual_confirmation = check
    if check is None:
        return {"active": False}
    programs = check.processes.names
    return {
        "active": True,
        "activeTasks": False,
        "controlMode": None,
        "sessionToken": check.token,
        "unmanagedPrograms": None if programs is None else bool(programs),
        "unmanagedProcesses": programs or (),
    }


async def _logoff_unmanaged(check: LogoffConfirmation) -> CloseResult:
    async with ChangeGate.session_operation():
        with sessions.rdp_environment_operation(expected_mode="desktop-session"):
            return await asyncio.to_thread(check.logoff)


@router.post("/risk")
async def risk(
    scope: Literal["preview", "app", "manual"] = "preview",
) -> dict[str, Any]:
    from app.core import TaskManager

    global _manual_confirmation
    if scope == "manual":
        _manual_confirmation = None
        if not sessions.close_token(CHILD):
            if sessions.local_mode_busy():
                raise HTTPException(409, "local_session_mode_busy")
            try:
                return await _unmanaged_risk()
            except SessionConflict as error:
                raise HTTPException(409, "local_session_mode_busy") from error
            except (ImportError, AttributeError, OSError, RuntimeError) as error:
                raise HTTPException(409, "close_unverified") from error
    if scope == "app":
        occupied, active_tasks = sessions.quit_activity("local_user")
        if occupied:
            # Local-user mode and desktop clone are mutually exclusive. Keep the
            # native app prompt independent of the clone's per-window close token.
            return {
                "active": True,
                "activeTasks": active_tasks,
                "localSessionsActive": True,
                "controlMode": None,
                "unmanagedPrograms": None,
            }
    token = sessions.close_token(CHILD)
    names = await provider.unmanaged()
    if token != sessions.close_token(CHILD):
        token, names = None, None
    # 整个应用退出会同时影响队列；关闭一个预览则只关心真实租约。
    work = sessions.work_status(CHILD)
    active_tasks = bool(work["activeTasks"])
    if scope == "app":
        active_tasks |= any(
            script.info.execution_session == CHILD
            for task in TaskManager.task_info.values()
            for script in task.script_list
        )
    return {
        **work,
        "active": provider.is_active() or active_tasks,
        "activeTasks": active_tasks,
        "adopted": provider.adopted,
        "controlMode": sessions.control_mode(CHILD),
        "sessionToken": token,
        "unmanagedPrograms": None if names is None else bool(names),
        "unmanagedProcesses": names or (),
    }


@router.post("/shutdown")
async def shutdown(
    logoff: bool = False,
    source: Literal["manual", "window", "disable"] = "manual",
    sessionToken: str | None = None,
    attachmentId: str | None = None,
) -> CloseResult:
    with lifecycle_scope(
        "preview_close" if source == "window" else "manual_close"
    ) as trace:
        global _manual_confirmation
        trace.emit("session_close_requested", logoff=logoff)
        try:
            check = _manual_confirmation
            if (
                logoff
                and source in ("manual", "disable")
                and check
                and sessionToken == check.token
            ):
                _manual_confirmation = None
                # 调用端断开时仍持有互斥占位，直至 Windows 确认原登录已结束。
                return await asyncio.shield(_logoff_unmanaged(check))
            async with ChangeGate.session_operation():
                if logoff:
                    if source == "disable" and sessions.has_work(CHILD):
                        return CloseResult(False, "session_in_use")
                    # 设置页与预览均须绑定确认时的登录，不能顺带停止一个队列。
                    return await sessions.manual_logoff(CHILD, sessionToken, force=True)
                # 仅离开画面，保留后台任务和原有 MAS / 手动管理策略。
                if attachmentId and re.fullmatch(r"[0-9a-f]{32}", attachmentId):
                    # 即使登录尚未就绪，先撤销此窗口正在进入的 attach，再确认关闭。
                    ack = await update_view(
                        ViewUpdate(action="detach", attachmentId=attachmentId)
                    )
                    if ack["outcome"] not in {"applied", "absent"}:
                        return CloseResult(False, "session_changed")
                elif (
                    source == "window" or provider.session is not None or _opening_views
                ):
                    return CloseResult(False, "session_changed")
                return CloseResult(True)
        except TaskAdmissionClosed as error:
            trace.emit("session_close_rejected", reason="task_admission_closed")
            return CloseResult(False, error.reason)
        except SessionConflict as error:
            trace.emit("session_close_rejected", reason="session_conflict")
            return CloseResult(False, str(error) or "session_closing")
        except (SessionUnavailable, OSError, TimeoutError):
            return CloseResult(False, "close_unverified")
