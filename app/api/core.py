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
from collections.abc import Iterator
from contextlib import contextmanager
from typing import (
    Literal,
)

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
)

from app.api._local_change import require_local_change_client
from app.config import config_manager
from app.core import (
    ChangeGate,
    Commands,
    Config,
    MainConnection,
    Notify,
    ShutdownCoordinator,
    Startup,
)
from app.core.change_drain import ChangeConflict, ChangePolicy
from app.core.lifecycle import ExitReason
from app.core.local_control_auth import CONTROL_HEADER, authenticated
from app.core.operation_backup import BackupSpaceError, publish_online_backup
from app.core.operation_restore import ULID
from app.models.schema import OutBase
from app.utils import get_logger, is_supervised, should_preserve_backend

router = APIRouter(prefix="/api/core", tags=["核心信息"])
logger = get_logger("DEV")


class WebSocketMetaOut(BaseModel):
    """前端协商主 WebSocket 链接时使用的元信息。"""

    devMode: bool = Field(description="退出前端时是否保留非托管的开发后端")
    wsPath: str = Field(default="/api/core/ws", description="主 WebSocket 路径")


# AUTO-MAS-Runtime 健康检查协议版本：固定返回后端自身支持的版本，不回显监督器注入值，
# 协议升级后只有如此监督器才能检出版本不兼容。
HEALTH_PROTOCOL_VERSION = 1


class MissingPackageOut(BaseModel):
    """没能就绪的必需插件，键与 T01 失败证据的 missingPackages 对齐。"""

    packageName: str | None = Field(description="发行包名")
    pluginId: str | None = Field(description="插件 ID")
    installedVersion: str | None = Field(description="当前环境里的版本，未安装时为空")
    reason: Literal[
        "not_installed", "version_mismatch", "load_failed", "not_enabled", "disabled"
    ] = Field(description="未就绪原因")
    errorType: str | None = Field(
        default=None,
        description="加载或启用失败时的异常类型名，如 ImportError；不含异常正文，原文只进日志",
    )


