"""下载传输管理接口；应用退出 ALL 仅由宿主调用。"""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel, Field, model_validator

from app.config import config_manager
from app.core import Config
from app.core.downloads import Downloads
from app.models.schema import DownloadRequest, DownloadSnapshot, OutBase
from app.utils import get_logger
from app.utils.common.fluxdown_cli import FluxdownCancelUnconfirmed

logger = get_logger("下载管理")


class DownloadAcquireIn(BaseModel):
    owner: str
    request: DownloadRequest


class DownloadReleaseIn(BaseModel):
    owner: str
    url: str | None = None
    key: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def require_reference(self) -> "DownloadReleaseIn":
        """释放必须提供原 URL 或自定义 key，避免把缺失引用视为成功释放。"""
        if self.key is None and self.url is None:
            raise ValueError("url_or_key_required")
        return self


class DownloadReferenceIn(BaseModel):
    url: str | None = None
    key: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def require_reference(self) -> "DownloadReferenceIn":
        if self.key is None and self.url is None:
            raise ValueError("url_or_key_required")
        return self

    @property
    def reference(self) -> str:
        ref = self.key if self.key is not None else self.url
        assert ref is not None
        return ref


class DownloadListIn(BaseModel):
    owner: str | None = None


class DownloadAcquireOut(OutBase):
    accepted: bool = False
    data: DownloadSnapshot | None = None


class DownloadOut(OutBase):
    data: DownloadSnapshot


class DownloadListOut(OutBase):
    data: list[DownloadSnapshot] = Field(default_factory=list)


class DownloadRateLimitIn(BaseModel):
    enabled: bool = True
    limit_kbps: int = Field(default=1024, ge=0, le=1048576)


class DownloadRateLimitOut(OutBase):
    data: dict[str, int | bool] = Field(default_factory=dict)


class MirrorProbeIn(BaseModel):
    include_mirrorchyan: bool = True


class StoragePruneIn(BaseModel):
    include_cache: bool = True
    include_baselines: bool = False


class DownloadOverviewOut(OutBase):
    data: dict[str, object] = Field(default_factory=dict)


router = APIRouter(prefix="/api/download", tags=["下载管理"])


@router.post("/request", response_model=DownloadAcquireOut)
async def request_download(body: DownloadAcquireIn) -> DownloadAcquireOut:
    """申请指定身份的下载并登记使用者，返回受理结果和当前状态；取消未确认或中心不可用时返回对应错误。"""
    try:
        accepted = Downloads.request(body.request, owner=body.owner)
        return DownloadAcquireOut(accepted=accepted, data=Downloads.query(body.request))
    except FluxdownCancelUnconfirmed:
        return DownloadAcquireOut(
            code=409, status="error", message="download_writer_unconfirmed"
        )
    except RuntimeError as error:
        return DownloadAcquireOut(code=503, status="error", message=str(error))


@router.post("/query", response_model=DownloadOut)
async def query_download(body: DownloadRequest) -> DownloadOut:
    """按自定义 key 或 URL 及文件身份查询下载，返回状态、进度及成功产物路径。"""
    return DownloadOut(data=Downloads.query(body))


@router.post("/wait", response_model=DownloadOut)
async def wait_download(body: DownloadRequest) -> DownloadOut:
    """等待指定下载结束并返回结果快照，失败或取消通过快照状态交给前端处理。"""
    return DownloadOut(data=await Downloads.wait(body))


@router.post("/list", response_model=DownloadListOut)
async def list_downloads(body: DownloadListIn) -> DownloadListOut:
    """按可选使用者筛选下载记录，返回各任务的最新状态。"""
    return DownloadListOut(data=Downloads.list(owner=body.owner))


@router.post("/release", response_model=OutBase)
async def release_download(body: DownloadReleaseIn) -> OutBase:
    """释放使用者的资源引用；自定义 key 优先于 URL，最后一次释放等待下载停写。"""
    reference = body.key if body.key is not None else body.url
    assert reference is not None
    if not await Downloads.release(reference, owner=body.owner):
        return OutBase(code=409, status="error", message="download_writer_unconfirmed")
    return OutBase()


@router.get("/overview", response_model=DownloadOverviewOut)
async def get_download_overview() -> DownloadOverviewOut:
    """全局悬浮下载中心聚合接口：一次返回全部任务、汇总速率、限速配置、镜像健康与存储占用。"""
    snapshots = Downloads.list()
    active_states = {"pending", "running", "retrying", "cancelling"}
    active = [item for item in snapshots if item.state in active_states]
    total_speed = sum(item.speed for item in active if item.state == "running")
    return DownloadOverviewOut(
        data={
            "tasks": [item.model_dump() for item in snapshots],
            "active_count": len(active),
            "total_count": len(snapshots),
            "total_speed": total_speed,
            "rate_limit": Downloads.get_prefetch_rate_limit(),
            "mirrors": Downloads.mirror_status(),
            "storage": Downloads.storage_summary(),
        }
    )


