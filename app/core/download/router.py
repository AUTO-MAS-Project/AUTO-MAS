"""双轨产物路由器（ArtifactRouter）：4 级增量闭环 vs 2 级全量互兜 + Mirror 酱两段式鉴权。"""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import httpx

from app.core.download.baselines import BaselineStore
from app.core.download.chunked_http import download_with_mirrors
from app.core.download.mirrors import (
    MirrorCandidate,
    MirrorHealthStore,
    MirrorProber,
    MirrorRegistry,
    proxy_fingerprint,
)
from app.core.download.range_zip import RangeRebuildFallback, rebuild_zip_async
from app.core.download.rate_limiter import PriorityRateLimiter
from app.models.schema import DownloadRequest
from app.services.common.update import transport as _update_transport
from app.utils.common.fluxdown_cli import (
    FluxdownCancelConfirmed,
    FluxdownCancelUnconfirmed,
)

ProgressCallback = Callable[[int, int, float], Awaitable[None]]
SnapshotUpdateCallback = Callable[[dict[str, object]], None]


@dataclass
class RouteResult:
    """路由执行成功后的结构化产出，用于回写快照与基线沉淀。"""

    size: int
    mode: Literal["full", "ota_delta", "range_zip", "cache_hit"]
    engine: str
    active_mirror: str
    failover_count: int = 0
    resumed_bytes: int = 0
    saved_bytes: int = 0
    sha256: str = ""
    trace: list[str] = field(default_factory=list)


