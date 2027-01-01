"""内置异步分块 HTTP 下载引擎：支持分片位图续传、限速联动防抖与低速无损跨镜像切换。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

import httpx

from app.core.download.mirrors import (
    MirrorCandidate,
    MirrorHealthStore,
    has_non_identity_encoding,
    is_html_or_error_payload,
    proxy_fingerprint,
)
from app.core.download.rate_limiter import PriorityRateLimiter
from app.services.common.update.transport import _download_sink, _run_file_worker
from app.utils.common.zip_range import parse_content_range

ProgressCallback = Callable[[int, int, float], Awaitable[None]]
EventCallback = Callable[[str, str | None, str], None]

DEFAULT_CHUNK_SIZE = 2 * 1024 * 1024  # 2 MiB
MAX_FAILOVER_SWITCHES = 3
BASE_SLOW_THRESHOLD_BPS = 180 * 1024  # 180 KB/s
SLOW_GRACE_SECONDS = 8.0
SLOW_SUSTAIN_SECONDS = 15.0
MIN_REMAINING_FOR_SWITCH = 4 * 1024 * 1024  # < 4 MiB 直接下完不切源


class MirrorSwitchRequested(RuntimeError):
    """当前镜像持续低速或出错，请求无损切换至下一候选镜像。"""

    def __init__(self, reason: str, *, poisoned: bool = False) -> None:
        super().__init__(reason)
        self.poisoned = poisoned


@dataclass
class ChunkedDownloadResult:
    """单次分块/单流下载结果摘要。"""

    size: int
    sha256: str
    active_mirror: str
    engine: str
    failover_count: int
    resumed_bytes: int
    duration_seconds: float


class _ChunkSidecar:
    """轻量化 `.masdl.json` 块位图断点记录。"""

    def __init__(
        self,
        sidecar_path: Path,
        *,
        total_size: int,
        chunk_size: int,
        expected_hash: str | None,
    ) -> None:
        self.path = sidecar_path
        self.total_size = total_size
        self.chunk_size = chunk_size
        self.expected_hash = (expected_hash or "").strip().lower()
        count = max(1, (total_size + chunk_size - 1) // chunk_size)
        self.completed: list[bool] = [False] * count

    def load_if_compatible(self, data_path: Path) -> int:
        if not self.path.is_file() or not data_path.is_file():
            return 0
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return 0
        if (
            not isinstance(raw, dict)
            or raw.get("total_size") != self.total_size
            or raw.get("chunk_size") != self.chunk_size
            or raw.get("expected_hash", "") != self.expected_hash
        ):
            return 0
        bits = raw.get("completed")
        if not isinstance(bits, list) or len(bits) != len(self.completed):
            return 0
        if data_path.stat().st_size != self.total_size:
            return 0
        self.completed = [bool(b) for b in bits]
        return self.completed_bytes()

    def completed_bytes(self) -> int:
        total = 0
        for idx, done in enumerate(self.completed):
            if done:
                start, end = self.chunk_bounds(idx)
                total += end - start + 1
        return total

    def chunk_bounds(self, idx: int) -> tuple[int, int]:
        start = idx * self.chunk_size
        end = min(self.total_size - 1, start + self.chunk_size - 1)
        return start, end

    def pending_indices(self) -> list[int]:
        return [idx for idx, done in enumerate(self.completed) if not done]

    def mark_done(self, idx: int) -> None:
        self.completed[idx] = True

    def save(self) -> None:
        payload = {
            "total_size": self.total_size,
            "chunk_size": self.chunk_size,
            "expected_hash": self.expected_hash,
            "completed": self.completed,
        }
        tmp = self.path.with_suffix(f".tmp.{os.getpid()}")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(tmp, self.path)

    def remove(self) -> None:
        self.path.unlink(missing_ok=True)


def compute_slow_threshold_bps(
    rate_limit_bps: int, *, base_threshold_bps: int = BASE_SLOW_THRESHOLD_BPS
) -> float:
    """限速感知动态低速阈值：严禁把主动限速误判为镜像慢。"""
    if rate_limit_bps > 0:
        return float(min(base_threshold_bps, int(rate_limit_bps * 0.4)))
    return float(base_threshold_bps)


async def download_with_mirrors(
    candidates: list[MirrorCandidate],
    destination: Path,
    *,
    expected_size: int | None = None,
    expected_sha256: str | None = None,
    proxy: httpx.Proxy | None = None,
    timeout: float = 30.0,
    max_concurrency: int = 4,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    rate_limiter: PriorityRateLimiter | None = None,
    health: MirrorHealthStore | None = None,
    progress: ProgressCallback | None = None,
    on_event: EventCallback | None = None,
    client: httpx.AsyncClient | None = None,
    slow_grace_seconds: float = SLOW_GRACE_SECONDS,
    slow_sustain_seconds: float = SLOW_SUSTAIN_SECONDS,
    base_slow_threshold_bps: int = BASE_SLOW_THRESHOLD_BPS,
    min_remaining_for_switch: int = MIN_REMAINING_FOR_SWITCH,
) -> ChunkedDownloadResult:
    """使用候选镜像池执行分块并发下载，支持中断续传与低速无损跨镜像切换。"""
    if not candidates:
        raise RuntimeError("没有可用的候选下载镜像")

    destination.parent.mkdir(parents=True, exist_ok=True)
    partial_path = destination.with_name(f"{destination.name}.part")
    sidecar_path = destination.with_name(f"{destination.name}.masdl.json")
    fp = proxy_fingerprint(proxy)
    expected_digest = (expected_sha256 or "").strip().lower() or None

    owns_client = client is None
    http_client = client or httpx.AsyncClient(
        proxy=proxy,
        follow_redirects=True,
        timeout=httpx.Timeout(timeout, connect=min(timeout, 15.0)),
    )

    started_total = time.monotonic()
    failover_count = 0
    resumed_bytes = 0
    total_size = expected_size
    sidecar: _ChunkSidecar | None = None
    last_error: Exception | None = None

    try:
        for idx, candidate in enumerate(candidates):
            if idx > 0:
                failover_count += 1
                if failover_count > MAX_FAILOVER_SWITCHES and idx >= len(candidates):
                    break
            if on_event is not None:
                on_event(
                    "mirror_selected",
                    candidate.mirror_id,
                    f"切换至 {candidate.name}"
                    if idx > 0
                    else f"选定镜像 {candidate.name}",
                )

            probe_started = time.monotonic()
            try:
                async with http_client.stream(
                    "GET",
                    candidate.url,
                    headers={"User-Agent": "AutoMasGui", "Range": "bytes=0-0"},
                ) as probe_resp:
                    ttfb_ms = (time.monotonic() - probe_started) * 1000.0
                    if probe_resp.status_code not in (200, 206):
                        raise MirrorSwitchRequested(
                            f"HTTP {probe_resp.status_code}",
                            poisoned=False,
                        )
                    ct = probe_resp.headers.get("content-type", "")
                    first_bytes = b""
                    async for chunk in probe_resp.aiter_bytes(chunk_size=4096):
                        first_bytes = chunk
                        break
                    if is_html_or_error_payload(ct, first_bytes, expect_binary=True):
                        raise MirrorSwitchRequested(
                            "镜像返回 HTML/错误页", poisoned=True
                        )

                    parsed_range = (
                        parse_content_range(probe_resp.headers.get("content-range", ""))
                        if probe_resp.status_code == 206
                        and not has_non_identity_encoding(probe_resp.headers)
                        else None
                    )
                    if parsed_range is not None and parsed_range[2] is not None:
                        probed_total = parsed_range[2]
                        if total_size is not None and probed_total != total_size:
                            raise MirrorSwitchRequested(
                                f"远端总长不匹配 ({probed_total} != {total_size})",
                                poisoned=True,
                            )
                        total_size = probed_total
                        supports_range = True
                    else:
                        supports_range = False
                        cl_raw = probe_resp.headers.get("content-length")
                        if cl_raw and cl_raw.isdigit():
                            probed_total = int(cl_raw)
                            if total_size is not None and probed_total != total_size:
                                raise MirrorSwitchRequested(
                                    f"远端长度不匹配 ({probed_total} != {total_size})",
                                    poisoned=True,
                                )
                            total_size = probed_total

                # 情况 A：支持 Range 且已知总长 -> 走块位图无损并发引擎
                if supports_range and total_size is not None and total_size > 0:
                    if sidecar is None:
                        sidecar = _ChunkSidecar(
                            sidecar_path,
                            total_size=total_size,
                            chunk_size=chunk_size,
                            expected_hash=expected_digest,
                        )
                        resumed_bytes = sidecar.load_if_compatible(partial_path)
                        if resumed_bytes == 0:

                            def _preallocate() -> None:
                                with partial_path.open("wb") as handle:
                                    handle.truncate(total_size)

                            await _run_file_worker(_preallocate)
                            sidecar.save()

                    has_faster_alternative = (idx + 1) < len(candidates)
                    mirror_elapsed, mirror_bytes = await _run_chunked_on_mirror(
                        http_client,
                        candidate,
                        partial_path,
                        sidecar,
                        max_concurrency=max(
                            1,
                            min(
                                max_concurrency,
                                2 if total_size < 8 * 1024 * 1024 else max_concurrency,
                            ),
                        ),
                        rate_limiter=rate_limiter,
                        progress=progress,
                        has_alternative=has_faster_alternative,
                        failover_count=failover_count,
                        slow_grace_seconds=slow_grace_seconds,
                        slow_sustain_seconds=slow_sustain_seconds,
                        base_slow_threshold_bps=base_slow_threshold_bps,
                        min_remaining_for_switch=min_remaining_for_switch,
                    )
                    if health is not None and mirror_bytes > 0 and mirror_elapsed > 0:
                        health.record_success(
                            fp,
                            candidate.mirror_id,
                            ttfb_ms=ttfb_ms,
                            bw_bps=mirror_bytes / mirror_elapsed,
                            supports_range=True,
                        )
                    digest = await _verify_and_finalize(
                        partial_path, destination, total_size, expected_digest
                    )
                    sidecar.remove()
                    return ChunkedDownloadResult(
                        size=total_size,
                        sha256=digest,
                        active_mirror=candidate.mirror_id,
                        engine="httpx_chunked",
                        failover_count=failover_count,
                        resumed_bytes=resumed_bytes,
                        duration_seconds=max(0.001, time.monotonic() - started_total),
                    )

                # 情况 B：不支持 206，且尚未有已完成的块 -> 走单流下载兜底
                if sidecar is not None and sidecar.completed_bytes() > 0:
                    raise MirrorSwitchRequested(
                        "候选镜像不支持 206，跳过以保留已有分块进度"
                    )

                stream_bytes, stream_elapsed = await _run_single_stream(
                    http_client,
                    candidate,
                    partial_path,
                    expected_size=total_size,
                    rate_limiter=rate_limiter,
                    progress=progress,
                )
                if health is not None and stream_bytes > 0 and stream_elapsed > 0:
                    health.record_success(
                        fp,
                        candidate.mirror_id,
                        ttfb_ms=ttfb_ms,
                        bw_bps=stream_bytes / stream_elapsed,
                        supports_range=False,
                    )
                digest = await _verify_and_finalize(
                    partial_path,
                    destination,
                    total_size or stream_bytes,
                    expected_digest,
                )
                sidecar_path.unlink(missing_ok=True)
                return ChunkedDownloadResult(
                    size=stream_bytes,
                    sha256=digest,
                    active_mirror=candidate.mirror_id,
                    engine="httpx",
                    failover_count=failover_count,
                    resumed_bytes=0,
                    duration_seconds=max(0.001, time.monotonic() - started_total),
                )

            except MirrorSwitchRequested as switch_err:
                last_error = switch_err
                if health is not None:
                    health.record_failure(
                        fp,
                        candidate.mirror_id,
                        reason=str(switch_err),
                        poisoned=switch_err.poisoned,
                    )
                if on_event is not None:
                    on_event(
                        "mirror_failover",
                        candidate.mirror_id,
                        f"镜像 {candidate.name} 异常/低速（{switch_err}），准备无损切源",
                    )
                if sidecar is not None:
                    sidecar.save()
                continue
            except (
                httpx.TransportError,
                httpx.HTTPStatusError,
                TimeoutError,
            ) as net_err:
                last_error = net_err
                if health is not None:
                    health.record_failure(
                        fp, candidate.mirror_id, reason=type(net_err).__name__
                    )
                if on_event is not None:
                    on_event(
                        "mirror_failover",
                        candidate.mirror_id,
                        f"镜像 {candidate.name} 网络异常（{type(net_err).__name__}），准备无损切源",
                    )
                if sidecar is not None:
                    sidecar.save()
                continue

        raise RuntimeError(
            f"全部候选镜像下载失败: {last_error}"
            if last_error is not None
            else "全部候选镜像下载失败"
        )
    finally:
        if owns_client:
            await http_client.aclose()


async def _run_chunked_on_mirror(
    client: httpx.AsyncClient,
    candidate: MirrorCandidate,
    partial_path: Path,
    sidecar: _ChunkSidecar,
    *,
    max_concurrency: int,
    rate_limiter: PriorityRateLimiter | None,
    progress: ProgressCallback | None,
    has_alternative: bool,
    failover_count: int,
    slow_grace_seconds: float,
    slow_sustain_seconds: float,
    base_slow_threshold_bps: int,
    min_remaining_for_switch: int,
) -> tuple[float, int]:
    """在单个镜像上并发拉取所有未完成分块，遇到持续低速或错误时立刻取消在途块保留已完成块。"""
    pending = sidecar.pending_indices()
    if not pending:
        return 0.001, 0

    queue: asyncio.Queue[int] = asyncio.Queue()
    for idx in pending:
        queue.put_nowait(idx)

    total_size = sidecar.total_size
    completed_so_far = sidecar.completed_bytes()
    mirror_received = 0
    started = time.monotonic()
    last_report_at = started
    last_window_at = started
    last_window_bytes = 0
    slow_since: float | None = None
    last_throttle_waits = rate_limiter.throttle_waits if rate_limiter else 0
    file_lock = asyncio.Lock()
    abort_event = asyncio.Event()
    abort_error: list[BaseException] = []

    def trigger_abort(err: BaseException) -> None:
        if not abort_error:
            abort_error.append(err)
        abort_event.set()

    async def write_chunk_bytes(offset: int, payload: bytes) -> None:
        def _write() -> None:
            with partial_path.open("r+b") as handle:
                handle.seek(offset)
                handle.write(payload)

        async with file_lock:
            await _run_file_worker(_write)

    async def worker() -> None:
        nonlocal completed_so_far, mirror_received, last_report_at
        while not abort_event.is_set():
            try:
                chunk_idx = queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            start, end = sidecar.chunk_bounds(chunk_idx)
            expected_len = end - start + 1
            try:
                async with client.stream(
                    "GET",
                    candidate.url,
                    headers={
                        "User-Agent": "AutoMasGui",
                        "Range": f"bytes={start}-{end}",
                    },
                ) as resp:
                    if resp.status_code != 206:
                        raise MirrorSwitchRequested(
                            f"分块请求未返回 206（HTTP {resp.status_code}）"
                        )
                    if has_non_identity_encoding(resp.headers):
                        raise MirrorSwitchRequested(
                            "Range 响应携带压缩编码，拒绝写入", poisoned=True
                        )
                    cr = parse_content_range(resp.headers.get("content-range", ""))
                    if (
                        cr is None
                        or cr[0] != start
                        or cr[1] != end
                        or cr[2] != total_size
                    ):
                        raise MirrorSwitchRequested(
                            "Content-Range 与请求分块或总长不符", poisoned=True
                        )

                    buf = bytearray()
                    checked_magic = start > 0
                    async for piece in resp.aiter_bytes(chunk_size=65536):
                        if abort_event.is_set():
                            return
                        if rate_limiter is not None:
                            await rate_limiter.consume(len(piece))
                        if not checked_magic:
                            checked_magic = True
                            if is_html_or_error_payload(
                                resp.headers.get("content-type", ""),
                                piece,
                                expect_binary=True,
                            ):
                                raise MirrorSwitchRequested(
                                    "首块命中 HTML/错误页特征", poisoned=True
                                )
                        buf.extend(piece)
                        mirror_received += len(piece)
                        now = time.monotonic()
                        if progress is not None and (now - last_report_at) >= 0.2:
                            last_report_at = now
                            elapsed = max(0.05, now - started)
                            in_flight_done = min(
                                total_size, completed_so_far + len(buf)
                            )
                            await progress(
                                in_flight_done, total_size, mirror_received / elapsed
                            )

                    if len(buf) != expected_len:
                        raise MirrorSwitchRequested(
                            f"分块截断 ({len(buf)} != {expected_len})"
                        )
                    await write_chunk_bytes(start, bytes(buf))
                    sidecar.mark_done(chunk_idx)
                    completed_so_far += expected_len
                    sidecar.save()
                    if progress is not None:
                        elapsed = max(0.05, time.monotonic() - started)
                        await progress(
                            min(total_size, completed_so_far),
                            total_size,
                            mirror_received / elapsed,
                        )
            except BaseException as exc:
                if not isinstance(exc, asyncio.CancelledError):
                    trigger_abort(exc)
                return

    async def monitor_slow() -> None:
        nonlocal last_window_at, last_window_bytes, slow_since, last_throttle_waits
        if not has_alternative or failover_count >= MAX_FAILOVER_SWITCHES:
            return
        while not abort_event.is_set():
            await asyncio.sleep(0.5)
            now = time.monotonic()
            if (now - started) < slow_grace_seconds:
                last_window_at = now
                last_window_bytes = mirror_received
                continue
            remaining = total_size - completed_so_far
            if remaining < min_remaining_for_switch:
                return
            dt = max(0.1, now - last_window_at)
            delta = mirror_received - last_window_bytes
            window_bps = delta / dt
            last_window_at = now
            last_window_bytes = mirror_received

            # 限速感知：若窗口内发生了限速等待，按限速后动态阈值评估（绝不把限速误判为慢镜）
            cur_waits = rate_limiter.throttle_waits if rate_limiter else 0
            was_throttled = cur_waits > last_throttle_waits
            last_throttle_waits = cur_waits
            active_limit = rate_limiter.active_limit_bps if rate_limiter else 0
            threshold = compute_slow_threshold_bps(
                active_limit, base_threshold_bps=base_slow_threshold_bps
            )
            if was_throttled and active_limit > 0 and window_bps >= threshold:
                slow_since = None
                continue
            if window_bps < threshold:
                if slow_since is None:
                    slow_since = now
                elif (now - slow_since) >= slow_sustain_seconds:
                    trigger_abort(
                        MirrorSwitchRequested(
                            f"持续低速 ({window_bps / 1024:.1f} KB/s < 阈值 {threshold / 1024:.1f} KB/s)"
                        )
                    )
                    return
            else:
                slow_since = None

    worker_count = max(1, min(max_concurrency, len(pending)))
    workers = [asyncio.create_task(worker()) for _ in range(worker_count)]
    monitor = asyncio.create_task(monitor_slow())
    abort_wait = asyncio.create_task(abort_event.wait())
    done_workers = asyncio.gather(*workers)
    try:
        finished, _ = await asyncio.wait(
            {done_workers, abort_wait}, return_when=asyncio.FIRST_COMPLETED
        )
        if abort_wait in finished and abort_event.is_set():
            for w in workers:
                w.cancel()
        else:
            abort_wait.cancel()
    finally:
        abort_event.set()
        monitor.cancel()
        abort_wait.cancel()
        for w in workers:
            if not w.done():
                w.cancel()
        # 强收口：反复屏蔽取消，确认 monitor、abort_wait 与所有分块写线程全部结束后再切源或返回
        all_tasks = [*workers, monitor, abort_wait]
        pending_cancel: asyncio.CancelledError | None = None
        while any(not task.done() for task in all_tasks):
            try:
                await asyncio.shield(asyncio.gather(*all_tasks, return_exceptions=True))
            except asyncio.CancelledError as err:
                pending_cancel = err
        if done_workers.done() and not done_workers.cancelled():
            done_workers.exception()
        if pending_cancel is not None:
            raise pending_cancel

    if abort_error:
        raise abort_error[0]

    return max(0.001, time.monotonic() - started), mirror_received


async def _run_single_stream(
    client: httpx.AsyncClient,
    candidate: MirrorCandidate,
    partial_path: Path,
    *,
    expected_size: int | None,
    rate_limiter: PriorityRateLimiter | None,
    progress: ProgressCallback | None,
) -> tuple[int, float]:
    started = time.monotonic()
    downloaded = 0
    last_report = started
    async with client.stream(
        "GET", candidate.url, headers={"User-Agent": "AutoMasGui"}
    ) as resp:
        resp.raise_for_status()
        total = expected_size or int(resp.headers.get("content-length") or 0)
        ct = resp.headers.get("content-type", "")
        checked_magic = False
        async with _download_sink(partial_path, "wb") as handle:
            async for piece in resp.aiter_bytes(chunk_size=65536):
                if rate_limiter is not None:
                    await rate_limiter.consume(len(piece))
                if not checked_magic:
                    checked_magic = True
                    if is_html_or_error_payload(ct, piece, expect_binary=True):
                        raise MirrorSwitchRequested(
                            "单流响应命中 HTML/错误页特征", poisoned=True
                        )
                await _run_file_worker(handle.write, piece)
                downloaded += len(piece)
                now = time.monotonic()
                if progress is not None and (now - last_report) >= 0.2:
                    last_report = now
                    await progress(
                        downloaded, total, downloaded / max(0.05, now - started)
                    )
    if progress is not None:
        await progress(
            downloaded,
            expected_size or downloaded,
            downloaded / max(0.05, time.monotonic() - started),
        )
    return downloaded, max(0.001, time.monotonic() - started)


async def _verify_and_finalize(
    partial_path: Path,
    destination: Path,
    expected_size: int,
    expected_sha256: str | None,
) -> str:
    def _hash() -> tuple[int, str]:
        size = partial_path.stat().st_size
        with partial_path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        return size, digest

    actual_size, actual_digest = await _run_file_worker(_hash)
    if expected_size > 0 and actual_size != expected_size:
        raise MirrorSwitchRequested(
            f"落盘大小不符 ({actual_size} != {expected_size})", poisoned=True
        )
    if expected_sha256 and actual_digest != expected_sha256:
        partial_path.unlink(missing_ok=True)
        raise MirrorSwitchRequested("SHA-256 校验失败", poisoned=True)
    os.replace(partial_path, destination)
    return actual_digest
