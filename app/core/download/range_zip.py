"""升级版异步并发 Range ZIP 增量重建引擎：区间合并、并发拉取、流式哈希与多镜像无损切源。"""

from __future__ import annotations

import asyncio
import hashlib
import io
import os
import struct
import time
import zipfile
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
from app.services.common.update.transport import _run_file_worker
from app.utils.common.zip_range import parse_content_range

ProgressCallback = Callable[[int, int, float], Awaitable[None]]
EventCallback = Callable[[str, str | None, str], None]

COALESCE_GAP_BYTES = 96 * 1024  # 相邻间隔 < 96 KiB 合并为单次 Range 请求
MAX_COALESCED_SPAN = 4 * 1024 * 1024  # 单次合并区间上限 4 MiB（过大拆成并发段）
REMOTE_TRAFFIC_FUSE_RATIO = 0.40  # 远端拉取占比超 40% 自动放弃转全量
TAIL_PROBE_BYTES = 128 * 1024


class RangeRebuildFallback(RuntimeError):
    """Range 增量重建触发熔断或不可行，通知上层无感降级到全量通道。"""


@dataclass
class RangeRebuildResult:
    """异步并发 Range ZIP 重建结果。"""

    size: int
    sha256: str
    reused_entries: int
    changed_entries: int
    remote_bytes: int
    saved_bytes: int
    range_requests: int
    active_mirror: str
    failover_count: int
    duration_seconds: float


@dataclass(frozen=True)
class _CopySegment:
    """最终拼装计划中的一段连续字节（来自本地基线或远端区间）。"""

    source: str  # "baseline" | "remote"
    start: int
    length: int


def coalesce_ranges(
    spans: list[tuple[int, int]],
    *,
    max_gap: int = COALESCE_GAP_BYTES,
    max_span: int = MAX_COALESCED_SPAN,
) -> list[tuple[int, int]]:
    """合并相邻小区间并拆分超大区间，返回闭区间列表 ``[(start, end), ...]``。"""
    if not spans:
        return []
    ordered = sorted(spans, key=lambda item: item[0])
    merged: list[tuple[int, int]] = []
    cur_s, cur_e = ordered[0]
    for s, e in ordered[1:]:
        if s <= cur_e + 1 + max_gap and (max(cur_e, e) - cur_s + 1) <= max_span:
            cur_e = max(cur_e, e)
        else:
            merged.append((cur_s, cur_e))
            cur_s, cur_e = s, e
    merged.append((cur_s, cur_e))

    # 拆分超过 max_span 的大段以利于并发拉取
    result: list[tuple[int, int]] = []
    for s, e in merged:
        pos = s
        while pos <= e:
            chunk_end = min(e, pos + max_span - 1)
            result.append((pos, chunk_end))
            pos = chunk_end + 1
    return result


async def _fetch_range_once(
    client: httpx.AsyncClient,
    url: str,
    start: int,
    end: int,
    *,
    expected_total: int | None = None,
    rate_limiter: PriorityRateLimiter | None = None,
) -> tuple[bytes, int]:
    """发起单次严格 206 Range 请求并校验响应头与防脏数据特征。"""
    async with client.stream(
        "GET",
        url,
        headers={"User-Agent": "AutoMasGui", "Range": f"bytes={start}-{end}"},
    ) as resp:
        if resp.status_code != 206:
            raise RuntimeError(f"HTTP {resp.status_code}（非 206）")
        if has_non_identity_encoding(resp.headers):
            raise RuntimeError("Range 响应携带压缩编码")
        cr = parse_content_range(resp.headers.get("content-range", ""))
        if cr is None or cr[0] != start or cr[1] != end or cr[2] is None:
            raise RuntimeError("Content-Range 不匹配")
        total = cr[2]
        if expected_total is not None and total != expected_total:
            raise RuntimeError(f"总长不一致 ({total} != {expected_total})")
        ct = resp.headers.get("content-type", "")
        buf = bytearray()
        checked = False
        async for chunk in resp.aiter_bytes(chunk_size=65536):
            if rate_limiter is not None:
                await rate_limiter.consume(len(chunk))
            if not checked and start == 0:
                checked = True
                if is_html_or_error_payload(ct, chunk, expect_binary=True):
                    raise RuntimeError("响应命中 HTML/错误页特征")
            buf.extend(chunk)
        expected_len = end - start + 1
        if len(buf) != expected_len:
            raise RuntimeError(f"区间截断 ({len(buf)} != {expected_len})")
        return bytes(buf), total