class BusinessFailureOut(BaseModel):
    """业务初始化失败的结算阶段；字段均有长度上限，整体远低于 64 KiB。"""

    stage: Literal["plugin_load", "config_migration", "business_start"] = Field(
        description="失败阶段：插件加载、配置迁移或业务启动"
    )
    code: str = Field(description="错误码，如 BUSINESS_REQUIRED_PLUGIN_MISSING")
    message: str = Field(description="截断后的失败摘要")
    missingPackages: list[MissingPackageOut] = Field(
        default_factory=list, description="没能就绪的必需插件，最多 16 项"
    )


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
    businessFailure: BusinessFailureOut | None = Field(
        default=None, description="业务初始化失败时的结构化阶段与缺包清单"
    )
    backgroundWarnings: list[str] = Field(
        default_factory=list,
        description="后台初始化中失败但不影响就绪的可选步骤，每项为「步骤名（异常）」",
    )
    capabilities: dict[str, int] = Field(
        default_factory=lambda: {
            "deferredBusinessStart": 1,
            "operationOnlineBackup": 1,
            "businessReadinessStages": 1,
        }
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
async def get_health(request: Request) -> BackendHealthOut:
    """返回核心 API 与后台初始化状态，供 AUTO-MAS-Runtime 等外部监督器判定就绪与身份。

    version/commit 受监督且监督器注入了期望值时原样回显，否则分别回退到本地版本号
    与空字符串；commit 不通过 Git 推断，只能来自监督器注入。
    """

    status = getattr(request.app.state, "background_status", "starting")
    # deferred 模式先确认核心接口身份，再由桌面等待业务准备并放行；下载插件不占
    # Runtime 的核心健康期限，业务状态单独报告，不能据此提前启动任务。
    failure = getattr(request.app.state, "business_failure", None)
    # 业务可能早于首次探活失败。此时核心接口仍可用，桌面需读到失败阶段和缺包清单。
    core_ready = Startup.status == "pending" and (
        status in ("starting", "running")
        or (status == "failed" and failure is not None)
    )
    return BackendHealthOut(
        ready=True,
        backgroundStatus="ready" if core_ready else status,
        businessStatus=status,
        businessMessage=getattr(request.app.state, "business_message", None),
        backgroundError=(
            None if core_ready else getattr(request.app.state, "background_error", None)
        ),
        businessFailure=(
            BusinessFailureOut.model_validate(failure.to_health())
            if failure is not None
            else None
        ),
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
async def activate_startup(request: Request) -> BackendHealthOut:
    """监督器完成就绪与身份校验后幂等放行。"""

    if request.app.state.background_status != "ready":
        raise HTTPException(status_code=409, detail="后端尚未就绪")
    try:
        Startup.activate()
    except RuntimeError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return await get_health(request)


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


async def _resume_session_prompt() -> None:
    from app.core import Publisher
    from app.core.ws import protocol
    from app.execution_session import child_provider

    if child_provider.prompt is None:
        return
    await Publisher.send(
        id=child_provider.kind,
        type=protocol.EXECUTION_SESSION_PROMPT,
        data=child_provider.prompt,
    )


MainConnection.on_connect(_resume_session_prompt)


@router.websocket("/ws")
async def connect_websocket(websocket: WebSocket):
    """主 WebSocket 端点，接入后整体交给 MainConnection 管理。"""

    if getattr(websocket.app.state, "background_status", "starting") != "ready":
        await websocket.close(code=1013, reason="业务初始化尚未完成")
        return
    await MainConnection.serve(websocket)


class ChangeOwnerIn(BaseModel):
    ownerId: str = Field(min_length=1)


class ChangeBeginIn(ChangeOwnerIn):
    policy: ChangePolicy
    instanceId: str | None = None
    leaseId: str | None = None
    deferSessionClose: bool = False


class ChangeAbortIn(ChangeOwnerIn):
    leaseId: str | None = None
    instanceId: str | None = None


class UpdateExitIn(BaseModel):
    leaseId: str = Field(min_length=1)


@contextmanager
def _change_conflicts() -> Iterator[None]:
    try:
        yield
    except ChangeConflict as error:
        raise HTTPException(
            409, detail={"reason": error.reason, "message": str(error)}
        ) from error


async def _require_change_control_token(request: Request) -> None:
    if not authenticated(request.headers.get(CONTROL_HEADER)):
        raise HTTPException(403, detail="仅允许已验证的桌面客户端控制环境变更")


change_router = APIRouter(
    prefix="/change-drain",
    include_in_schema=False,
    dependencies=[Depends(require_local_change_client)],
)


@change_router.get("")
async def change_snapshot() -> dict[str, object]:
    return ChangeGate.snapshot()


@change_router.post("/begin", dependencies=[Depends(_require_change_control_token)])
async def begin_change(body: ChangeBeginIn) -> dict[str, object]:
    with _change_conflicts():
        if body.instanceId is not None and body.instanceId != ChangeGate.instance_id:
            raise ChangeConflict("instance_changed", "后端已重新启动，请重新预检")
        current = ChangeGate.active
        if body.leaseId is not None and (
            current is None or current.lease_id != body.leaseId
        ):
            raise ChangeConflict("change_in_progress", "本轮升级的封口已失效")
        ChangeGate.begin(body.ownerId, body.policy)
    return ChangeGate.snapshot(close_sessions=not body.deferSessionClose)


@change_router.post("/stop", dependencies=[Depends(_require_change_control_token)])
async def stop_change(body: ChangeOwnerIn) -> dict[str, object]:
    with _change_conflicts():
        ChangeGate.upgrade_to_stop(body.ownerId)
    return ChangeGate.snapshot()


@change_router.post("/abort", dependencies=[Depends(_require_change_control_token)])
async def abort_change(body: ChangeAbortIn) -> dict[str, object]:
    from app.core.plugin.batch_lifecycle import cancel_reserved

    if body.instanceId == ChangeGate.instance_id:
        await cancel_reserved(body.ownerId, body.leaseId)
    with _change_conflicts():
        if body.instanceId is not None:
            if body.instanceId != ChangeGate.instance_id:
                raise ChangeConflict("instance_changed", "后端已重新启动")
            # begin 回执可能丢失。只撤销这次封口，不查询会推进分身关闭的排空快照。
            if ChangeGate.active is not None:
                # 由持有者和租约校验拒绝过期取消。无活动租约时允许重放已成功的取消。
                await ChangeGate.abort_online(body.ownerId, body.leaseId)
            if not ChangeGate.accepting:
                raise ChangeConflict("admission_closed", "后端尚未恢复接单")
            return {
                "instanceId": body.instanceId,
                "releasedOwnerId": body.ownerId,
                "accepting": True,
            }
        await ChangeGate.abort_online(body.ownerId, body.leaseId)
    return ChangeGate.snapshot()


@change_router.post(
    "/prepare-update-exit", dependencies=[Depends(_require_change_control_token)]
)
async def prepare_update_exit(body: UpdateExitIn) -> OutBase:
    with _change_conflicts():
        if ShutdownCoordinator.owner_handoff:
            # 同一活动租约下先完成分身收尾；受管 Runtime 的无请求体 /close
            # 之后直接采用已预检的 update_restart 意图，不再另存一份状态。
            ChangeGate.check_update_exit(body.leaseId)
            await ShutdownCoordinator.prepare_quit("update_restart")
        else:
            ChangeGate.prepare_update_exit(body.leaseId)
    return OutBase()


@contextmanager
def _backup_conflicts() -> Iterator[None]:
    try:
        yield
    except ChangeConflict as error:
        raise HTTPException(
            409, detail={"code": error.reason.upper(), "canSafelyResume": False}
        ) from error


class ChangeBackupIn(ChangeOwnerIn):
    leaseId: str | None = None
    planDigest: str | None = None
    operationId: str = Field(pattern=f"^{ULID.pattern}$")
    instanceId: str = Field(min_length=1)


class BatchLifecycleIn(ChangeBackupIn):
    action: Literal["preview", "check", "execute"]
    lock: str = Field(pattern=r"^[0-9a-f]{64}$")
    targets: dict[str, str]
    removals: list[str]
    installs: dict[str, str]
    digest: str | None = None


class BatchCheckOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    digest: str


class BatchCleanupOut(BaseModel):
    type: str
    uid: str
    digest: str


class BatchStepOut(BaseModel):
    name: str
    action: Literal["install", "restore", "unload", "reload", "cascade"]
    mounted: bool
    uid: str | None
    enabled: bool
    state: str | None
    version: str | None
    cleanup: list[BatchCleanupOut]


class BatchPlanOut(BatchCheckOut):
    operationId: str
    instanceId: str
    lock: str
    targets: dict[str, str]
    installs: dict[str, str]
    removals: list[str]
    items: list[BatchStepOut]
    enabled: dict[str, bool]
    running: dict[str, dict[str, str]]
    disabled: list[str]
    blockers: list[dict[str, str]] = Field(default_factory=list)


class BatchResultItemOut(BaseModel):
    name: str
    action: Literal["unload", "cascade", "reload"]
    status: Literal["pending", "checking", "started", "done", "failed"]
    unloadHook: Literal["not_mounted"] | None = None


class BatchResultOut(BatchCheckOut):
    operationId: str
    success: bool
    items: list[BatchResultItemOut]
    error: str | None = None
    cleanupErrors: list[str] = Field(default_factory=list)
    postDigest: str | None = None


def _batch_conflict(code: str, message: str) -> HTTPException:
    return HTTPException(
        409, detail={"code": code, "status": "failed", "message": message}
    )


@change_router.post(
    "/lifecycle",
    dependencies=[Depends(_require_change_control_token)],
    response_model=BatchPlanOut | BatchResultOut | BatchCheckOut,
    response_model_exclude_unset=True,
)
async def batch_lifecycle(body: BatchLifecycleIn) -> dict:
    """预览、核对与执行由同一受监督实例处理，普通前端不能跳过确认直接拆卸。"""
    from app.core.plugin.batch_lifecycle import (
        decide_batch,
        plan_batch,
        preview_blockers,
    )

    if (
        body.ownerId != f"operation:{body.operationId}"
        or body.instanceId != ChangeGate.instance_id
    ):
        raise _batch_conflict("INSTANCE_CHANGED", "插件变更后端已更换")
    try:
        current = ChangeGate.active
        if body.action != "preview" and (
            not current
            or current.owner_id != body.ownerId
            or current.lease_id != body.leaseId
            or not body.leaseId
            or not body.digest
        ):
            raise _batch_conflict("LEASE_CHANGED", "执行租约已变化")
        if body.action == "execute" and body.leaseId and body.digest:
            return await decide_batch(
                Config.work_path,
                body.operationId,
                body.leaseId,
                body.ownerId,
                body.digest,
            )
        plan = plan_batch(
            body.operationId,
            body.instanceId,
            body.lock,
            body.targets,
            body.removals,
            body.installs,
        )
        if body.action == "preview":
            if blockers := await preview_blockers(plan):
                plan["blockers"] = blockers
            return plan
        current = ChangeGate.active
        if (
            not current
            or current.owner_id != body.ownerId
            or current.lease_id != body.leaseId
            or plan["digest"] != body.digest
        ):
            raise _batch_conflict(
                "PLAN_CHANGED", "插件变更方案或租约已变化，请重新预览"
            )
        return {"digest": plan["digest"]}
    except HTTPException:
        raise
    except Exception as error:
        code = (
            "LIFECYCLE_EXECUTION_FAILED"
            if body.action == "execute"
            else "PLAN_REJECTED"
        )
        raise _batch_conflict(
            code,
            str(error) if isinstance(error, ValueError) else "无法确认插件生命周期状态",
        ) from error


@change_router.post("/backup", dependencies=[Depends(_require_change_control_token)])
async def backup_change(body: ChangeBackupIn) -> dict[str, object]:
    if (
        body.ownerId != f"operation:{body.operationId}"
        or body.instanceId != ChangeGate.instance_id
    ):
        raise HTTPException(
            409, detail={"code": "BACKUP_OWNER_MISMATCH", "canSafelyResume": False}
        )
    if body.planDigest is not None:
        from app.core.plugin.batch_lifecycle import BatchFlushError, reserve_batch
        from app.plugin.errors import PluginPrecheckError

        current = ChangeGate.active
        if (
            not current
            or not body.leaseId
            or current.lease_id != body.leaseId
            or current.owner_id != body.ownerId
        ):
            raise _batch_conflict("LEASE_CHANGED", "备份租约无效")
        try:
            return await reserve_batch(
                Config.work_path,
                body.operationId,
                body.ownerId,
                body.leaseId,
                body.planDigest,
                body.instanceId,
            )
        except BackupSpaceError as exc:
            raise _backup_space_failure(exc) from exc
        except Exception as exc:
            raise HTTPException(
                409,
                detail={
                    "code": "CONFIG_FLUSH_FAILED"
                    if isinstance(exc, BatchFlushError)
                    else "PLUGIN_BLOCKED"
                    if isinstance(exc, PluginPrecheckError)
                    else "PLAN_CHANGED"
                    if isinstance(exc, ValueError)
                    else "BATCH_BACKUP_FAILED",
                    "status": "failed",
                    "message": str(exc)
                    if isinstance(
                        exc, (ValueError, PluginPrecheckError, BatchFlushError)
                    )
                    else "无法确认插件备份状态",
                    "canSafelyResume": isinstance(
                        exc, (ValueError, PluginPrecheckError)
                    ),
                },
            ) from exc
    with _backup_conflicts(), ChangeGate.backup_window(body.ownerId):
        async with config_manager.execution_gate():
            try:
                await config_manager.flush()
            except Exception as error:
                raise HTTPException(
                    500,
                    detail={"code": "CONFIG_FLUSH_FAILED", "canSafelyResume": False},
                ) from error
            snapshot = asyncio.create_task(
                asyncio.to_thread(
                    publish_online_backup, Config.work_path, body.operationId
                )
            )
            try:
                return await asyncio.shield(snapshot)
            except BackupSpaceError as exc:
                raise _backup_space_failure(exc) from exc
            except asyncio.CancelledError:
                # Keep the gate held until the file worker has stopped using the roots.
                await snapshot
                raise
            except Exception as error:
                raise HTTPException(
                    500,
                    detail={
                        "code": "BACKUP_PUBLICATION_FAILED",
                        "canSafelyResume": True,
                    },
                ) from error


def _backup_space_failure(error: BackupSpaceError) -> HTTPException:
    return HTTPException(
        507,
        detail={
            "code": "INSUFFICIENT_DISK_SPACE",
            "message": str(error),
            "canSafelyResume": True,
        },
    )


router.include_router(change_router)


class CloseIn(BaseModel):
    reason: ExitReason = "normal"


@Commands.register("core.close")
async def _request_close(reason: ExitReason = "normal") -> OutBase:
    try:
        return await _close_response(reason)
    except ChangeConflict as error:
        return OutBase(code=409, status="error", message=str(error))


async def _close_response(
    reason: ExitReason, *, runtime_loopback: bool = False
) -> OutBase:
    accepted = await ShutdownCoordinator.request_close(
        reason,
        preserve_backend=should_preserve_backend(),
        runtime_loopback=runtime_loopback,
    )
    return OutBase() if accepted else OutBase(message="关闭流程已在进行中")


@router.post(
    "/close",
    summary="关闭后端程序",
    response_model=OutBase,
    status_code=200,
)
async def close(request: Request, body: CloseIn | None = None) -> OutBase:
    runtime_loopback = ShutdownCoordinator.owner_handoff
    if runtime_loopback:
        await require_local_change_client(request)
    if body is not None and body.reason in ("restart", "update_restart"):
        await require_local_change_client(request)
        await _require_change_control_token(request)
        # 桌面整包升级沿用 close，不改变普通关闭与既有调用方的请求模型。
        lease_id = request.headers.get("X-Mas-Change-Lease")
        if body.reason == "update_restart" and lease_id is not None:
            with _change_conflicts():
                ChangeGate.check_update_exit(lease_id)
    if (
        body is not None
        and body.reason == "update_restart"
        and ShutdownCoordinator.exit_reason is None
    ):
        if ChangeGate.active is None:
            raise HTTPException(
                409,
                detail={
                    "reason": "change_not_sealed",
                    "message": "尚未封口环境变更，无法执行更新退出。",
                },
            )
        if not ChangeGate.is_drained:
            raise HTTPException(
                409,
                detail={
                    "reason": "change_not_drained",
                    "message": "仍有任务正在执行或收尾，请等待排空后再更新重启。",
                },
            )
    reason = body.reason if body else "normal"
    if body is None and ChangeGate.active and ChangeGate.active.update_exit_prepared:
        # 旧 Runtime 的 stdin.shutdown 随后会发送无请求体的关闭请求。
        reason = "update_restart"
    with _change_conflicts():
        return await _close_response(reason, runtime_loopback=runtime_loopback)