@router.post("/promote", response_model=OutBase)
async def promote_download(body: DownloadReferenceIn) -> OutBase:
    """将后台预下载任务立刻提权为前台全速下载（解除预下载限速）。"""
    if not Downloads.promote(body.reference):
        return OutBase(code=404, status="error", message="download_not_promotable")
    return OutBase()


@router.post("/cancel", response_model=OutBase)
async def cancel_download(body: DownloadReferenceIn) -> OutBase:
    """从全局下载中心安全取消指定任务并确认停写。"""
    if not await Downloads.cancel_task(body.reference):
        return OutBase(code=409, status="error", message="download_writer_unconfirmed")
    return OutBase()


@router.post("/retry", response_model=OutBase)
async def retry_download(body: DownloadReferenceIn) -> OutBase:
    """重试已失败或已取消的下载任务。"""
    if not Downloads.retry_task(body.reference):
        return OutBase(code=409, status="error", message="download_not_retryable")
    return OutBase()


@router.post("/clear-finished", response_model=DownloadOverviewOut)
async def clear_finished_downloads() -> DownloadOverviewOut:
    """清理已完成且无活跃占用的下载记录。"""
    removed = Downloads.clear_finished()
    return DownloadOverviewOut(data={"removed": removed})


@router.get("/settings", response_model=DownloadRateLimitOut)
async def get_download_settings() -> DownloadRateLimitOut:
    """读取当前后台预下载限速配置。"""
    return DownloadRateLimitOut(data=Downloads.get_prefetch_rate_limit())


@router.post("/settings", response_model=DownloadRateLimitOut)
async def update_download_settings(body: DownloadRateLimitIn) -> DownloadRateLimitOut:
    """持久化并热更新后台预下载限速配置；先落盘成功再生效，避免重启回退旧值。"""
    normalized_kbps = max(0, min(1048576, int(body.limit_kbps)))
    try:
        async with config_manager.transaction():
            await Config.setting.update(
                type(Config.setting).model_validate(
                    {
                        "download": {
                            "prefetch_rate_limit_enabled": body.enabled,
                            "prefetch_rate_limit_kbps": normalized_kbps,
                        }
                    }
                ),
                check_visibility=False,
            )
    except Exception as error:
        logger.error(f"保存预下载限速配置失败: {error}")
        return DownloadRateLimitOut(
            code=500,
            status="error",
            message=f"保存预下载限速配置失败: {error}",
            data=Downloads.get_prefetch_rate_limit(),
        )
    result = Downloads.set_prefetch_rate_limit(
        enabled=body.enabled, limit_kbps=normalized_kbps
    )
    return DownloadRateLimitOut(data=result)


@router.get("/mirrors/status", response_model=DownloadOverviewOut)
async def get_mirrors_status() -> DownloadOverviewOut:
    """返回当前网络指纹下的全部镜像指标、熔断状态与分模式推荐得分。"""
    return DownloadOverviewOut(data=Downloads.mirror_status())


@router.post("/mirrors/probe", response_model=DownloadOverviewOut)
async def probe_mirrors(body: MirrorProbeIn | None = None) -> DownloadOverviewOut:
    """触发当前网络指纹下的全镜像轻量并发测速（Mirror 酱绝不带 CDK）。"""
    include_mc = True if body is None else body.include_mirrorchyan
    outcomes = await Downloads.probe_mirrors(include_mirrorchyan=include_mc)
    return DownloadOverviewOut(
        data={
            "results": [
                {
                    "mirror_id": item.mirror_id,
                    "name": item.name,
                    "category": item.category,
                    "ok": item.ok,
                    "ttfb_ms": item.ttfb_ms,
                    "bw_bps": item.bw_bps,
                    "supports_range": item.supports_range,
                    "circuit_open": item.circuit_open,
                    "reason": item.reason,
                    "scores": item.scores,
                }
                for item in outcomes
            ],
            "status": Downloads.mirror_status(),
        }
    )


@router.get("/storage", response_model=DownloadOverviewOut)
async def get_download_storage() -> DownloadOverviewOut:
    """返回成品缓存池与共享基线池的磁盘占用汇总。"""
    return DownloadOverviewOut(data=Downloads.storage_summary())


@router.post("/storage/prune", response_model=DownloadOverviewOut)
async def prune_download_storage(body: StoragePruneIn) -> DownloadOverviewOut:
    """按需清理成品缓存池与/或共享基线池。"""
    freed = Downloads.prune_storage(
        include_cache=body.include_cache,
        include_baselines=body.include_baselines,
    )
    return DownloadOverviewOut(data={**freed, "storage": Downloads.storage_summary()})