def _parse_eocd_and_cd_bounds(tail: bytes, total_size: int) -> tuple[int, int]:
    """从 ZIP 尾部字节解析中央目录偏移和长度（支持常规 ZIP 与 ZIP64 定位）。"""
    eocd_pos = tail.rfind(b"PK\x05\x06")
    if eocd_pos < 0 or eocd_pos + 22 > len(tail):
        raise RangeRebuildFallback("未在远端尾部找到有效的 ZIP EOCD 记录")
    _, _, _, _, cd_size, cd_offset, _ = struct.unpack_from(
        "<HHHHIIH", tail, eocd_pos + 4
    )
    if cd_size == 0xFFFFFFFF or cd_offset == 0xFFFFFFFF:
        raise RangeRebuildFallback("暂不对 ZIP64 超大归档走 Range 增量，回退全量")
    if cd_offset + cd_size > total_size:
        raise RangeRebuildFallback("ZIP 中央目录越界")
    return cd_offset, cd_size


def _parse_remote_zip_infolist(
    cd_and_eocd: bytes, cd_offset: int, total_size: int
) -> list[zipfile.ZipInfo]:
    """利用标准库 zipfile 解析合成的最小虚拟 ZIP 尾部以获取完整条目表。"""

    class _SparseTailIO(io.RawIOBase):
        def __init__(self) -> None:
            self._pos = 0

        def readable(self) -> bool:
            return True

        def seekable(self) -> bool:
            return True

        def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
            if whence == io.SEEK_SET:
                self._pos = offset
            elif whence == io.SEEK_CUR:
                self._pos += offset
            elif whence == io.SEEK_END:
                self._pos = total_size + offset
            return self._pos

        def tell(self) -> int:
            return self._pos

        def read(self, size: int = -1) -> bytes:
            if self._pos >= total_size:
                return b""
            end = total_size if size < 0 else min(total_size, self._pos + size)
            if self._pos < cd_offset:
                raise RangeRebuildFallback("解析中央目录时越界读取数据区")
            rel_start = self._pos - cd_offset
            rel_end = end - cd_offset
            chunk = cd_and_eocd[rel_start:rel_end]
            self._pos += len(chunk)
            return chunk

    with zipfile.ZipFile(_SparseTailIO()) as zf:
        return sorted(zf.infolist(), key=lambda item: item.header_offset)


def _local_data_offset(stream: io.BufferedReader, info: zipfile.ZipInfo) -> int:
    stream.seek(info.header_offset)
    hdr = stream.read(30)
    if len(hdr) != 30 or hdr[:4] != b"PK\x03\x04":
        raise RangeRebuildFallback("本地基线 ZIP 本地头损坏")
    name_len, extra_len = struct.unpack_from("<HH", hdr, 26)
    return info.header_offset + 30 + name_len + extra_len


