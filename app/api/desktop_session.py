"""仅供本机 Electron 预览外壳使用的命令。远程 Web 暂不开放。"""

import asyncio
import sys
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, Field, StrictBool, model_validator

from app.core.change_drain import ChangeGate, TaskAdmissionClosed
from app.core.local_control_auth import CONTROL_HEADER, authenticated
from app.execution_session import child_provider as provider
from app.execution_session import sessions
from app.execution_session.child_session.provider import ChildSessionProvider
from app.execution_session.errors import SessionUnavailable
from app.execution_session.temporary import CHILD, launch, preview
from app.execution_session.types import CloseResult, SessionControlMode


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


def install_control(app: FastAPI) -> None:
    app.include_router(router)


class TemporaryStart(BaseModel):
    targets: list[UUID] = Field(min_length=1, max_length=100)
    preview: bool = False
    confirmedMain: set[tuple[UUID, UUID]] = Field(default_factory=set)
    mainOnly: bool = False


@router.post("/temporary")
async def temporary_start(selection: TemporaryStart) -> dict[str, Any]:
    from app.core import Config
    from app.core.task_manager import script_config_name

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
                row["items"] = [
                    dict(
                        itemId=str(item.item_id),
                        scriptId=str(item.script_id),
                        label=f"{row['label']} · {item.label}"
                        if queue is not None
                        else item.label,
                        reason=item.reason,
                    )
                    for item in await preview(uid)
                ]
            else:
                ChangeGate.check_accepting()
                task = await launch(
                    uid, selection.confirmedMain, main_only=selection.mainOnly
                )
                if task is None:
                    row["code"] = "unsupported_target"
                else:
                    row["taskId"] = str(task)
                    if selection.mainOnly:
                        row["executionSession"] = "main"
        except TaskAdmissionClosed as e:
            row.update(code="dispatch_failed", reason=e.reason)
        except (ValueError, RuntimeError):
            row["code"] = "dispatch_failed"
    return {"results": results}


class View(BaseModel):
    owner: int = Field(gt=0)
    bounds: tuple[int, int, int, int]
    resolution: Literal["primary", "1080p", "1440p"]
    forTask: bool = False


async def _watch_preview_disconnect(request: Request, stop: asyncio.Event) -> None:
    while (await request.receive())["type"] != "http.disconnect":
        pass
    stop.set()


@router.post("/attach")
async def attach(view: View, request: Request) -> dict[str, Any]:
    stop = asyncio.Event()
    watcher = asyncio.create_task(_watch_preview_disconnect(request, stop))
    try:
        async with ChangeGate.session_operation():
            created = not sessions.active
            with provider.prepare_preview(view.resolution):
                lease = await sessions.acquire_session_lease(
                    CHILD, preview=True, for_task=view.forTask, cancel_event=stop
                )
            attached = False
            try:
                if stop.is_set():
                    return {"code": "login_cancelled"}
                await provider.preview_command(
                    "attach", owner=view.owner, bounds=view.bounds
                )
                if stop.is_set():
                    await provider.preview_command("detach")
                    return {"code": "login_cancelled"}
                sessions.preview(CHILD, True)
                attached = True
                return {
                    "sessionId": lease.session.session_id,
                    "size": provider.size,
                    "adopted": provider.adopted,
                    "controlMode": sessions.control_mode(CHILD),
                    "idleClosePolicy": sessions.idle_close_policy(CHILD),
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
        return {"code": "busy"}
    except OSError:
        return {"code": "host_unavailable"}
    except SessionUnavailable as error:
        from app.execution_session.errors import SessionConflict, SessionReadyTimeout

        if isinstance(error, SessionReadyTimeout):
            return {"code": "connect_timeout"}
        if isinstance(error, SessionConflict):
            return {"code": "busy"}
        code = str(error)
        return {
            "code": code
            if code.isascii() and code.isidentifier()
            else "connection_failed"
        }
    finally:
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)


class ViewUpdate(BaseModel):
    action: Literal["detach", "bounds", "volume", "window"]
    bounds: tuple[int, int, int, int] | None = None
    state: Literal["hidden", "visible", "minimized"] | None = None
    volume: int | None = Field(default=None, ge=0, le=100)


@router.post("/view")
async def update_view(view: ViewUpdate) -> dict[str, Any]:
    try:
        if provider.session:
            await provider.preview_command(**view.model_dump(exclude_none=True))
    finally:
        if view.action == "detach":
            sessions.preview(CHILD, False)
    return {}


class ControlModeUpdate(BaseModel):
    sessionId: int = Field(gt=0)
    mode: SessionControlMode


@router.post("/status")
async def status() -> dict[str, Any]:
    session = provider.session
    return {
        "sessionId": session.session_id if session else None,
        "controlMode": sessions.control_mode(CHILD),
        "idleClosePolicy": sessions.idle_close_policy(CHILD),
        "activeTasks": sessions.in_use(CHILD),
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


@router.post("/credentials/clear")
async def clear_credentials() -> dict[str, bool | str]:
    from app.core import Config

    if sys.platform != "win32":
        return {"code": "unsupported_environment"}

    from app.execution_session.child_session import credentials

    def clear_current() -> bool:
        account, _ = credentials.current_identity()
        return credentials.clear(credentials.credential_path(Config.work_path), account)

    try:
        return {"cleared": await asyncio.to_thread(clear_current)}
    except credentials.CredentialError as error:
        return {"code": error.code}
    except OSError:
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

    async with ChangeGate.session_operation():
        return await _inspect(request, ChildSessionProvider(), Config.work_path)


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


@router.post("/risk")
async def risk() -> dict[str, Any]:
    from app.core import TaskManager

    names = await provider.unmanaged()
    affected = sessions.in_use(CHILD) or any(
        script.info.execution_session == CHILD
        for task in TaskManager.task_info.values()
        for script in task.script_list
    )
    return {
        "active": provider.is_active() or affected,
        "activeTasks": affected,
        "adopted": provider.adopted,
        "controlMode": sessions.control_mode(CHILD),
        "idleClosePolicy": sessions.idle_close_policy(CHILD),
        "unmanagedPrograms": None if names is None else bool(names),
        "unmanagedProcesses": names or (),
    }


@router.post("/shutdown")
async def shutdown(logoff: bool = False) -> CloseResult:
    from app.core import TaskManager
    from app.execution_session.errors import SessionConflict

    try:
        with sessions.seal(CHILD):
            provider.cancel_prompt()
            await TaskManager.stop_session(CHILD)
            return await sessions.request_close(
                CHILD, mode="logoff" if logoff else "disconnect", force=True
            )
    except SessionConflict as error:
        return CloseResult(False, str(error) or "session_closing")
