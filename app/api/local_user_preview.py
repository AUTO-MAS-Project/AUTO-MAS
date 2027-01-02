"""本地用户预览的 Electron 内部 API，挂载于已鉴权的执行会话路由。"""

import asyncio
import platform
import sys
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, SecretStr, ValidationError

from app.core.change_drain import ChangeGate, TaskAdmissionClosed
from app.execution_session import local_preview_service as service
from app.execution_session import sessions
from app.execution_session.errors import SessionUnavailable
from app.execution_session.local_user_session.preview import (
    PreviewWindow,
    resolution_size,
)
from app.execution_session.local_user_session.provider import confirmed_takeover
from app.execution_session.local_user_session.settings import LocalChannel
from app.execution_session.types import ExecutionSessionTarget, SessionControlMode

router = APIRouter(prefix="/local-preview")
SUPPORTED = sys.platform == "win32" and platform.machine().lower() in {
    "amd64",
    "x86_64",
}


def _snapshot() -> dict[str, Any]:
    settings = sessions.local_settings()
    channels = []
    for channel in settings.channels:
        preview = service.connections.get(channel.id)
        # 只回传公开字段，兼容配置中可能存在的其它字段。
        row = channel.model_dump(include={"id", "username", "sid"})
        target = ExecutionSessionTarget(kind="local_user", channel_id=channel.id)
        row.update(sessions.work_status(target))
        if sessions.cleanup_pending(target):
            # A stopped preview process is not proof that Windows ended the login.
            row.update(phase="disconnecting", controlMode=sessions.control_mode(target))
            if preview and not preview.stop.is_set() and sessions.close_token(target):
                row["canRetryLogoff"] = True
        elif preview:
            row.update(
                phase="disconnecting"
                if preview.stop.is_set()
                else "connected"
                if preview.attached or service.sessions.close_token(preview.target)
                else "connecting",
                controlMode=sessions.control_mode(preview.target),
            )
        else:
            row["phase"] = "idle"
        channels.append(row)
    return {
        "supported": SUPPORTED,
        "mode": settings.mode,
        "busy": sessions.local_mode_busy(),
        "channels": channels,
    }


def _code(error: Exception) -> dict[str, str]:
    if isinstance(error, TaskAdmissionClosed):
        return {"code": "busy"}
    if isinstance(error, (RuntimeError, SessionUnavailable)):
        return {"code": str(error)}
    winerror = getattr(error, "winerror", None)
    return {
        "code": f"Windows {winerror}"
        if isinstance(winerror, int)
        else "local_preview_failed"
    }


@router.get("/state")
async def state() -> dict[str, Any]:
    try:
        return _snapshot()
    except SessionUnavailable as error:
        return _code(error)


@router.get("/task-options")
async def task_options() -> dict[str, list[dict[str, str]]]:
    """Only IDs and display names; a click still uses ordinary temporary dispatch admission."""
    from app.core import Config
    from app.core.task_manager import script_config_name

    return {
        "targets": [
            {"value": str(uid), "label": queue.Info.Name or str(uid)}
            for uid, queue in Config.QueueConfig.items()
        ]
        + [
            {"value": str(uid), "label": script_config_name(script) or str(uid)}
            for uid, script in Config.ScriptConfig.items()
        ]
    }


@router.get("/detect")
async def detect() -> dict[str, Any]:
    if not SUPPORTED:
        return {"code": "local_preview_unavailable"}
    from app.utils.windows.local_rdp.system import detect as detect_environment

    try:
        return await asyncio.to_thread(detect_environment)
    except Exception as error:
        return _code(error)


class RecoveryRequest(BaseModel, extra="forbid"):
    transactionId: UUID


class WrapperIniRequest(BaseModel, extra="forbid"):
    content: str