async def rebuild_zip_async(
    baseline: Path,
    candidates: list[MirrorCandidate],
    destination: Path,
    *,
    expected_sha256: str,
    expected_size: int | None = None,
    proxy: httpx.Proxy | None = None,
    timeout: float = 30.0,
    max_concurrency: int = 6,
    max_remote_ratio: float = REMOTE_TRAFFIC_FUSE_RATIO,
    max_changed_entries: int = 3000,
    rate_limiter: PriorityRateLimiter | None = None,
    health: MirrorHealthStore | None = None,
    progress: ProgressCallback | None = None,
    on_event: EventCallback | None = None,
    client: httpx.AsyncClient | None = None,
) -> RangeRebuildResult:
    """异步并发多镜像 Range ZIP 重建：支持区间合并、40% 流量熔断、低速/故障无损切镜与流式 SHA-256。"""
    if not baseline.is_file():
        raise RangeRebuildFallback("缺少可用本地基线归档")
    if not candidates:
        raise RangeRebuildFallback("没有支持 206 Range 的候选镜像")
    digest_expected = expected_sha256.strip().lower()
    if not digest_expected:
        raise RangeRebuildFallback("Range 重建必须提供官方 SHA-256")

    started = time.monotonic()
    fp = proxy_fingerprint(proxy)
    owns_client = client is None
    http_client = client or httpx.AsyncClient(
        proxy=proxy,
        follow_redirects=True,
        timeout=httpx.Timeout(timeout, connect=min(timeout, 15.0)),
    )

    failover_count = 0
    mirror_idx = 0
    range_requests = 0

    async def fetch_with_failover(
        start: int, end: int, *, total_hint: int | None
    ) -> tuple[bytes, int]:
        nonlocal mirror_idx, failover_count, range_requests
        last_exc: Exception | None = None
        while mirror_idx < len(candidates):
            cand = candidates[mirror_idx]
            try:
                range_requests += 1
                t0 = time.monotonic()
                data, total = await _fetch_range_once(
                    http_client,
                    cand.url,
                    start,
                    end,
                    expected_total=total_hint,
                    rate_limiter=rate_limiter,
                )
                if health is not None and len(data) > 0:
                    dt = max(0.005, time.monotonic() - t0)
                    health.record_success(
                        fp,
                        cand.mirror_id,
                        bw_bps=len(data) / dt,
                        supports_range=True,
                    )
                return data, total
            except Exception as exc:
                last_exc = exc
                if health is not None:
                    health.record_failure(
                        fp,
                        cand.mirror_id,
                        reason=str(exc),
                        supports_range=False if "非 206" in str(exc) else None,
                    )
                mirror_idx += 1
                if mirror_idx < len(candidates):
                    failover_count += 1
                    if on_event is not None:
                        on_event(
                            "range_failover",
                            candidates[mirror_idx].mirror_id,
                            f"Range 镜像 {cand.name} 失败（{exc}），无损切换至 {candidates[mirror_idx].name}",
                        )
        raise RangeRebuildFallback(f"所有 206 镜像均失败: {last_exc}")

    try:
        if on_event is not None:
            on_event(
                "stage", candidates[0].mirror_id, "目录比对：探测远端 ZIP 中央目录"
            )

        # 1. 探测总长并拉取尾部 EOCD + 中央目录
        _, total_size = await fetch_with_failover(0, 0, total_hint=expected_size)
        if expected_size is not None and total_size != expected_size:
            raise RangeRebuildFallback(
                f"远端 ZIP 大小不一致 ({total_size} != {expected_size})"
            )
        tail_start = max(0, total_size - TAIL_PROBE_BYTES)
        tail_bytes, _ = await fetch_with_failover(
            tail_start, total_size - 1, total_hint=total_size
        )
        cd_offset, cd_size = _parse_eocd_and_cd_bounds(tail_bytes, total_size)
        if cd_offset >= tail_start:
            cd_and_eocd = tail_bytes[cd_offset - tail_start :]
        else:
            cd_and_eocd, _ = await fetch_with_failover(
                cd_offset, total_size - 1, total_hint=total_size
            )

        remote_entries = _parse_remote_zip_infolist(cd_and_eocd, cd_offset, total_size)
        if len(remote_entries) > 100_000 or len(
            {item.filename for item in remote_entries}
        ) != len(remote_entries):
            raise RangeRebuildFallback("远端 ZIP 条目过多或存在重名条目")

        # 2. 比对本地基线条目，批量并发拉取所有需核对的本地文件头（30字节+变长字段）
        with zipfile.ZipFile(baseline) as old_zf:
            old_map = {item.filename: item for item in old_zf.infolist()}

        def is_reusable(item: zipfile.ZipInfo) -> bool:
            cand = old_map.get(item.filename)
            return (
                cand is not None
                and not (cand.flag_bits & 1)
                and not (item.flag_bits & 1)
                and (
                    cand.CRC,
                    cand.file_size,
                    cand.compress_size,
                    cand.compress_type,
                )
                == (item.CRC, item.file_size, item.compress_size, item.compress_type)
            )

        changed_count = sum(not is_reusable(item) for item in remote_entries)
        if changed_count > max_changed_entries:
            raise RangeRebuildFallback(
                f"变更条目过多（{changed_count} > {max_changed_entries}），转全量"
            )

        # 读取每个可复用条目的远端本地头 30 字节以精确算出数据偏移（合并成极少数 Range）
        header_spans: list[tuple[int, int]] = []
        for item in remote_entries:
            if is_reusable(item):
                h_end = min(total_size - 1, item.header_offset + 29)
                header_spans.append((item.header_offset, h_end))

        # 对于可复用条目的头探测，把相邻的合并拉取，然后构造完整复制计划
        header_cache: dict[tuple[int, int], bytes] = {}
        if header_spans:
            merged_hdr_spans = coalesce_ranges(header_spans)
            sem = asyncio.Semaphore(max_concurrency)

            async def _pull_hdr(span: tuple[int, int]) -> None:
                async with sem:
                    data, _ = await fetch_with_failover(
                        span[0], span[1], total_hint=total_size
                    )
                    header_cache[span] = data

            await asyncio.gather(*(_pull_hdr(s) for s in merged_hdr_spans))

        def lookup_header(offset: int) -> bytes:
            for (s, e), blob in header_cache.items():
                if s <= offset and offset + 30 <= e + 1:
                    rel = offset - s
                    return blob[rel : rel + 30]
            raise RangeRebuildFallback("未命中本地文件头缓存")

        plan: list[_CopySegment] = []
        remote_needed_spans: list[tuple[int, int]] = []
        reused_entries = 0
        changed_entries = 0
        cursor = 0

        with baseline.open("rb") as old_stream:
            for item in remote_entries:
                if item.flag_bits & 1:
                    raise RangeRebuildFallback("不支持加密 ZIP 条目")
                if is_reusable(item):
                    hdr30 = lookup_header(item.header_offset)
                    if len(hdr30) != 30 or hdr30[:4] != b"PK\x03\x04":
                        raise RangeRebuildFallback("远端 ZIP 本地文件头损坏")
                    name_len, extra_len = struct.unpack_from("<HH", hdr30, 26)
                    data_start = item.header_offset + 30 + name_len + extra_len
                    if data_start + item.compress_size > total_size:
                        raise RangeRebuildFallback("远端 ZIP 条目数据越界")
                    if data_start > cursor:
                        plan.append(_CopySegment("remote", cursor, data_start - cursor))
                        remote_needed_spans.append((cursor, data_start - 1))
                    old_item = old_map[item.filename]
                    old_data_start = _local_data_offset(old_stream, old_item)
                    if item.compress_size > 0:
                        plan.append(
                            _CopySegment("baseline", old_data_start, item.compress_size)
                        )
                    cursor = data_start + item.compress_size
                    reused_entries += 1
                else:
                    changed_entries += 1
            if cursor < total_size:
                # 尾部若包含已拉过的 cd_and_eocd，只拉取 cursor..cd_offset-1
                if cursor < cd_offset:
                    plan.append(_CopySegment("remote", cursor, cd_offset - cursor))
                    remote_needed_spans.append((cursor, cd_offset - 1))
                plan.append(
                    _CopySegment(
                        "cd_tail",
                        max(cursor, cd_offset),
                        total_size - max(cursor, cd_offset),
                    )
                )

        # 3. 区间合并 + 40% 流量熔断判定
        merged_remote = coalesce_ranges(remote_needed_spans)
        planned_remote_bytes = sum(e - s + 1 for s, e in merged_remote) + len(
            cd_and_eocd
        )
        if total_size > 0 and (planned_remote_bytes / total_size) > max_remote_ratio:
            raise RangeRebuildFallback(
                f"远端需拉取占比 {planned_remote_bytes / total_size:.1%} 超过 {max_remote_ratio:.0%} 熔断线，转全量"
            )

        if on_event is not None:
            on_event(
                "stage",
                candidates[min(mirror_idx, len(candidates) - 1)].mirror_id,
                f"并发区间拉取：{len(merged_remote)} 段（约 {planned_remote_bytes / 1024**2:.1f} MiB，复用 {reused_entries} 项）",
            )

        # 4. 异步并发拉取所有合并后的远端区间（遇故障自动无损切镜）
        remote_blobs: dict[tuple[int, int], bytes] = {}
        downloaded_remote = len(cd_and_eocd)
        sem = asyncio.Semaphore(max_concurrency)

        async def _pull_data(span: tuple[int, int]) -> None:
            nonlocal downloaded_remote
            async with sem:
                blob, _ = await fetch_with_failover(
                    span[0], span[1], total_hint=total_size
                )
                remote_blobs[span] = blob
                downloaded_remote += len(blob)
                if progress is not None:
                    elapsed = max(0.05, time.monotonic() - started)
                    await progress(
                        min(planned_remote_bytes, downloaded_remote),
                        planned_remote_bytes,
                        downloaded_remote / elapsed,
                    )

        await asyncio.gather(*(_pull_data(span) for span in merged_remote))

        # 5. 顺序落盘 + 流式增量计算 SHA-256（避免写完再全盘重读）
        def _assemble_and_hash() -> str:
            destination.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = destination.with_name(f"{destination.name}.range.tmp")
            hasher = hashlib.sha256()

            def read_remote_slice(start: int, length: int) -> bytes:
                out = bytearray()
                pos = start
                end = start + length - 1
                for (s, e), blob in remote_blobs.items():
                    if e < pos or s > end:
                        continue
                    ov_s = max(pos, s)
                    ov_e = min(end, e)
                    out.extend(blob[ov_s - s : ov_e - s + 1])
                if len(out) != length:
                    raise RangeRebuildFallback("远端区间拼装缺口")
                return bytes(out)

            try:
                with baseline.open("rb") as old_f, tmp_path.open("wb") as out_f:
                    for seg in plan:
                        if seg.length <= 0:
                            continue
                        if seg.source == "baseline":
                            old_f.seek(seg.start)
                            rem = seg.length
                            while rem > 0:
                                piece = old_f.read(min(rem, 1024 * 1024))
                                if not piece:
                                    raise RangeRebuildFallback("本地基线读取截断")
                                out_f.write(piece)
                                hasher.update(piece)
                                rem -= len(piece)
                        elif seg.source == "cd_tail":
                            rel = seg.start - cd_offset
                            piece = cd_and_eocd[rel : rel + seg.length]
                            out_f.write(piece)
                            hasher.update(piece)
                        else:
                            piece = read_remote_slice(seg.start, seg.length)
                            out_f.write(piece)
                            hasher.update(piece)
                digest = hasher.hexdigest()
                if tmp_path.stat().st_size != total_size or digest != digest_expected:
                    raise RangeRebuildFallback(
                        "Range 重建产物未通过官方整包 SHA-256 校验"
                    )
                os.replace(tmp_path, destination)
                return digest
            finally:
                tmp_path.unlink(missing_ok=True)

        actual_digest = await _run_file_worker(_assemble_and_hash)
        active_id = candidates[min(mirror_idx, len(candidates) - 1)].mirror_id
        saved_bytes = max(0, total_size - planned_remote_bytes)
        if progress is not None:
            elapsed = max(0.05, time.monotonic() - started)
            await progress(total_size, total_size, planned_remote_bytes / elapsed)
        return RangeRebuildResult(
            size=total_size,
            sha256=actual_digest,
            reused_entries=reused_entries,
            changed_entries=changed_entries,
            remote_bytes=planned_remote_bytes,
            saved_bytes=saved_bytes,
            range_requests=range_requests,
            active_mirror=active_id,
            failover_count=failover_count,
            duration_seconds=max(0.001, time.monotonic() - started),
        )
    finally:
        if owns_client:
            await http_client.aclose()
