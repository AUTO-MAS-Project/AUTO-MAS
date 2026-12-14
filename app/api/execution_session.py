"""执行会话配置选项。"""

from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, SecretStr

from app.execution_session import child_provider, sessions
from app.execution_session.child_session.provider import LoginReply
from app.execution_session.errors import SessionUnavailable
from app.execution_session.types import AuthMode
from app.models.schema import ComboBoxItem, ComboBoxOut, OutBase
from app.utils.remote_origin import is_remote_request

# TODO(#2550)：远程 Web 的操作权限待定，暂不加入远程网关白名单。
router = APIRouter(prefix="/api/execution-session", tags=["ExecutionSession"])


@router.get("/options", response_model=ComboBoxOut)
async def execution_session_options(
    scope: Literal["script", "queue_item"],
) -> ComboBoxOut:
    """只枚举已注册的通道，不触发连接。"""
    return ComboBoxOut(
        data=[
            ComboBoxItem(label=option.label, value=option.value)
            for option in sessions.options(queue_item=scope == "queue_item")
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