@router.post("/ini")
async def save_wrapper_ini(request: WrapperIniRequest) -> dict[str, Any]:
    if not SUPPORTED:
        return {"code": "local_preview_unavailable"}
    from app.utils.windows.local_rdp import bundled, system
    from app.utils.windows.local_rdp.recovery import StepBlocked

    def apply() -> dict[str, Any]:
        bundled.save_custom_ini(request.content)
        return system.detect()

    try:
        async with ChangeGate.session_operation():
            with sessions.rdp_environment_operation():
                return await asyncio.to_thread(apply)
    except (StepBlocked, SessionUnavailable, TaskAdmissionClosed) as error:
        return _code(error)
    except Exception:
        from app.utils import get_logger

        get_logger("本地多用户").exception("保存自定义 RDP Wrapper INI 失败")
        return {"code": "local_preview_failed"}


@router.post("/recover")
async def recover_windows(request: RecoveryRequest) -> dict[str, Any]:
    if not SUPPORTED:
        return {"code": "local_preview_unavailable"}
    # 任务自己持有宿主门禁。HTTP 等待取消时，仍按实际 Windows 操作收尾。
    return await asyncio.shield(_run_recovery(request.transactionId))


@router.post("/unlock")
async def unlock_windows() -> dict[str, Any]:
    if not SUPPORTED:
        return {"code": "local_preview_unavailable"}
    return await asyncio.shield(_run_unlock())


@router.post("/uninstall")
async def uninstall_windows() -> dict[str, Any]:
    if not SUPPORTED:
        return {"code": "local_preview_unavailable"}
    return await asyncio.shield(_run_uninstall())


async def _run_uninstall() -> dict[str, Any]:
    from app.utils.windows.local_rdp.recovery import StepBlocked
    from app.utils.windows.local_rdp.restore import uninstall
    from app.utils.windows.local_rdp.system import detect as detect_environment

    try:
        async with ChangeGate.session_operation():
            with sessions.rdp_environment_operation():
                current = await asyncio.to_thread(detect_environment)
                if (
                    current.get("externallyManaged")
                    or current.get("recoveryOwnership") != "auto-mas"
                    or not current.get("deployedTransactionId")
                ):
                    raise StepBlocked("rdp_not_managed_by_auto_mas")
                outcome = await asyncio.to_thread(uninstall)
        return {
            "state": outcome["state"],
            "transactionId": outcome.get("transactionId"),
            "detection": await asyncio.to_thread(detect_environment),
        }
    except (StepBlocked, SessionUnavailable, TaskAdmissionClosed) as error:
        return _code(error)
    except Exception:
        from app.utils import get_logger

        get_logger("本地多用户").exception("RDP 卸载失败")
        return {"code": "rdp_uninstall_failed"}


async def _run_unlock() -> dict[str, Any]:
    from app.utils.windows.local_rdp.recovery import StepBlocked
    from app.utils.windows.local_rdp.system import detect as detect_environment
    from app.utils.windows.local_rdp.unlock import unlock

    try:
        async with ChangeGate.session_operation():
            with sessions.rdp_environment_operation():
                outcome = await asyncio.to_thread(unlock)
        if outcome.get("error"):
            return {
                "state": outcome["state"],
                "transactionId": outcome["transactionId"],
                "error": outcome["error"],
                "detection": await asyncio.to_thread(detect_environment),
            }
        return {
            "state": outcome["state"],
            "transactionId": outcome.get("transactionId"),
            "detection": await asyncio.to_thread(detect_environment),
        }
    except (StepBlocked, SessionUnavailable, TaskAdmissionClosed) as error:
        return _code(error)
    except Exception:
        from app.utils import get_logger

        get_logger("本地多用户").exception("RDP 解锁失败")
        return {"code": "rdp_unlock_failed"}


