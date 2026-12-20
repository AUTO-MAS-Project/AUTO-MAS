"""执行会话配置选项。"""

from dataclasses import replace
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, SecretStr

from app.execution_session import ExecutionSessionSpec, child_provider, sessions
from app.execution_session.child_session.provider import LoginReply
from app.execution_session.errors import SessionUnavailable
from app.execution_session.types import AuthMode, ExecutionSessionOption
from app.models.config import ScriptEntry
from app.models.schema import OutBase
from app.models.task import TaskMode
from app.utils.remote_origin import is_remote_request

# TODO(#2550)：远程 Web 的操作权限待定，暂不加入远程网关白名单。
router = APIRouter(prefix="/api/execution-session", tags=["ExecutionSession"])


class SessionOptionsOut(OutBase):
    data: list[ExecutionSessionOption]


@router.get("/options", response_model=SessionOptionsOut)
async def execution_session_options(
    scope: Literal["script", "queue_item"],
    scriptId: UUID | None = None,
    mode: TaskMode | None = None,
) -> SessionOptionsOut:
    """列出稳定的会话目录并标注所选托管当前可选的通道；不连接、也不修改配置。"""
    from app.core import Config
    from app.execution_session.temporary import query_task_reason

    # 旧原生配置／查看没有宿主持久化契约，始终仅在主桌面打开。
    if scope == "script" and mode in (TaskMode.SCRIPT_CONFIG, TaskMode.SCRIPT_VIEW):
        return SessionOptionsOut(data=[ExecutionSessionOption("main", "主桌面")])

    entry = Config.ScriptConfig.get(scriptId) if scriptId is not None else None
    options = sessions.options(queue_item=scope == "queue_item")
    remote: dict[str, bool] = {}
    for option in options:
        if option.value in ("main", "inherit"):
            continue
        remote[option.value] = (
            option.disabled
            or entry is None
            or (
                await query_task_reason(
                    entry, ExecutionSessionSpec.resolve(option.value)
                )
                is not None
            )
        )
    disabled = dict(remote)
    if scope == "queue_item" and isinstance(entry, ScriptEntry):
        saved = ExecutionSessionSpec.resolve(entry.execution_session.target)
        if saved.kind != "main":
            settings = sessions.configured_settings()
            disabled["inherit"] = not (
                settings is not None and settings.mode_stale(saved)
            ) and remote.get(saved.ref, True)
    return SessionOptionsOut(
        data=[
            replace(option, disabled=disabled.get(option.value, False))
            for option in options
        ]
    )


class PromptReply(BaseModel):
    id: str
    action: Literal["cancel", "login", "takeover"]
    password: SecretStr | None = None
    authMode: AuthMode | None = None
    approveCredssp: bool = False


@router.post("/respond")
async def respond(request: Request, reply: PromptReply) -> OutBase:
    from .dispatch import _local_node_reader

    if is_remote_request() or not _local_node_reader(request):
        raise HTTPException(403, "仅限本机操作")
    current = child_provider.prompt
    if not current or current["id"] != reply.id:
        return OutBase(code=409, status="error", message="该连接请求已结束")
    response: LoginReply | str | None
    if reply.action == "cancel":
        response = None
    elif reply.action == "takeover" and current["state"] == "waiting_takeover":
        response = ""
    elif reply.action == "login" and current["state"] == "waiting_auth":
        password = (
            reply.password.get_secret_value() if reply.password is not None else None
        )
        if reply.authMode is None and password is None:
            raise HTTPException(400, "缺少登录方式")
        mode: AuthMode = reply.authMode or ("password" if password else "passwordless")
        if (mode == "password") != bool(password) or (
            reply.approveCredssp and mode != "credssp"
        ):
            raise HTTPException(400, "登录方式与凭据不符")
        response = LoginReply(
            authMode=mode,
            password=password if mode == "password" else None,
            approveCredssp=reply.approveCredssp,
        )
    else:
        raise HTTPException(400, "与当前请求不符")
    try:
        child_provider.respond(reply.id, response)
    except SessionUnavailable as error:
        return OutBase(code=409, status="error", message=str(error))
    return OutBase()
