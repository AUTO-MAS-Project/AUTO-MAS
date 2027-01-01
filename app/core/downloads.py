"""统一下载业务：宿主传输、历史与进度，以及 URL 引用、内容身份、可查询结果和缓存管理。"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic, time
from typing import Literal
from uuid import uuid4

import httpx

from app.config import config_manager
from app.core import Config
from app.core.background_tasks import (
    BackgroundTaskGroup,
    BackgroundTaskHandle,
    BackgroundTaskManager,
    BackgroundTaskRegistry,
    BackgroundTaskState,
    TaskOutcome,
)
from app.core.download import (
    DEFAULT_GITHUB_PROBE_URL,
    ArtifactRouter,
    BaselineStore,
    MirrorHealthStore,
    MirrorProbeOutcome,
    MirrorProber,
    MirrorRegistry,
    PriorityRateLimiter,
    RuntimeMirrorBridge,
    TokenBucket,
    proxy_fingerprint,
)
from app.core.download_diagnostics import (
    describe_package,
    redact_history_error,
    safe_origin,
)
from app.execution_session.services import service as _runtime_service
from app.models.config.setting import FluxdownRecord
from app.models.schema import DownloadRequest, DownloadSnapshot
from app.services.common.update import fluxdown as _service_update_fluxdown
from app.services.common.update import transport as _service_update_transport
from app.utils import fluxdown_cli as _utils_fluxdown_cli
from app.utils import get_logger
from app.utils.common.fluxdown_cli import FluxdownCancelUnconfirmed
from app.utils.common.update_files import native_path, remove_tree

logger = get_logger("下载历史")

type Progress = Callable[[int, int, float], Awaitable[None]]
type Transfer = Callable[[DownloadRequest, Path, Progress], Awaitable[None]]


DownloadObserver = Callable[[Path, int, int, float], None]
# 下载任务在自己的作用域观察传输，不影响其他队列或手动更新。
download_observer: ContextVar[DownloadObserver | None] = ContextVar(
    "download_observer", default=None
)


download_method: ContextVar[str] = ContextVar("download_method", default="httpx")


async def _write_history(record: _utils_fluxdown_cli.FluxdownDownloadRecord) -> None:
    """串行追加历史并保留最近 50 条，复制列表后整体提交。"""
    # 读、改、提交共用配置事务，避免并发下载覆盖历史，也不持线程锁等待异步提交。
    async with config_manager.transaction():
        # 旧版本记录也去除 userinfo，避免下次保存继续保留历史代理凭据。
        history = [
            FluxdownRecord(
                **_utils_fluxdown_cli.FluxdownDownloadRecord(
                    **item.model_dump()
                ).to_dict()
            )
            for item in (Config.setting.Update.LastUpdateHistory or [])
        ]
        history.append(FluxdownRecord(**record.to_dict()))
        await Config.setting.update(
            type(Config.setting).model_validate(
                {"Update": {"LastUpdateHistory": history[-50:]}}
            ),
            check_visibility=False,
        )


async def download_file(
    url: str,
    destination: Path,
    *,
    timeout: float,
    proxy: httpx.Proxy | None = None,
    progress: _service_update_transport.DownloadProgress | None = None,
    downloader: str | None = None,
    source: str | None = None,
    http_download: _service_update_transport.BuiltinDownload | None = None,
    key: str | None = None,
    rid: str | None = None,
    content_hash: str | None = None,
    rate_limiter: PriorityRateLimiter | None = None,
) -> int:
    """复用当前任务的预下载产物，或按宿主配置传输文件；保留来源与下载器覆盖并记录历史和进度。"""
    from app.services.common.update.prefetch import copy_prefetched, prefetch_paths

    reference = key if key is not None else url
    prefetched = prefetch_paths.get().get(reference)
    if prefetched is not None and (
        key is not None or rid is not None or content_hash is not None
    ):
        # 自定义键可跨 URL、跨版本复用；复制前仍须命中本次 L2 交付的具体文件身份。
        snapshot = Downloads.query(
            DownloadRequest(url=url, key=key, rid=rid, content_hash=content_hash)
        )
        if snapshot.state != "succeeded" or snapshot.path != prefetched:
            prefetched = None
    if prefetched is not None and await copy_prefetched(reference, destination):
        size = destination.stat().st_size
        if progress is not None:
            await progress(size, size, 0.0)
        return size
    observer = download_observer.get()
    actual_method = "FluxDown"
    started_at = monotonic()
    update = Config.setting.Update
    frozen_source = source if source is not None else str(update.Source or "")
    terminal_written = False
    http_diagnostic: dict[str, object] | None = None
    original_http_download = http_download or _service_update_fluxdown._httpx_download

    async def inspect_package(path: Path) -> dict[str, object]:
        try:
            return await asyncio.to_thread(describe_package, path)
        except Exception as error:
            logger.warning(f"读取下载包诊断失败: {type(error).__name__}")
            return {"schema": 1, "availability": "inspection_failed"}

    async def write_attempt_record(
        record: _utils_fluxdown_cli.FluxdownDownloadRecord,
        *,
        http_status: int | None = None,
    ) -> None:
        nonlocal terminal_written
        record.url = safe_origin(record.url)
        record.error = redact_history_error(record.error)
        if record.status != "fluxdown_fallback":
            terminal_written = True
            if record.status == "success":
                details = (
                    http_diagnostic
                    if http_diagnostic is not None
                    else await inspect_package(destination)
                )
            else:
                details = {"schema": 1, "availability": "download_failed"}
                if http_status is not None:
                    details["http_status"] = http_status
            details.update(
                {
                    "source": frozen_source[:48] or "unknown",
                    "downloader": actual_method,
                    "phase": "download",
                }
            )
            record.diagnostic = details
        try:
            await _write_history(record)
        except Exception as error:
            logger.warning(f"写入下载历史失败: {type(error).__name__}")

    async def record_result(*, size: int, error: Exception | None = None) -> None:
        await write_attempt_record(
            _utils_fluxdown_cli.FluxdownDownloadRecord(
                url=url,
                destination=str(destination),
                size=size,
                duration_ms=int((monotonic() - started_at) * 1000),
                status="failed" if error is not None else "success",
                error=type(error).__name__ if error is not None else None,
            ),
            http_status=error.response.status_code
            if isinstance(error, httpx.HTTPStatusError)
            else None,
        )

    if observer is not None:
        original_progress = progress

        async def report(downloaded: int, total: int, speed: float) -> None:
            """向原调用方与当前任务的观察者报告进度，并隔离实际下载器上下文。"""
            if original_progress is not None:
                await original_progress(downloaded, total, speed)
            token = download_method.set(actual_method)
            try:
                observer(destination, downloaded, total, speed)
            finally:
                download_method.reset(token)

        progress = report

    async def observed_http_download(
        url: str,
        destination: Path,
        *,
        timeout: float,
        proxy: httpx.Proxy | None = None,
        progress: _service_update_transport.DownloadProgress | None = None,
    ) -> int:
        nonlocal actual_method, http_diagnostic
        actual_method = "httpx"
        if observer is not None:
            token = download_method.set(actual_method)
            try:
                observer(destination, 0, 0, 0.0)
            finally:
                download_method.reset(token)
        if (
            rate_limiter is not None
            and original_http_download is _service_update_transport.download_file
        ):
            size = await _service_update_transport.download_file(
                url,
                destination,
                timeout=timeout,
                proxy=proxy,
                progress=progress,
                rate_limiter=rate_limiter,
            )
        else:
            size = await original_http_download(
                url, destination, timeout=timeout, proxy=proxy, progress=progress
            )
        # 此时还持有目标文件锁，后续同路径重试不能替换正在检查的包。
        http_diagnostic = await inspect_package(destination)
        return size

    # 后台预下载统一走内置可动态限速传输，确保运行中开启/调整限速即时生效而非被外部 FluxDown 进程绕过
    effective_downloader = (
        "builtin"
        if rate_limiter is not None and rate_limiter.priority == "prefetch"
        else downloader
    )

    try:
        size = await _service_update_fluxdown.download_file(
            url,
            destination,
            timeout=timeout,
            proxy=proxy,
            progress=progress,
            downloader=effective_downloader,
            source=source,
            http_download=observed_http_download,
            options=_service_update_fluxdown.FluxdownOptions(
                downloader=update.Downloader,
                source=str(update.Source or ""),
                cli_path=str(update.FluxdownPath or ""),
                segments=int(update.FluxdownSegments),
                server_mode=bool(update.FluxdownServerMode),
                cli_search_dirs=(
                    Config.install_path / "res" / "fluxdown-cli",
                    Config.resource_path / "fluxdown-cli",
                ),
            ),
            write_history=write_attempt_record,
        )
    except FluxdownCancelUnconfirmed:
        # 停写归属未确认时立即交给调度，不能等待诊断或被取消覆盖。
        raise
    except Exception as error:
        if not terminal_written:
            try:
                await record_result(size=0, error=error)
            except asyncio.CancelledError:
                # 历史提交可取消，但原下载失败仍须传回调用者。
                pass
        raise
    if not terminal_written:
        await record_result(size=size)
    return size


@dataclass
class _Artifact:
    request: DownloadRequest
    path: Path
    snapshot: DownloadSnapshot
    handle: BackgroundTaskHandle[None] | None = None
    error: BaseException | None = None
    method: str = ""
    resume_request: DownloadRequest | None = None
    discard_pending: bool = False
    rate_limiter: PriorityRateLimiter | None = None


@dataclass
class _Entry:
    owners: set[str] = field(default_factory=set)
    scoped_owners: dict[str, DownloadRequest] = field(default_factory=dict)
    artifacts: dict[tuple[str, str | None, str | None], _Artifact] = field(
        default_factory=dict
    )
    retired: list[_Artifact] = field(default_factory=list)
    touched: float = field(default_factory=monotonic)


def _artifact_slot(request: DownloadRequest) -> tuple[str, str | None, str | None]:
    """构造制品缓存槽位键，严格隔离完整目标制品与依赖特定基线的 OTA 增量制品。"""
    kind, identity = request.identity
    if not request.allow_incremental or request.content_hash:
        return (kind, identity, None)
    if request.mirror_chyan is not None and request.mirror_chyan.current_version:
        return (kind, identity, f"mc:{request.mirror_chyan.current_version.strip()}")
    for hint in request.delta_hints:
        if hint.format != "full_archive":
            base_tag = hint.base_hash or hint.base_version or hint.url
            return (kind, identity, f"dh:{base_tag}")
    return (kind, identity, None)


def _lookup_artifact(
    entry: _Entry | None, request: DownloadRequest
) -> _Artifact | None:
    if entry is None:
        return None
    slot = _artifact_slot(request)
    hit = entry.artifacts.get(slot)
    if hit is not None:
        return hit
    # 增量请求可安全复用同身份的完整目标制品；全量请求或不同基线的增量请求绝不命中 ota_delta 槽位
    if slot[2] is not None:
        full_hit = entry.artifacts.get((slot[0], slot[1], None))
        if full_hit is not None and full_hit.snapshot.mode != "ota_delta":
            return full_hit
    return None


def _sha256_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _uses_v2_router(request: DownloadRequest) -> bool:
    """判断请求是否启用下载中心 v2 的智能路由与多镜像能力。"""
    return bool(
        request.allow_incremental
        or request.delta_hints
        or request.mirror_chyan is not None
        or request.extra_mirrors
        or request.expected_size is not None
        or request.downloader == "auto"
        or request.keep_as_baseline is not None
        or request.baseline_channel is not None
    )


async def _transfer(
    request: DownloadRequest,
    path: Path,
    progress: Progress,
    *,
    rate_limiter: PriorityRateLimiter | None = None,
) -> None:
    """按请求指定的下载渠道和宿主代理下载到目标文件，通过回调上报传输进度并落实后台限速。"""
    await download_file(
        request.url,
        path,
        timeout=60,
        proxy=Config.proxy,
        progress=progress,
        downloader=request.downloader or "fluxdown",
        source="",
        rate_limiter=rate_limiter,
    )


class DownloadManager:
    """受理不排队；调用方等待容量，完成消费者在结果过期前同步接管状态。"""

    def __init__(self) -> None:
        """建立下载条目、后台任务组和缓存策略的初始状态，等待宿主显式初始化。"""
        self._entries: dict[str, _Entry] = {}
        self._group: BackgroundTaskGroup | None = None
        self._background: BackgroundTaskRegistry | None = None
        self._root: Path | None = None
        self._transfer: Transfer = _transfer
        self._uses_default_transfer = True
        self._attempts = 1
        self._retry_delay = 0.0
        self._closing = False
        self._registry = MirrorRegistry()
        self._runtime_bridge: RuntimeMirrorBridge | None = None
        self._health = MirrorHealthStore()
        self._prober = MirrorProber(self._registry, self._health)
        self._baselines: BaselineStore | None = None
        self._router: ArtifactRouter | None = None
        self._prefetch_bucket = TokenBucket(limit_bps=1024 * 1024)

    def initialize(
        self,
        *,
        directory: Path,
        max_running: int,
        attempts: int,
        retry_delay: float,
        background: BackgroundTaskRegistry = BackgroundTaskManager,
        transfer: Transfer = _transfer,
    ) -> None:
        """配置缓存目录与重试策略，向背景任务管理器申请受并发限制的下载任务组。"""
        if self._group is not None:
            raise RuntimeError("下载中心已初始化")
        if attempts < 1 or retry_delay < 0:
            raise ValueError("下载重试配置无效")
        self._root = Path(native_path(directory.resolve(), force=True))
        self._root.mkdir(parents=True, exist_ok=True)
        self._attempts = attempts
        self._retry_delay = retry_delay
        self._background = background
        self._transfer = transfer
        self._uses_default_transfer = transfer is _transfer
        self._runtime_bridge = RuntimeMirrorBridge.discover(app_root=self._root)
        health_path = (
            self._runtime_bridge.health_file
            if self._runtime_bridge.available
            else self._root / "mirror_health.json"
        )
        self._health = MirrorHealthStore(health_path)
        self._prober = MirrorProber(
            self._registry,
            self._health,
            runtime_bridge=self._runtime_bridge,
        )
        baseline_mb = getattr(Config.setting.download, "baseline_cache_mb", 2048)
        self._baselines = BaselineStore(
            self._root / "baselines", max_bytes=baseline_mb * 1024**2
        )
        self._router = ArtifactRouter(
            registry=self._registry,
            health=self._health,
            prober=self._prober,
            baselines=self._baselines,
        )
        self.sync_prefetch_rate_limit_from_config()
        self._group = background.register_group(
            "downloads", max_running=max_running, max_retained=max_running
        )

    @property
    def mirror_registry(self) -> MirrorRegistry:
        return self._registry

    @property
    def mirror_health(self) -> MirrorHealthStore:
        return self._health

    @property
    def mirror_prober(self) -> MirrorProber:
        return self._prober

    @property
    def baseline_store(self) -> BaselineStore | None:
        return self._baselines

    def sync_prefetch_rate_limit_from_config(self) -> tuple[bool, int]:
        """从全局设置同步后台预下载限速开关与速率（默认开启 1024 KB/s）。"""
        dl = getattr(Config.setting, "download", None)
        enabled = bool(getattr(dl, "prefetch_rate_limit_enabled", True))
        kbps = int(getattr(dl, "prefetch_rate_limit_kbps", 1024))
        self._prefetch_bucket.set_limit_kbps(kbps if enabled else 0)
        return enabled, kbps

    def get_prefetch_rate_limit(self) -> dict[str, int | bool]:
        dl = getattr(Config.setting, "download", None)
        enabled = bool(getattr(dl, "prefetch_rate_limit_enabled", True))
        kbps = int(getattr(dl, "prefetch_rate_limit_kbps", 1024))
        return {
            "enabled": enabled,
            "limit_kbps": kbps,
            "active_limit_kbps": self._prefetch_bucket.limit_kbps,
        }

    def set_prefetch_rate_limit(
        self, *, enabled: bool, limit_kbps: int
    ) -> dict[str, int | bool]:
        """即时热更新预下载限速桶并刷新运行中预下载任务快照。"""
        normalized_kbps = max(0, min(1048576, int(limit_kbps)))
        self._prefetch_bucket.set_limit_kbps(normalized_kbps if enabled else 0)
        effective_kbps = normalized_kbps if enabled else 0
        for entry in self._entries.values():
            for artifact in entry.artifacts.values():
                if artifact.snapshot.priority == "prefetch":
                    artifact.snapshot.rate_limit_kbps = effective_kbps
                    artifact.snapshot.updated_at = time()
        return {
            "enabled": bool(enabled),
            "limit_kbps": normalized_kbps,
            "active_limit_kbps": effective_kbps,
        }

    def promote(self, reference: str) -> bool:
        """将运行中或排队中的预下载任务动态提权为前台全速，立即解除预下载限速。"""
        entry = self._entries.get(reference)
        if entry is None:
            return False
        promoted_any = False
        for artifact in entry.artifacts.values():
            if artifact.snapshot.priority != "foreground":
                artifact.snapshot.priority = "foreground"
                artifact.snapshot.rate_limit_kbps = 0
                artifact.snapshot.stage_detail = "已提权为前台全速下载"
                artifact.snapshot.trace.append("动态提权为前台，已立即解除预下载限速")
                artifact.snapshot.updated_at = time()
                if artifact.rate_limiter is not None:
                    artifact.rate_limiter.promote_to_foreground()
                promoted_any = True
        return promoted_any

    async def cancel_task(self, reference: str) -> bool:
        """从下载中心主动取消指定资源键的在途任务并等待停写确认。"""
        entry = self._entries.get(reference)
        if entry is None:
            return False
        artifacts = [*entry.artifacts.values(), *entry.retired]
        for artifact in artifacts:
            if artifact.handle is not None:
                artifact.snapshot.state = "cancelling"
                artifact.snapshot.stage_detail = "正在安全停止写入"
                artifact.snapshot.updated_at = time()
                artifact.handle.cancel()
        for artifact in artifacts:
            if artifact.handle is not None:
                await artifact.handle.wait_done()
        if any(item.snapshot.writer_unconfirmed for item in artifacts):
            return False
        return True

    def retry_task(self, reference: str) -> bool:
        """重新触发已失败或已取消的资源下载。"""
        entry = self._entries.get(reference)
        if entry is None or self._closing:
            return False
        for artifact in tuple(entry.artifacts.values()):
            if (
                artifact.snapshot.state in {"failed", "cancelled"}
                and artifact.handle is None
            ):
                restarted = self._start(
                    artifact.request,
                    entry,
                    priority=artifact.snapshot.priority,
                    display_name=artifact.snapshot.display_name,
                    category=artifact.snapshot.category,
                )
                if restarted is not None:
                    entry.touched = monotonic()
                    return True
        return False

    def clear_finished(self) -> int:
        """清理所有已结束（成功/失败/取消）且无活跃占用者的条目。"""
        removed = 0
        for key, entry in tuple(self._entries.items()):
            artifacts = [*entry.artifacts.values(), *entry.retired]
            if any(
                a.handle is not None or a.snapshot.writer_unconfirmed for a in artifacts
            ):
                continue
            if entry.owners:
                # 若仅剩已完成的条目，UI 清理不应破坏活跃租约；跳过仍有 owner 的条目
                continue
            for a in artifacts:
                if not a.discard_pending:
                    a.path.unlink(missing_ok=True)
            del self._entries[key]
            removed += 1
        return removed

    def mirror_status(self, *, proxy: httpx.Proxy | None = None) -> dict[str, object]:
        """返回当前网络指纹下所有已注册镜像的健康指标与分场景排名。"""
        active_proxy = Config.proxy if proxy is None else proxy
        fp = proxy_fingerprint(active_proxy)
        items: list[dict[str, object]] = []
        now = time()
        for defn in self._registry.list_definitions():
            metric = self._health.get_metric(fp, defn.id)
            circuit_open = metric.is_circuit_open(now)
            scores = {
                "range_zip": self._health.score_for_mode(
                    metric, "range_zip", bias=defn.priority_bias
                )
                if defn.category != "credential"
                else -1.0,
                "fluxdown": self._health.score_for_mode(
                    metric, "fluxdown", bias=defn.priority_bias
                )
                if defn.category != "credential"
                else -1.0,
                "httpx_full": self._health.score_for_mode(
                    metric, "httpx_full", bias=defn.priority_bias
                ),
            }
            items.append(
                {
                    "id": defn.id,
                    "name": defn.name,
                    "category": defn.category,
                    "enabled": defn.enabled,
                    "requires_hash": defn.requires_hash,
                    "ttfb_ms": round(metric.ttfb_ms, 1)
                    if metric.ttfb_ms is not None
                    else None,
                    "ewma_bw_bps": round(metric.ewma_bw_bps, 1)
                    if metric.ewma_bw_bps is not None
                    else None,
                    "supports_range": metric.supports_range,
                    "success_rate": round(metric.success_rate, 3),
                    "success_count": metric.success_count,
                    "failure_count": metric.failure_count,
                    "circuit_open": circuit_open,
                    "circuit_remaining_s": max(0, int(metric.circuit_open_until - now))
                    if circuit_open
                    else 0,
                    "last_reason": metric.last_reason,
                    "updated_at": metric.updated_at,
                    "scores": scores,
                }
            )
        items.sort(key=lambda x: float(x["scores"]["httpx_full"]), reverse=True)
        return {
            "network_fingerprint": fp,
            "probe_engine": self._prober.active_engine,
            "mirrors": items,
        }

    async def probe_mirrors(
        self,
        *,
        probe_url: str = DEFAULT_GITHUB_PROBE_URL,
        proxy: httpx.Proxy | None = None,
        include_mirrorchyan: bool = True,
    ) -> list[MirrorProbeOutcome]:
        """一键并发轻量探测所有已注册镜像（Mirror 酱绝不带 CDK）。"""
        active_proxy = Config.proxy if proxy is None else proxy
        candidates = self._registry.build_candidates(
            probe_url,
            content_hash="probe-only",
            allow_reverse_proxies=True,
        )
        return await self._prober.probe_candidates(
            candidates,
            proxy=active_proxy,
            sample_throughput=True,
            expect_binary=True,
            include_mirrorchyan=include_mirrorchyan,
        )

    def storage_summary(self) -> dict[str, object]:
        """返回成品缓存池与共享增量基线池的磁盘占用汇总。"""
        cache_bytes = 0
        cache_files = 0
        for entry in self._entries.values():
            for artifact in [*entry.artifacts.values(), *entry.retired]:
                if artifact.path.is_file():
                    cache_bytes += artifact.path.stat().st_size
                    cache_files += 1
        baseline_bytes = self._baselines.total_bytes() if self._baselines else 0
        baseline_records = self._baselines.list_records() if self._baselines else []
        return {
            "cache_bytes": cache_bytes,
            "cache_files": cache_files,
            "cache_limit_mb": int(getattr(Config.setting.download, "cache_mb", 1024)),
            "baseline_bytes": baseline_bytes,
            "baseline_count": len(baseline_records),
            "baseline_limit_mb": int(
                getattr(Config.setting.download, "baseline_cache_mb", 2048)
            ),
            "baselines": [
                {
                    "key": rec.key,
                    "channel": rec.channel,
                    "size": rec.size,
                    "sha256": rec.sha256[:12],
                    "version": rec.version,
                    "updated_at": rec.updated_at,
                }
                for rec in baseline_records
            ],
        }

    def prune_storage(
        self, *, include_cache: bool = True, include_baselines: bool = False
    ) -> dict[str, int]:
        """一键回收零引用成品缓存与/或基线池，返回释放字节数。"""
        freed_cache = 0
        freed_baselines = 0
        if include_cache:
            for key, entry in tuple(self._entries.items()):
                artifacts = [*entry.artifacts.values(), *entry.retired]
                if entry.owners or any(
                    a.handle is not None or a.snapshot.writer_unconfirmed
                    for a in artifacts
                ):
                    continue
                for a in artifacts:
                    if not a.discard_pending and a.path.is_file():
                        freed_cache += a.path.stat().st_size
                        a.path.unlink(missing_ok=True)
                entry.artifacts.clear()
                entry.retired[:] = [a for a in entry.retired if a.discard_pending]
                if not entry.retired:
                    del self._entries[key]
        if include_baselines and self._baselines is not None:
            freed_baselines = self._baselines.clear_all()
        return {
            "freed_cache_bytes": freed_cache,
            "freed_baseline_bytes": freed_baselines,
        }

    @property
    def closing(self) -> bool:
        """返回下载中心是否已停止受理新请求，供调用方结束重试等待。"""
        return self._closing

    def request(
        self,
        request: DownloadRequest,
        *,
        owner: str,
        scoped: bool = False,
        priority: Literal["foreground", "prefetch"] | None = None,
        display_name: str | None = None,
        category: str | None = None,
    ) -> bool:
        """按自定义 key 或 URL 及文件身份复用下载，成功后登记使用者；文件丢失时补下，容量忙时拒绝。"""
        if self._closing:
            raise RuntimeError("download_manager_closed")
        if self._group is None or self._root is None:
            raise RuntimeError("下载中心未初始化")
        effective_priority = priority or request.priority
        effective_display_name = request.display_name or display_name
        effective_category = (
            category
            if category is not None and request.category == "other"
            else request.category
        )
        entry = self._entries.get(request.cache_key)
        if entry is not None and any(
            item.snapshot.writer_unconfirmed
            for item in [*entry.artifacts.values(), *entry.retired]
        ):
            raise FluxdownCancelUnconfirmed("download_writer_unconfirmed")
        artifact = _lookup_artifact(entry, request)
        if (
            entry is not None
            and entry.owners - {owner}
            and (scoped or entry.scoped_owners)
        ):
            # 不允许通过同一个缓存键替换其他租约的 URL 或内容身份。
            # 完全相同的需求只增加引用，不修改已有下载轮次。
            if (
                artifact is None
                or artifact.request != request
                or artifact.snapshot.state == "cancelling"
            ):
                return False
            entry.owners.add(owner)
            if scoped:
                entry.scoped_owners[owner] = request
            return True
        if artifact is not None:
            if artifact.snapshot.writer_unconfirmed:
                raise FluxdownCancelUnconfirmed("download_writer_unconfirmed")
            if artifact.snapshot.state == "cancelling":
                return False
            if artifact.snapshot.state == "succeeded" and not artifact.path.is_file():
                artifact.snapshot.state = "pending"
                artifact.snapshot.path = None
            if artifact.handle is not None or artifact.snapshot.state == "succeeded":
                assert entry is not None
                # 在用传输继续执行；重试或文件丢失后重新下载时使用最新提供的地址。
                artifact.request = request
                artifact.snapshot.url = request.url
                artifact.snapshot.key = request.key
                if effective_display_name:
                    artifact.snapshot.display_name = effective_display_name
                if effective_category != "other":
                    artifact.snapshot.category = effective_category
                if (
                    effective_priority == "foreground"
                    and artifact.snapshot.priority == "prefetch"
                ):
                    artifact.snapshot.priority = "foreground"
                    artifact.snapshot.rate_limit_kbps = 0
                    artifact.snapshot.stage_detail = "已提权为前台全速下载"
                    artifact.snapshot.trace.append(
                        "前台请求命中进行中预下载，自动提权解除限速"
                    )
                    if artifact.rate_limiter is not None:
                        artifact.rate_limiter.promote_to_foreground()
                entry.owners.add(owner)
                artifact.snapshot.owners = sorted(entry.owners)
                artifact.snapshot.updated_at = time()
                if scoped:
                    entry.scoped_owners[owner] = request
                entry.touched = monotonic()
                return True
        entry = entry or _Entry()
        artifact = self._start(
            request,
            entry,
            priority=effective_priority,
            display_name=effective_display_name,
            category=effective_category,
        )
        if artifact is None:
            return False
        entry.owners.add(owner)
        artifact.snapshot.owners = sorted(entry.owners)
        if scoped:
            entry.scoped_owners[owner] = request
        entry.touched = monotonic()
        self._entries[request.cache_key] = entry
        return True

    def _start(
        self,
        request: DownloadRequest,
        entry: _Entry,
        *,
        priority: Literal["foreground", "prefetch"] | None = None,
        display_name: str | None = None,
        category: str | None = None,
    ) -> _Artifact | None:
        """为指定文件身份建立独立下载轮次和路径，提交背景任务；未被受理时不修改现有产物记录。"""
        assert self._root is not None and self._group is not None
        generation = uuid4().hex
        resource_key = hashlib.sha256(request.cache_key.encode()).hexdigest()
        kind, identity = request.identity
        slot = _artifact_slot(request)
        identity_key = hashlib.sha256(json.dumps(slot).encode()).hexdigest()
        old = entry.artifacts.get(slot)
        paused = old.resume_request if old is not None else None
        resume = (
            old is not None
            and paused is not None
            and kind != "null"
            and old.snapshot.state == "cancelled"
            and paused.url == request.url
            and paused.downloader == request.downloader
            and paused.content_hash == request.content_hash
        )
        path = (
            old.path
            if resume and old is not None
            else Path(
                native_path(
                    self._root
                    / resource_key
                    / f"{kind}-{identity_key}-{generation}"
                    / "package"
                )
            )
        )
        obsolete = [
            previous
            for previous in entry.artifacts.values()
            if previous.snapshot.state == "cancelled"
            and (previous is not old or not resume)
        ]
        effective_priority = priority or request.priority
        effective_category = category or request.category
        rate_limiter = PriorityRateLimiter(
            self._prefetch_bucket, priority=effective_priority
        )
        fallback_name = (
            display_name
            or request.display_name
            or request.key
            or Path(request.url.split("?", 1)[0]).name
            or request.url
        )
        artifact = _Artifact(
            request,
            path,
            DownloadSnapshot(
                url=request.url,
                key=request.key,
                identity_type=kind,
                identity=identity,
                generation=generation,
                state="pending",
                display_name=fallback_name,
                category=effective_category,
                priority=effective_priority,
                mode="range_zip" if request.allow_incremental else "full",
                rate_limit_kbps=rate_limiter.active_limit_kbps,
                owners=sorted(entry.owners),
                updated_at=time(),
            ),
            resume_request=paused if resume else None,
            rate_limiter=rate_limiter,
        )
        handle = self._group.spawn(lambda: self._run(artifact, entry))
        if handle is None:
            return None
        for previous in obsolete:
            previous.discard_pending = True
            entry.artifacts.pop(_artifact_slot(previous.request), None)
            entry.retired.append(previous)
        if old is not None and not resume and old not in obsolete:
            entry.retired.append(old)
        entry.artifacts[slot] = artifact
        artifact.handle = handle
        handle.add_done_callback(lambda done: self._complete(artifact, done))
        return artifact

    async def _run(self, artifact: _Artifact, entry: _Entry) -> None:
        """执行文件传输并更新进度，对可恢复的网络错误按退避策略重试，永久失败交由完成回调记录。"""
        from app.services.common.update.fluxdown import FluxdownResumableError

        upstream_observer = download_observer.get()

        def observe(path: Path, downloaded: int, total: int, speed: float) -> None:
            """记录传输实际使用的下载器，包括 FluxDown 回退到内置下载。"""
            artifact.method = download_method.get()
            artifact.snapshot.engine = artifact.method
            if upstream_observer is not None:
                upstream_observer(path, downloaded, total, speed)

        async def progress(downloaded: int, total: int, speed: float) -> None:
            """将传输回调中的已下载字节、总量和速度写入本轮下载快照。"""
            artifact.snapshot.downloaded = downloaded
            artifact.snapshot.total = total
            artifact.snapshot.speed = speed
            if artifact.rate_limiter is not None:
                artifact.snapshot.rate_limit_kbps = (
                    artifact.rate_limiter.active_limit_kbps
                )
            artifact.snapshot.updated_at = time()

        def apply_router_patch(patch: dict[str, object]) -> None:
            for field_name, value in patch.items():
                if hasattr(artifact.snapshot, field_name):
                    setattr(artifact.snapshot, field_name, value)
            if "engine" in patch and isinstance(patch["engine"], str):
                artifact.method = patch["engine"]
            artifact.snapshot.updated_at = time()

        for previous in tuple(entry.retired):
            if not previous.discard_pending:
                continue
            try:
                await self._discard_partial(previous)
            except (_utils_fluxdown_cli.FluxdownDiscardError, OSError) as error:
                if (
                    previous.resume_request is None
                    or previous.snapshot.writer_unconfirmed
                    or previous.path.parent == artifact.path.parent
                ):
                    raise
                # 已确认停写且输出目录独立，允许传输层正常选择下载器或回退。
                # 保留旧任务，下次再清理。
                logger.warning(f"暂缓清理旧 FluxDown 下载: {type(error).__name__}")
            else:
                if previous in entry.retired:
                    entry.retired.remove(previous)
        artifact.path.parent.mkdir(parents=True, exist_ok=True)
        for attempt in range(self._attempts):
            artifact.snapshot.state = "running"
            try:
                observer_token = download_observer.set(observe)
                request = artifact.request
                artifact.resume_request = None
                try:
                    if (
                        self._uses_default_transfer
                        and self._router is not None
                        and _uses_v2_router(request)
                    ):
                        update_cfg = getattr(Config.setting, "Update", None)
                        mirror_cdk = str(
                            getattr(update_cfg, "MirrorChyanCDK", "") or ""
                        )
                        prefer_mc = (
                            str(getattr(update_cfg, "Source", "") or "")
                            == "MirrorChyan"
                        )
                        allow_rp = (
                            str(getattr(update_cfg, "GitHubMirror", "Auto") or "Auto")
                            != "Off"
                        )

                        async def _flux_cb(
                            dl_url: str,
                            dest: Path,
                            cb: Progress | None,
                        ) -> int:
                            return await download_file(
                                dl_url,
                                dest,
                                timeout=60,
                                proxy=Config.proxy,
                                progress=cb,
                                downloader="fluxdown",
                                source="",
                            )

                        route_result = await self._router.execute(
                            request,
                            artifact.path,
                            proxy=Config.proxy,
                            mirror_cdk=mirror_cdk,
                            prefer_mirrorchyan=prefer_mc,
                            allow_reverse_proxies=allow_rp,
                            rate_limiter=artifact.rate_limiter,
                            progress=progress,
                            on_update=apply_router_patch,
                            fluxdown_fallback=_flux_cb,
                        )
                        artifact.method = route_result.engine
                        artifact.snapshot.engine = route_result.engine
                        artifact.snapshot.mode = route_result.mode
                        artifact.snapshot.active_mirror = route_result.active_mirror
                        artifact.snapshot.failover_count = route_result.failover_count
                        artifact.snapshot.resumed_bytes = route_result.resumed_bytes
                        artifact.snapshot.saved_bytes = route_result.saved_bytes
                        artifact.snapshot.trace = list(route_result.trace)
                        artifact.snapshot.downloaded = route_result.size
                        artifact.snapshot.total = route_result.size
                    elif self._uses_default_transfer:
                        await _transfer(
                            request,
                            artifact.path,
                            progress,
                            rate_limiter=artifact.rate_limiter,
                        )
                    else:
                        await self._transfer(request, artifact.path, progress)
                except _utils_fluxdown_cli.FluxdownCancelConfirmed:
                    artifact.resume_request = request
                    raise
                finally:
                    download_observer.reset(observer_token)
                if not artifact.path.is_file():
                    raise FileNotFoundError("下载完成但文件不存在")
                if self._uses_default_transfer and request.content_hash:
                    expected_digest = request.content_hash.strip().lower()
                    actual_digest = await asyncio.to_thread(_sha256_file, artifact.path)
                    if actual_digest != expected_digest:
                        artifact.path.unlink(missing_ok=True)
                        raise RuntimeError("下载成品 SHA-256 与请求身份不符")
                return
            except (
                httpx.TransportError,
                httpx.HTTPStatusError,
                FluxdownResumableError,
            ) as error:
                if (
                    isinstance(error, httpx.HTTPStatusError)
                    and error.response.status_code < 500
                    and error.response.status_code not in {408, 425, 429}
                ):
                    raise
                if attempt + 1 == self._attempts:
                    raise
                artifact.error = error
                artifact.snapshot.state = "retrying"
                await asyncio.sleep(self._retry_delay * (2**attempt))

    async def _discard_partial(self, artifact: _Artifact) -> None:
        """Remove an inactive generation and its FluxDown task before starting a replacement."""
        cli = Path(Config.setting.Update.FluxdownPath or "")
        async with _utils_fluxdown_cli.fluxdown_destination_lock(cli, artifact.path):
            await _utils_fluxdown_cli._to_thread_strong(
                _utils_fluxdown_cli.fluxdown_server_discard,
                cli,
                artifact.path,
                (
                    Config.install_path / "res" / "fluxdown-cli",
                    Config.resource_path / "fluxdown-cli",
                ),
                propagate_cancel=True,
            )
            remove_tree(artifact.path.parent, missing_ok=True)

    def _complete(
        self, artifact: _Artifact, handle: BackgroundTaskHandle[None]
    ) -> None:
        """消费背景任务结果，记录成功、取消或失败状态及可用路径，然后按缓存容量执行回收。"""
        outcome = handle.group.try_take(handle)
        assert isinstance(outcome, TaskOutcome)
        artifact.error = outcome.error
        artifact.handle = None
        artifact.snapshot.error_code = (
            type(outcome.error).__name__ if outcome.error else None
        )
        artifact.snapshot.writer_unconfirmed = isinstance(
            outcome.error, FluxdownCancelUnconfirmed
        )
        artifact.snapshot.state = (
            "succeeded"
            if outcome.state == BackgroundTaskState.SUCCEEDED
            else "cancelled"
            if outcome.state == BackgroundTaskState.CANCELLED
            else "failed"
        )
        artifact.snapshot.path = (
            str(artifact.path) if artifact.snapshot.state == "succeeded" else None
        )
        artifact.snapshot.speed = 0.0
        artifact.snapshot.updated_at = time()

        self._evict()

    def transfer_method(self, request: DownloadRequest) -> str:
        """返回此文件最近一次观察到的实际下载器，尚未观察到传输时留空。"""
        entry = self._entries.get(request.cache_key)
        artifact = _lookup_artifact(entry, request)
        return artifact.method if artifact is not None else ""

    def query(
        self, request: DownloadRequest, *, owner: str | None = None
    ) -> DownloadSnapshot:
        """返回指定文件身份的状态副本；成功文件已丢失且仍有使用者时，尝试补交下载。"""
        entry = self._entries.get(request.cache_key)
        artifact = _lookup_artifact(entry, request)
        if owner is not None and (
            entry is None
            or owner not in entry.owners
            or entry.scoped_owners.get(owner) != request
            or artifact is None
            or artifact.request != request
        ):
            raise PermissionError("下载资源未授权给此使用者")
        if artifact is None:
            kind, identity = request.identity
            return DownloadSnapshot(
                url=request.url,
                key=request.key,
                identity_type=kind,
                identity=identity,
                state="not_found",
            )
        assert entry is not None
        if artifact.snapshot.state == "succeeded" and not artifact.path.is_file():
            artifact.snapshot.path = None
            artifact.snapshot.state = "pending"
        if (
            artifact.snapshot.state == "pending"
            and artifact.handle is None
            and entry.owners
            and not self._closing
        ):
            replacement = self._start(request, entry)
            if replacement is not None:
                artifact = replacement
        return artifact.snapshot.model_copy(deep=True)

    async def wait(self, request: DownloadRequest) -> DownloadSnapshot:
        """等待本轮下载得到终态快照；完成文件丢失时继续等待补下载，中心关闭或引用释放后结束等待。"""
        while True:
            snapshot = self.query(request)
            if snapshot.state not in {"pending", "running", "retrying", "cancelling"}:
                return snapshot
            entry = self._entries[request.cache_key]
            artifact = _lookup_artifact(entry, request)
            if artifact is None:
                return snapshot
            if artifact.handle is not None:
                await artifact.handle.wait_done()
                # 绑定本次执行，其他需求的新轮次不会替换这个结果。
                if (
                    artifact.snapshot.state == "succeeded"
                    and not artifact.path.is_file()
                ):
                    continue
                return artifact.snapshot.model_copy(deep=True)
            if not entry.owners or self._closing:
                return snapshot.model_copy(update={"state": "cancelled"})
            await asyncio.sleep(1)

    def list(self, *, owner: str | None = None) -> list[DownloadSnapshot]:
        """按可选使用者筛选当前下载，逐条检查文件可用性后返回状态快照。"""
        requests = [
            artifact.request
            for entry in tuple(self._entries.values())
            if owner is None or owner in entry.owners
            for artifact in tuple(entry.artifacts.values())
        ]
        return [self.query(request) for request in requests]

    async def release(self, url: str, *, owner: str, scoped: bool = False) -> bool:
        """按自定义 key 或原 URL 释放使用者引用，最后一次释放取消未完成轮次并等待停写。"""
        entry = self._entries.get(url)
        if entry is None or (scoped and owner not in entry.scoped_owners):
            return True
        entry.owners.discard(owner)
        entry.scoped_owners.pop(owner, None)
        for item in entry.artifacts.values():
            item.snapshot.owners = sorted(entry.owners)
        if entry.owners:
            return True
        artifacts = [*entry.artifacts.values(), *entry.retired]
        for artifact in artifacts:
            if artifact.handle is not None:
                artifact.snapshot.state = "cancelling"
                artifact.handle.cancel()
        for artifact in artifacts:
            if artifact.handle is not None:
                await artifact.handle.wait_done()
        if any(item.snapshot.writer_unconfirmed for item in artifacts):
            return False
        entry.touched = monotonic()
        self._evict()
        return True

    def _evict(self) -> None:
        """直接读取当前配置的 MB 容量上限，超限时按最近使用时间回收零引用且已停写的文件及条目。"""

        def size(entry: _Entry) -> int:
            """统计同一资源当前与历史轮次仍存在的缓存文件总字节数。"""
            return sum(
                artifact.path.stat().st_size
                for artifact in [*entry.artifacts.values(), *entry.retired]
                if artifact.path.is_file()
            )

        total = sum(size(entry) for entry in self._entries.values())
        for url, entry in sorted(
            tuple(self._entries.items()), key=lambda item: item[1].touched
        ):
            if total <= Config.setting.download.cache_mb * 1024**2:
                break
            artifacts = [*entry.artifacts.values(), *entry.retired]
            if entry.owners or any(
                artifact.handle is not None or artifact.snapshot.writer_unconfirmed
                for artifact in artifacts
            ):
                continue
            before = size(entry)
            # 淘汰普通缓存，保留尚未清理的轮次供下次下载重试。
            for artifact in artifacts:
                if not artifact.discard_pending:
                    artifact.path.unlink(missing_ok=True)
            entry.artifacts.clear()
            entry.retired[:] = [item for item in entry.retired if item.discard_pending]
            if not entry.retired:
                del self._entries[url]
            total -= before - size(entry)

    def seal(self) -> None:
        """关闭新下载受理入口，让申请重试与补下载流程停止继续提交任务。"""
        self._closing = True

    async def shutdown_all(self) -> bool:
        """退出时关闭受理、取消并等待全部下载；确认停写后删除所有缓存并注销背景任务组。"""
        self.seal()
        artifacts = [
            artifact
            for entry in self._entries.values()
            for artifact in [*entry.artifacts.values(), *entry.retired]
        ]
        for artifact in artifacts:
            if artifact.handle is not None:
                artifact.snapshot.state = "cancelling"
                artifact.handle.cancel()
        for artifact in artifacts:
            if artifact.handle is not None:
                await artifact.handle.wait_done()
        if any(artifact.snapshot.writer_unconfirmed for artifact in artifacts):
            return False
        if self._root is not None:
            remove_tree(self._root, missing_ok=True)
        self._entries.clear()
        if self._group is not None and self._background is not None:
            await self._background.unregister_group(self._group)
        return True


Downloads = _runtime_service("downloads", DownloadManager)