async def _run_recovery(transaction: UUID) -> dict[str, Any]:
    from app.utils.windows.local_rdp.recovery import PENDING_STATES, StepBlocked
    from app.utils.windows.local_rdp.restore import recover
    from app.utils.windows.local_rdp.system import detect as detect_environment

    try:
        async with ChangeGate.session_operation():
            with sessions.rdp_environment_operation():
                current = await asyncio.to_thread(detect_environment)
                if current.get("externallyManaged") or current.get(
                    "recoveryOwnership"
                ) not in (
                    "auto-mas",
                    "windows",
                ):
                    raise StepBlocked("rdp_recovery_ownership_unverified")
                pending = current.get("pendingRecovery") or {}
                if pending.get("state") not in PENDING_STATES or pending.get(
                    "transactionId"
                ) != str(transaction):
                    raise StepBlocked("transaction_not_uniquely_recoverable")
                outcome = await asyncio.to_thread(recover, transaction)
        return {
            "state": outcome["state"],
            "detection": await asyncio.to_thread(detect_environment),
        }
    except (StepBlocked, SessionUnavailable, TaskAdmissionClosed) as error:
        return _code(error)
    except Exception:
        from app.utils import get_logger

        get_logger("本地多用户").exception("RDP 事务恢复失败，编号={}", transaction)
        return {"code": "rdp_recovery_failed"}


@router.get("/accounts")
async def accounts() -> dict[str, Any]:
    if not SUPPORTED:
        return {"code": "local_preview_unavailable"}
    from app.utils.windows.local_rdp.accounts import scan

    try:
        return await asyncio.to_thread(scan)
    except Exception as error:
        return _code(error)


class BindAccount(BaseModel, extra="forbid", strict=True):
    username: str = Field(min_length=1, max_length=256)
    password: SecretStr = Field(min_length=1, max_length=512)
    create: bool
    grantAccess: bool
    grantAdmin: bool = False


@router.post("/accounts")
async def bind_account(request: Request) -> dict[str, Any]:
    if not SUPPORTED:
        return {"code": "local_preview_unavailable"}
    from app.config import ConfigAggregateError, config_manager
    from app.core import Config
    from app.utils.windows.local_rdp.accounts import add

    try:
        # 自行校验请求，避免 FastAPI 的校验错误将输入密码放入响应。
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 8192:
                return {"code": "local_account_input_invalid"}
            body.extend(chunk)
        input = BindAccount.model_validate_json(body)
        if not input.grantAccess:
            return {"code": "local_account_input_invalid"}
    except ValidationError:
        return {"code": "local_account_input_invalid"}

    async def bind(channels: list[LocalChannel]) -> LocalChannel:
        async with config_manager.execution_gate():
            setting = Config.setting
            if setting.persist_blocked is not None or setting.is_locked:
                raise RuntimeError("无法保存 Windows 登录凭据，请重试")
            previous = setting.WindowsCredentials.LocalRdp
            account = add(
                {**input.model_dump(), "password": input.password.get_secret_value()}
            )
            await setting.commit()
            try:
                await config_manager.flush()
            except ConfigAggregateError:
                # flush 会保存所有配置。仅在全局设置未落盘时撤回，避免后台重试写入新密码。
                if not config_manager.is_persisted(setting):
                    setting.WindowsCredentials.LocalRdp = previous
                    await setting.commit()
                    raise
        existing = next(
            (channel for channel in channels if channel.sid == account["sid"]), None
        )
        if existing:
            return existing.model_copy(update={"username": account["username"]})
        return LocalChannel(
            id=uuid4().hex, username=account["username"], sid=account["sid"]
        )

    try:
        async with ChangeGate.session_operation():
            await sessions.bind_local_channel(bind)
        return _snapshot()
    except Exception as error:
        return _code(error)


class PreviewRequest(BaseModel, extra="forbid"):
    id: Annotated[str, Field(min_length=1, max_length=128)]
    requestId: UUID


class AttachPreview(PreviewRequest):
    resumeFrom: UUID | None = None
    existingOnly: bool = False
    hwnd: str = Field(pattern=r"^[1-9][0-9]{0,19}$")
    parentPid: int = Field(gt=0, le=0x7FFFFFFF)
    resolution: Literal["1080p", "1440p", "primary"] = "1080p"