class ArtifactRouter:
    """按 ``request.allow_incremental`` 自动分流执行 4 级增量闭环或 2 级全量互兜。"""

    def __init__(
        self,
        *,
        registry: MirrorRegistry,
        health: MirrorHealthStore,
        prober: MirrorProber,
        baselines: BaselineStore,
    ) -> None:
        self._registry = registry
        self._health = health
        self._prober = prober
        self._baselines = baselines

    async def execute(
        self,
        request: DownloadRequest,
        destination: Path,
        *,
        proxy: httpx.Proxy | None = None,
        mirror_cdk: str = "",
        prefer_mirrorchyan: bool = False,
        allow_reverse_proxies: bool = True,
        rate_limiter: PriorityRateLimiter | None = None,
        progress: ProgressCallback | None = None,
        on_update: SnapshotUpdateCallback | None = None,
        fluxdown_fallback: Callable[
            [str, Path, ProgressCallback | None], Awaitable[int]
        ]
        | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> RouteResult:
        trace: list[str] = []
        failover_total = 0

        def emit(
            *,
            mode: str | None = None,
            engine: str | None = None,
            active_mirror: str | None = None,
            stage_detail: str | None = None,
            note: str | None = None,
            failover_delta: int = 0,
            saved_bytes: int | None = None,
            resumed_bytes: int | None = None,
        ) -> None:
            nonlocal failover_total
            if failover_delta:
                failover_total += failover_delta
            if note:
                trace.append(note)
            if on_update is None:
                return
            patch: dict[str, object] = {
                "trace": list(trace),
                "failover_count": failover_total,
                "rate_limit_kbps": rate_limiter.active_limit_kbps
                if rate_limiter
                else 0,
            }
            if mode is not None:
                patch["mode"] = mode
            if engine is not None:
                patch["engine"] = engine
            if active_mirror is not None:
                patch["active_mirror"] = active_mirror
            if stage_detail is not None:
                patch["stage_detail"] = stage_detail
            if saved_bytes is not None:
                patch["saved_bytes"] = saved_bytes
            if resumed_bytes is not None:
                patch["resumed_bytes"] = resumed_bytes
            on_update(patch)

        all_candidates = self._registry.build_candidates(
            request.url,
            content_hash=request.content_hash,
            extra_mirrors=request.extra_mirrors,
            allow_reverse_proxies=allow_reverse_proxies,
        )
        has_valid_cdk = bool(mirror_cdk.strip()) and request.mirror_chyan is not None
        is_zip = request.archive_format == "zip" or (
            request.archive_format == "auto"
            and request.url.lower().split("?", 1)[0].endswith(".zip")
        )

        # =====================================================================
        # 轨道 A：allow_incremental == True -> 4 级增量闭环
        # =====================================================================
        if request.allow_incremental:
            # 第 1 级：独立 OTA 增量包（Mirror 酱增量 / 调用方 delta_hints）
            ota_result = await self._try_ota_tier(
                request,
                destination,
                proxy=proxy,
                mirror_cdk=mirror_cdk if has_valid_cdk else "",
                rate_limiter=rate_limiter,
                progress=progress,
                emit=emit,
                client=client,
            )
            if ota_result is not None:
                # 仅完整归档可沉淀进全量基线池，OTA 增量包绝不能污染全量基线
                if ota_result.mode == "full":
                    await self._maybe_store_baseline(
                        request, destination, ota_result.sha256
                    )
                ota_result.trace = list(trace)
                return ota_result

            # 第 2 级：多镜像异步并发 Range ZIP 重建
            if is_zip and request.content_hash and request.key:
                baseline_hit = self._baselines.get(
                    request.key, preferred_channel=request.baseline_channel
                )
                if baseline_hit is not None:
                    baseline_path, _ = baseline_hit
                    emit(
                        mode="range_zip",
                        engine="range_zip",
                        stage_detail="按 Range 维度探测 206 镜像",
                        note="进入第 2 级：多镜像异步并发 Range ZIP 重建",
                    )
                    range_candidates = await self._prober.ensure_fresh_for_mode(
                        all_candidates,
                        mode="range_zip",
                        proxy=proxy,
                        client=client,
                    )
                    if range_candidates:
                        try:
                            rebuild_res = await rebuild_zip_async(
                                baseline_path,
                                range_candidates,
                                destination,
                                expected_sha256=request.content_hash,
                                expected_size=request.expected_size,
                                proxy=proxy,
                                rate_limiter=rate_limiter,
                                health=self._health,
                                progress=progress,
                                on_event=lambda kind, mid, msg: emit(
                                    active_mirror=mid,
                                    stage_detail=msg,
                                    note=msg if kind == "range_failover" else None,
                                    failover_delta=1 if kind == "range_failover" else 0,
                                ),
                                client=client,
                            )
                            emit(
                                mode="range_zip",
                                engine="range_zip",
                                active_mirror=rebuild_res.active_mirror,
                                saved_bytes=rebuild_res.saved_bytes,
                                stage_detail="Range 重建完成并通过 SHA-256 校验",
                                note=(
                                    f"Range 重建成功：复用 {rebuild_res.reused_entries} 项，"
                                    f"节省 {rebuild_res.saved_bytes / 1024**2:.1f} MiB"
                                ),
                            )
                            await self._maybe_store_baseline(
                                request, destination, rebuild_res.sha256
                            )
                            return RouteResult(
                                size=rebuild_res.size,
                                mode="range_zip",
                                engine="range_zip",
                                active_mirror=rebuild_res.active_mirror,
                                failover_count=failover_total,
                                saved_bytes=rebuild_res.saved_bytes,
                                sha256=rebuild_res.sha256,
                                trace=list(trace),
                            )
                        except RangeRebuildFallback as fb:
                            emit(
                                stage_detail=f"Range 回退全量：{fb}",
                                note=f"Range 重建降级：{fb}",
                            )
                    else:
                        emit(note="当前无可用 206 镜像，切换至第 3 级免费全量镜像")
                else:
                    emit(note="基线池暂无历史归档，跳过 Range 重建进入全量通道")

            # 第 3 级：免费镜像全量（按全量模式维度重新查表/测速）
            free_result = await self._try_free_full(
                request,
                destination,
                all_candidates,
                proxy=proxy,
                rate_limiter=rate_limiter,
                progress=progress,
                emit=emit,
                fluxdown_fallback=fluxdown_fallback,
                client=client,
                tier_label="第 3 级：免费镜像全量（含低速无损切源）",
            )
            if free_result is not None:
                await self._maybe_store_baseline(
                    request, destination, free_result.sha256
                )
                free_result.trace = list(trace)
                return free_result

            # 第 4 级：Mirror 酱全量终极兜底（即便处于预下载阶段，免费源全灭也自动兜底）
            if has_valid_cdk:
                mc_result = await self._try_mirrorchyan_full(
                    request,
                    destination,
                    proxy=proxy,
                    mirror_cdk=mirror_cdk,
                    rate_limiter=rate_limiter,
                    progress=progress,
                    emit=emit,
                    client=client,
                    reason="第 4 级终极兜底：免费源不可用，自动切 Mirror酱全量",
                )
                if mc_result is not None:
                    await self._maybe_store_baseline(
                        request, destination, mc_result.sha256
                    )
                    mc_result.trace = list(trace)
                    return mc_result

            raise RuntimeError("4 级增量与全量兜底链路全部失败")

        # =====================================================================
        # 轨道 B：allow_incremental == False -> 2 级全量互兜
        # =====================================================================
        mirror_first = (
            has_valid_cdk and prefer_mirrorchyan and request.priority == "foreground"
        )
        if mirror_first:
            mc_result = await self._try_mirrorchyan_full(
                request,
                destination,
                proxy=proxy,
                mirror_cdk=mirror_cdk,
                rate_limiter=rate_limiter,
                progress=progress,
                emit=emit,
                client=client,
                reason="2 级全量轨道：优先使用 Mirror酱全量",
            )
            if mc_result is not None:
                await self._maybe_store_baseline(request, destination, mc_result.sha256)
                mc_result.trace = list(trace)
                return mc_result

        free_result = await self._try_free_full(
            request,
            destination,
            all_candidates,
            proxy=proxy,
            rate_limiter=rate_limiter,
            progress=progress,
            emit=emit,
            fluxdown_fallback=fluxdown_fallback,
            client=client,
            tier_label="2 级全量轨道：免费镜像/官方源全量（含低速无损切源）",
        )
        if free_result is not None:
            await self._maybe_store_baseline(request, destination, free_result.sha256)
            free_result.trace = list(trace)
            return free_result

        if has_valid_cdk and not mirror_first:
            mc_result = await self._try_mirrorchyan_full(
                request,
                destination,
                proxy=proxy,
                mirror_cdk=mirror_cdk,
                rate_limiter=rate_limiter,
                progress=progress,
                emit=emit,
                client=client,
                reason="2 级全量轨道兜底：免费源全部失败，回落 Mirror酱全量",
            )
            if mc_result is not None:
                await self._maybe_store_baseline(request, destination, mc_result.sha256)
                mc_result.trace = list(trace)
                return mc_result

        raise RuntimeError("2 级全量互兜链路全部失败")

    async def _try_ota_tier(
        self,
        request: DownloadRequest,
        destination: Path,
        *,
        proxy: httpx.Proxy | None,
        mirror_cdk: str,
        rate_limiter: PriorityRateLimiter | None,
        progress: ProgressCallback | None,
        emit,
        client: httpx.AsyncClient | None,
    ) -> RouteResult | None:
        # 1a. Mirror 酱 OTA 增量（仅当明确有 current_version、未钉扎全量哈希且目标版本一致时才走）
        if mirror_cdk and request.mirror_chyan and request.mirror_chyan.current_version:
            hint = request.mirror_chyan
            if request.content_hash:
                # 调用方已钉扎目标全量哈希，未重建的增量包无法满足该制品身份，直接转第 2 级 Range 重建
                emit(
                    note="调用方已钉扎目标全量哈希，跳过未重建的 OTA 增量包，转第 2 级 Range 重建"
                )
            else:
                try:
                    emit(
                        mode="ota_delta",
                        active_mirror="mirrorchyan",
                        stage_detail="Mirror酱增量授权中",
                        note="第 1 级：尝试 Mirror酱 OTA 增量包",
                    )
                    payload = await _update_transport.authorize_mirror_download(
                        hint.rid,
                        cdk=mirror_cdk,
                        params={
                            "os": hint.platform_os,
                            "arch": hint.platform_arch,
                            "channel": hint.channel,
                            "current_version": hint.current_version,
                        },
                        proxy=proxy,
                    )
                    data = payload.get("data") if isinstance(payload, dict) else None
                    returned_version = (
                        str(data.get("version_name") or "").strip()
                        if isinstance(data, dict)
                        else ""
                    )
                    if (
                        hint.target_version
                        and returned_version != hint.target_version.strip()
                    ):
                        emit(
                            note=(
                                f"Mirror酱返回版本 {returned_version} 与目标版本 "
                                f"{hint.target_version} 不符，跳过 OTA"
                            )
                        )
                    elif (
                        isinstance(data, dict)
                        and data.get("update_type") == "incremental"
                        and isinstance(data.get("url"), str)
                        and data["url"].strip()
                    ):
                        ota_url = data["url"].strip()
                        ota_sha = str(data.get("sha256") or "").strip().lower() or None
                        ota_size = int(data.get("filesize") or 0) or None
                        res = await download_with_mirrors(
                            [
                                MirrorCandidate(
                                    mirror_id="mirrorchyan",
                                    name="Mirror酱",
                                    category="credential",
                                    url=ota_url,
                                )
                            ],
                            destination,
                            expected_size=ota_size,
                            expected_sha256=ota_sha,
                            proxy=proxy,
                            max_concurrency=1,
                            rate_limiter=rate_limiter,
                            health=self._health,
                            progress=progress,
                            client=client,
                        )
                        saved = max(0, (request.expected_size or res.size) - res.size)
                        emit(
                            mode="ota_delta",
                            engine=res.engine,
                            active_mirror="mirrorchyan",
                            saved_bytes=saved,
                            stage_detail="Mirror酱 OTA 增量包完成",
                            note=f"Mirror酱 OTA 增量包下载成功（{res.size / 1024**2:.1f} MiB）",
                        )
                        return RouteResult(
                            size=res.size,
                            mode="ota_delta",
                            engine=res.engine,
                            active_mirror="mirrorchyan",
                            saved_bytes=saved,
                            sha256=res.sha256,
                        )
                    else:
                        emit(
                            note="Mirror酱无匹配增量包（仅全量），不消耗全量额度，转第 2 级 Range 重建"
                        )
                except (FluxdownCancelUnconfirmed, FluxdownCancelConfirmed):
                    raise
                except Exception as exc:
                    emit(
                        note=f"Mirror酱 OTA 增量跳过（{type(exc).__name__}），转第 2 级"
                    )

        # 1b. 调用方上报的 delta_hints（严格核对基线约束与成品哈希身份）
        req_sha = (request.content_hash or "").strip().lower() or None
        for hint in request.delta_hints:
            hint_sha = (hint.content_hash or "").strip().lower() or None
            if hint.base_hash or hint.base_version:
                baseline_hit = (
                    self._baselines.get(
                        request.key, preferred_channel=request.baseline_channel
                    )
                    if request.key
                    else None
                )
                if baseline_hit is None:
                    emit(note="缺少匹配基线，跳过带基线前置条件的 delta_hint")
                    continue
                _, base_record = baseline_hit
                if hint.base_hash and (
                    not base_record.sha256
                    or base_record.sha256.lower() != hint.base_hash.strip().lower()
                ):
                    emit(note="本地基线哈希与 delta_hint.base_hash 不符，跳过")
                    continue
                if hint.base_version and (
                    not base_record.version
                    or base_record.version.strip() != hint.base_version.strip()
                ):
                    emit(note="本地基线版本与 delta_hint.base_version 不符，跳过")
                    continue

            if (
                hint.format == "zip_delta"
                and req_sha is not None
                and hint_sha != req_sha
            ):
                emit(
                    note="调用方已钉扎目标全量哈希，跳过未重建的 zip_delta hint，转 Range 重建"
                )
                continue
            if req_sha is not None and hint_sha is not None and hint_sha != req_sha:
                emit(note="delta_hint 哈希与请求已确认哈希不一致，跳过")
                continue

            deliver_mode: Literal["full", "ota_delta"] = (
                "full" if hint.format == "full_archive" else "ota_delta"
            )
            expected_sha = req_sha or hint_sha
            try:
                emit(
                    mode=deliver_mode,
                    stage_detail="下载独立 OTA 增量包"
                    if deliver_mode == "ota_delta"
                    else "下载独立归档包",
                    note="第 1 级：尝试调用方声明的独立 OTA 增量包",
                )
                candidates = self._registry.build_candidates(
                    hint.url, content_hash=expected_sha
                )
                ranked = await self._prober.ensure_fresh_for_mode(
                    candidates, mode="httpx_full", proxy=proxy, client=client
                )
                res = await download_with_mirrors(
                    ranked or candidates,
                    destination,
                    expected_size=hint.expected_size
                    if deliver_mode == "ota_delta"
                    else (request.expected_size or hint.expected_size),
                    expected_sha256=expected_sha,
                    proxy=proxy,
                    rate_limiter=rate_limiter,
                    health=self._health,
                    progress=progress,
                    client=client,
                )
                saved = (
                    max(0, (request.expected_size or res.size) - res.size)
                    if deliver_mode == "ota_delta"
                    else 0
                )
                emit(
                    mode=deliver_mode,
                    engine=res.engine,
                    active_mirror=res.active_mirror,
                    saved_bytes=saved,
                    stage_detail="独立 OTA 增量包完成"
                    if deliver_mode == "ota_delta"
                    else "独立归档下载完成",
                    note=f"独立 OTA 增量包下载成功（{res.size / 1024**2:.1f} MiB）",
                )
                return RouteResult(
                    size=res.size,
                    mode=deliver_mode,
                    engine=res.engine,
                    active_mirror=res.active_mirror,
                    failover_count=res.failover_count,
                    resumed_bytes=res.resumed_bytes,
                    saved_bytes=saved,
                    sha256=res.sha256,
                )
            except (FluxdownCancelUnconfirmed, FluxdownCancelConfirmed):
                raise
            except Exception as exc:
                emit(note=f"独立 OTA 增量包失败（{type(exc).__name__}），继续降级")
        return None

    async def _try_free_full(
        self,
        request: DownloadRequest,
        destination: Path,
        all_candidates: list[MirrorCandidate],
        *,
        proxy: httpx.Proxy | None,
        rate_limiter: PriorityRateLimiter | None,
        progress: ProgressCallback | None,
        emit,
        fluxdown_fallback: Callable[
            [str, Path, ProgressCallback | None], Awaitable[int]
        ]
        | None,
        client: httpx.AsyncClient | None,
        tier_label: str,
    ) -> RouteResult | None:
        emit(mode="full", stage_detail="按全量维度探测可用镜像", note=tier_label)
        ranked = await self._prober.ensure_fresh_for_mode(
            all_candidates, mode="httpx_full", proxy=proxy, client=client
        )
        candidates = ranked or all_candidates

        # 前台无外部限速且显式要求 FluxDown 且无认证代理时，允许优先 FluxDown（否则统一走内置异步分块引擎以保证精确限速+无损切镜）
        use_fluxdown = (
            fluxdown_fallback is not None
            and request.downloader == "fluxdown"
            and (rate_limiter is None or rate_limiter.active_limit_bps <= 0)
            and (proxy is None or proxy.auth is None)
        )
        if use_fluxdown and candidates:
            top = candidates[0]
            try:
                emit(
                    mode="full",
                    engine="fluxdown",
                    active_mirror=top.mirror_id,
                    stage_detail=f"FluxDown 多段下载（{top.name}）",
                    note=f"使用 FluxDown 从 {top.name} 拉取全量包",
                )
                t0 = time.monotonic()
                size = await fluxdown_fallback(top.url, destination, progress)
                elapsed = max(0.05, time.monotonic() - t0)
                digest = await asyncio.to_thread(_sha256_file, destination)
                if request.content_hash and digest != request.content_hash.lower():
                    destination.unlink(missing_ok=True)
                    raise RuntimeError("FluxDown 产物 SHA-256 校验失败")
                self._health.record_success(
                    proxy_fingerprint(proxy),
                    top.mirror_id,
                    bw_bps=size / elapsed,
                )
                return RouteResult(
                    size=size,
                    mode="full",
                    engine="fluxdown",
                    active_mirror=top.mirror_id,
                    sha256=digest,
                )
            except (FluxdownCancelUnconfirmed, FluxdownCancelConfirmed):
                # 停写未确认或取消确认必须原样传播给 DownloadManager，禁止吞错后启动新写入者
                raise
            except Exception as exc:
                emit(note=f"FluxDown 失败（{type(exc).__name__}），降级内置分块引擎")

        try:
            res = await download_with_mirrors(
                candidates,
                destination,
                expected_size=request.expected_size,
                expected_sha256=request.content_hash,
                proxy=proxy,
                rate_limiter=rate_limiter,
                health=self._health,
                progress=progress,
                on_event=lambda kind, mid, msg: emit(
                    engine="httpx_chunked",
                    active_mirror=mid,
                    stage_detail=msg,
                    note=msg,
                    failover_delta=1 if kind == "mirror_failover" else 0,
                ),
                client=client,
            )
            emit(
                mode="full",
                engine=res.engine,
                active_mirror=res.active_mirror,
                resumed_bytes=res.resumed_bytes,
                stage_detail="全量下载并校验完成",
            )
            return RouteResult(
                size=res.size,
                mode="full",
                engine=res.engine,
                active_mirror=res.active_mirror,
                failover_count=res.failover_count,
                resumed_bytes=res.resumed_bytes,
                sha256=res.sha256,
            )
        except Exception as exc:
            emit(note=f"免费镜像全量失败（{exc}）")
            return None

    async def _try_mirrorchyan_full(
        self,
        request: DownloadRequest,
        destination: Path,
        *,
        proxy: httpx.Proxy | None,
        mirror_cdk: str,
        rate_limiter: PriorityRateLimiter | None,
        progress: ProgressCallback | None,
        emit,
        client: httpx.AsyncClient | None,
        reason: str,
    ) -> RouteResult | None:
        hint = request.mirror_chyan
        if hint is None or not mirror_cdk.strip():
            return None
        try:
            emit(
                mode="full",
                engine="httpx",
                active_mirror="mirrorchyan",
                stage_detail="Mirror酱全量授权中",
                note=reason,
            )
            payload = await _update_transport.authorize_mirror_download(
                hint.rid,
                cdk=mirror_cdk,
                params={
                    "os": hint.platform_os,
                    "arch": hint.platform_arch,
                    "channel": hint.channel,
                },
                proxy=proxy,
            )
            data = payload.get("data") if isinstance(payload, dict) else None
            dl_url = data.get("url") if isinstance(data, dict) else None
            if not isinstance(dl_url, str) or not dl_url.strip():
                raise RuntimeError("Mirror酱未返回全量下载直链")
            returned_version = (
                str(data.get("version_name") or "").strip()
                if isinstance(data, dict)
                else ""
            )
            if hint.target_version and returned_version != hint.target_version.strip():
                raise RuntimeError(
                    f"Mirror酱返回版本与目标不一致: {returned_version} != {hint.target_version}"
                )
            req_sha = (request.content_hash or "").strip().lower() or None
            server_sha = str(data.get("sha256") or "").strip().lower() or None
            if req_sha is not None and server_sha is not None and req_sha != server_sha:
                raise RuntimeError("Mirror酱返回 SHA-256 与请求已确认哈希不符")
            sha = req_sha or server_sha
            server_size = int(data.get("filesize") or 0) or None
            if (
                request.expected_size is not None
                and server_size is not None
                and server_size != request.expected_size
            ):
                raise RuntimeError("Mirror酱返回文件大小与请求预期不符")
            size_hint = request.expected_size or server_size
            res = await download_with_mirrors(
                [
                    MirrorCandidate(
                        mirror_id="mirrorchyan",
                        name="Mirror酱",
                        category="credential",
                        url=dl_url.strip(),
                    )
                ],
                destination,
                expected_size=size_hint,
                expected_sha256=sha,
                proxy=proxy,
                max_concurrency=1,
                rate_limiter=rate_limiter,
                health=self._health,
                progress=progress,
                client=client,
            )
            emit(
                mode="full",
                engine=res.engine,
                active_mirror="mirrorchyan",
                stage_detail="Mirror酱全量下载并校验完成",
                note=f"Mirror酱全量下载成功（{res.size / 1024**2:.1f} MiB）",
            )
            return RouteResult(
                size=res.size,
                mode="full",
                engine=res.engine,
                active_mirror="mirrorchyan",
                sha256=res.sha256,
            )
        except (FluxdownCancelUnconfirmed, FluxdownCancelConfirmed):
            raise
        except Exception as exc:
            emit(note=f"Mirror酱全量兜底失败（{type(exc).__name__}）")
            return None

    async def _maybe_store_baseline(
        self, request: DownloadRequest, path: Path, sha256: str
    ) -> None:
        should_store = request.keep_as_baseline
        if should_store is None:
            is_zip = request.archive_format == "zip" or (
                request.archive_format == "auto"
                and request.url.lower().split("?", 1)[0].endswith(".zip")
            )
            should_store = bool(request.allow_incremental and is_zip and request.key)
        if not should_store or not request.key or not path.is_file():
            return
        if (
            request.content_hash
            and sha256
            and sha256.lower() != request.content_hash.strip().lower()
        ):
            return
        channel = request.baseline_channel or "stable"
        await asyncio.to_thread(
            self._baselines.put,
            request.key,
            path,
            sha256=sha256 or request.content_hash,
            channel=channel,
            version=request.rid,
        )


def _sha256_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()
