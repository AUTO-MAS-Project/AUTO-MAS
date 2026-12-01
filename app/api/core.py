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
import os
from contextlib import suppress
from typing import (
    Literal,
    Optional,
)

from fastapi import APIRouter, FastAPI, HTTPException, Request, Response, WebSocket
from pydantic import (
    BaseModel,
    Field,
)

from app.core import (
    MCP,
    Commands,
    Config,
    Dispatcher,
    MainConnection,
    MainTimer,
    Notify,
    Power,
    Publisher,
    ShutdownCoordinator,
    Startup,
    TaskManager,
)
from app.core.ws import protocol
from app.models.schema import McpStatusData, OutBase
from app.utils import get_logger, is_supervised, should_preserve_backend

router = APIRouter(prefix="/api/core", tags=["核心信息"])
logger = get_logger("DEV")


class WebSocketMetaOut(BaseModel):
    """前端协商主 WebSocket 链接时使用的元信息。"""

    devMode: bool = Field(description="退出前端时是否保留非托管的开发后端")
    wsPath: str = Field(default="/api/core/ws", description="主 WebSocket 路径")


class McpStatusOut(OutBase):
    data: McpStatusData


class McpRetryOut(McpStatusOut):
    accepted: bool = Field(description="仅表示已受理加载，成功以 data.state=ready 为准")


# AUTO-MAS-Runtime 健康检查协议版本：固定返回后端自身支持的版本，不回显监督器注入值，
# 协议升级后只有如此监督器才能检出版本不兼容。
HEALTH_PROTOCOL_VERSION = 1


class BackendHealthOut(BaseModel):
    """后端核心服务与后台初始化状态。"""

    ready: bool = Field(description="核心 API 是否可用")
    backgroundStatus: str = Field(description="后台初始化状态")
    businessStatus: str = Field(
        description="插件与业务初始化状态；完成前不得放行自动任务"
    )
    businessMessage: str | None = Field(
        default=None, description="当前插件或配置初始化步骤"
    )
    backgroundError: str | None = Field(default=None, description="后台初始化失败原因")
    backgroundWarnings: list[str] = Field(
        default_factory=list,
        description="后台初始化中失败但不影响就绪的可选步骤，每项为「步骤名（异常）」",
    )
    protocol: int = Field(description="后端自身支持的健康检查协议版本")
    version: str = Field(description="后端版本号")
    commit: str = Field(description="后端所在提交哈希，未受监督或监督器未注入时为空")
    startupActivation: Literal["pending", "active", "closed"] | None = Field(
        default=None, description="自动业务是否已由监督器放行"
    )


def _resolve_injected_identity(env_name: str) -> str | None:
    """受监督时读取监督器注入的期望身份值。

    未受监督、或对应环境变量缺失/为空字符串时返回 None，交由调用方回退默认值。
    """

    if not is_supervised():
        return None
    return os.getenv(env_name, "") or None


@router.get(
    "/health",
    summary="获取后端就绪状态",
    response_model=BackendHealthOut,
    status_code=200,
)
async def get_health(request: Request, response: Response) -> BackendHealthOut:
    """返回核心 API 与后台初始化状态，供 AUTO-MAS-Runtime 等外部监督器判定就绪与身份。

    version/commit 受监督且监督器注入了期望值时原样回显，否则分别回退到本地版本号
    与空字符串；commit 不通过 Git 推断，只能来自监督器注入。
    """

    if ShutdownCoordinator.desktop_instance:
        response.headers["X-Auto-Mas-Instance"] = ShutdownCoordinator.desktop_instance
    status = getattr(request.app.state, "background_status", "starting")
    # deferred 模式先确认核心接口身份，再由桌面等待业务准备并放行；下载插件不占
    # Runtime 的核心健康期限，业务状态单独报告，不能据此提前启动任务。
    core_ready = Startup.status == "pending" and status in ("starting", "running")
    return BackendHealthOut(
        ready=True,
        backgroundStatus="ready" if core_ready else status,
        businessStatus=status,
        businessMessage=getattr(request.app.state, "business_message", None),
        backgroundError=getattr(request.app.state, "background_error", None),
        backgroundWarnings=list(
            getattr(request.app.state, "background_warnings", None) or []
        ),
        protocol=HEALTH_PROTOCOL_VERSION,
        version=_resolve_injected_identity("AUTO_MAS_EXPECTED_VERSION")
        or Config.VERSION,
        commit=_resolve_injected_identity("AUTO_MAS_EXPECTED_COMMIT") or "",
        startupActivation=Startup.status,
    )


@router.post(
    "/startup/activate", response_model=BackendHealthOut, include_in_schema=False
)
async def activate_startup(request: Request, response: Response) -> BackendHealthOut:
    """监督器完成就绪与身份校验后幂等放行；不进入 MCP 工具目录。"""

    if ShutdownCoordinator.desktop_instance:
        raise HTTPException(status_code=403, detail="桌面后端由所属 Electron 进程管理")
    if request.app.state.background_status != "ready":
        raise HTTPException(status_code=409, detail="后端尚未就绪")
    try:
        Startup.activate()
    except RuntimeError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return await get_health(request, response)