async def _watch_disconnect(request: Request, stop: asyncio.Event) -> None:
    while (await request.receive())["type"] != "http.disconnect":
        pass
    stop.set()


@router.post("/attach")
async def attach(view: AttachPreview, request: Request) -> dict[str, Any]:
    if not SUPPORTED:
        return {"code": "local_preview_unavailable"}
    stop = asyncio.Event()
    watcher = asyncio.create_task(_watch_disconnect(request, stop))
    try:
        width, height = await asyncio.to_thread(resolution_size, view.resolution)
        async with ChangeGate.session_operation():
            await service.attach(
                view.id,
                view.requestId,
                PreviewWindow(view.hwnd, view.parentPid, width, height),
                stop,
                resume_from=view.resumeFrom,
                existing_only=view.existingOnly,
            )
        return {**_snapshot(), "size": [width, height]}
    except asyncio.CancelledError:
        if not stop.is_set():
            raise
        return {"code": "local_preview_cancelled"}
    except Exception as error:
        return _code(error)
    finally:
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)


@router.post("/detach")
async def detach(view: PreviewRequest) -> dict[str, Any]:
    try:
        await service.detach(view.id, view.requestId)
        return {**_snapshot(), "detachedRequestId": str(view.requestId)}
    except SessionUnavailable as error:
        return _code(error)


class PreviewClose(PreviewRequest):
    mode: Literal["logoff"]


@router.post("/close")
async def close(view: PreviewClose) -> dict[str, Any]:
    try:
        async with ChangeGate.session_operation():
            preview = service.get(view.id, view.requestId)
            if preview is None:
                return {"code": "session_changed"}
            await service.logoff(view.id, view.requestId)
        return _snapshot()
    except (SessionUnavailable, TaskAdmissionClosed) as error:
        return _code(error)


class ChannelLogoffTarget(BaseModel, extra="forbid"):
    id: Annotated[str, Field(min_length=1, max_length=128)]


class ChannelLogoff(ChannelLogoffTarget):
    sessionToken: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]


@router.post("/logoff-target")
async def logoff_target(view: ChannelLogoffTarget) -> dict[str, Any]:
    # 预览分离后通道仍可在线，确认目标绑定到会话本身。
    preview = service.connections.get(view.id)
    if not preview or preview.stop.is_set():
        return {"code": "session_changed"}
    token = sessions.close_token(preview.target)
    if not token:
        return {"code": "session_changed"}
    if sessions.in_use(preview.target):
        return {"code": "session_in_use"}
    return {
        "username": preview.channel.username,
        "sessionToken": token,
        **sessions.work_status(preview.target),
    }


@router.post("/logoff")
async def logoff_channel(view: ChannelLogoff) -> dict[str, Any]:
    try:
        async with ChangeGate.session_operation():
            preview = service.connections.get(view.id)
            if not preview or preview.stop.is_set():
                return {"code": "session_changed"}
            target = preview.target
            result = await sessions.manual_logoff(target, view.sessionToken)
            if not result.closed:
                return {"code": result.reason or "close_unverified"}
        return _snapshot()
    except (SessionUnavailable, TaskAdmissionClosed) as error:
        return _code(error)


class PreviewControl(PreviewRequest):
    mode: SessionControlMode
    confirmAdopted: bool = Field(default=False, strict=True)


@router.post("/control-mode")
async def set_control_mode(view: PreviewControl) -> dict[str, Any]:
    try:
        async with ChangeGate.session_operation():
            preview = service.get(view.id, view.requestId)
            if not preview or not preview.attached or preview.stop.is_set():
                return {"code": "session_changed"}
            token = confirmed_takeover.set(
                preview if view.confirmAdopted and view.mode == "mas" else None
            )
            try:
                await sessions.set_control_mode(preview.target, view.mode)
            finally:
                confirmed_takeover.reset(token)
        return _snapshot()
    except (SessionUnavailable, TaskAdmissionClosed) as error:
        return _code(error)