@router.get("/mcp/status", summary="获取 MCP 服务状态", response_model=McpStatusOut)
async def get_mcp_status() -> McpStatusOut:
    return McpStatusOut(data=MCP.status())


@router.post("/mcp/home-painted", summary="通知首页首帧已渲染", response_model=OutBase)
async def notify_mcp_home_painted() -> OutBase:
    MCP.notify_home_painted()
    return OutBase()


@router.post(
    "/mcp/retry", summary="重新加载失败的 MCP 服务", response_model=McpRetryOut
)
async def retry_mcp() -> McpRetryOut:
    accepted = MCP.retry()
    return McpRetryOut(
        code=200 if accepted else 409,
        status="success" if accepted else "error",
        message="" if accepted else "MCP 当前状态不允许重新加载",
        accepted=accepted,
        data=MCP.status(),
    )


@router.get(
    "/ws_meta",
    summary="获取主 WebSocket 元信息",
    response_model=WebSocketMetaOut,
    status_code=200,
)
async def get_ws_meta() -> WebSocketMetaOut:
    """返回前端建立主 WebSocket 连接需要的元信息。"""

    return WebSocketMetaOut(
        devMode=should_preserve_backend(),
        wsPath="/api/core/ws",
    )


# 启动期的系统通知（配置迁移结果之类）等主连接建立后再发，否则没人收。
MainConnection.on_connect(Notify.flush_startup_notices)
MainConnection.on_connect(MainTimer.send_pending_desktop_login)
Dispatcher.register(
    protocol.ID_MAIN,
    protocol.DESKTOP_SESSION_LOGIN_FINISHED,
    MainTimer.finish_desktop_login,
)


@router.websocket("/ws")
async def connect_websocket(websocket: WebSocket):
    """主 WebSocket 端点，接入后整体交给 MainConnection 管理。"""

    if getattr(websocket.app.state, "background_status", "starting") != "ready":
        await websocket.close(code=1013, reason="业务初始化尚未完成")
        return
    await MainConnection.serve(websocket)


# 关闭流程任务由模块持有，重复 /close 请求不重复触发
_shutdown_task: Optional[asyncio.Task] = None


async def _shutdown_backend() -> None:
    """后端正常关闭收尾：完成完整清理后再通知前端可退出，最后置退出标志。"""

    # 开发模式：后端保持存活以复用（定时器等服务不拆除），
    # 只做轻量任务清理后即通知前端可退出
    if should_preserve_backend():
        try:
            await TaskManager.stop_task("ALL")
            with suppress(RuntimeError):
                await Power.cancel_power_task()
        except Exception as error:
            logger.opt(exception=True).error(
                "开发模式轻量清理失败，取消发送退出信号: "
                f"{type(error).__name__}: {error}"
            )
            return
        await Publisher.send(id=protocol.ID_MAIN, type=protocol.BACKEND_SHUTDOWN_READY)
        logger.warning("后端开发模式下忽略退出请求，仅完成任务清理")
        return

    # 执行完整 teardown（任务/定时器/遥测等），失败则不发送完成信号，
    # 避免前端在清理未完成时就认为可以退出
    try:
        await ShutdownCoordinator.run_teardown()
    except Exception as e:
        logger.opt(exception=True).error(
            f"后端清理失败，取消发送退出信号: {type(e).__name__}: {e}"
        )
        return

    # 清理完成后通过主 WS 通知前端可以退出
    await Publisher.send(id=protocol.ID_MAIN, type=protocol.BACKEND_SHUTDOWN_READY)

    if Config.server is not None:
        Config.server.should_exit = True


def handle_desktop_command(app: FastAPI, commands: bytes) -> None:
    """处理私有管道中的控制命令，同时收到放行与退出时优先退出。"""
    if b"Q" in commands:
        request_backend_close(desktop_owner=True)
    elif (
        b"A" in commands
        and app.state.background_status == "ready"
        and Startup.status == "pending"
    ):
        Startup.activate()


def request_backend_close(*, desktop_owner: bool = False) -> OutBase:
    """公开请求和桌面管道在同一处裁定关闭权限并启动幂等清理。"""
    global _shutdown_task

    if ShutdownCoordinator.desktop_instance and not desktop_owner:
        return OutBase(
            code=403, status="error", message="桌面后端由所属 Electron 进程管理"
        )

    if _shutdown_task is not None and not _shutdown_task.done():
        return OutBase(message="关闭流程已在进行中")

    _shutdown_task = asyncio.create_task(_shutdown_backend())

    def _on_done(task: asyncio.Task) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error(f"关闭流程异常: {type(exc).__name__}: {exc}")

    _shutdown_task.add_done_callback(_on_done)
    return OutBase()


@Commands.register("core.close")
async def close_command() -> OutBase:
    return request_backend_close()


@router.post(
    "/close",
    summary="关闭后端程序",
    response_model=OutBase,
    status_code=200,
)
async def close() -> OutBase:
    """关闭后端程序：启动清理流程，完成后经主 WS 发送 backend.shutdown.ready"""

    result = request_backend_close()
    if result.code != 200:
        raise HTTPException(status_code=result.code, detail=result.message)
    return result
