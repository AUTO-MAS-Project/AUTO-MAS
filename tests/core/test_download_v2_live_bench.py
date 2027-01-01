"""本机真实 TCP 回环实测：多镜像分块吞吐、无损切源、异步并发 Range ZIP 重建与预下载限速/提权。"""

from __future__ import annotations

import asyncio
import hashlib
import http.server
import io
import socketserver
import threading
import time
import zipfile
from pathlib import Path

import pytest

from app.core.download import (
    MirrorCandidate,
    PriorityRateLimiter,
    TokenBucket,
    download_with_mirrors,
    rebuild_zip_async,
)


class _ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _start_range_server(
    payload: bytes,
    *,
    fail_after_range_hits: int | None = None,
):
    """启动真实本机 TCP HTTP Range 服务器，可选在第 N 次分块请求后模拟 502 故障。"""
    lock = threading.Lock()
    stats = {"range_hits": 0, "bytes_sent": 0}

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):
            return

        def do_GET(self):
            rng = self.headers.get("Range")
            total = len(payload)
            if rng and rng.startswith("bytes="):
                start_s, end_s = rng[6:].split("-", 1)
                start = int(start_s)
                end = min(total - 1, int(end_s) if end_s else total - 1)
                is_probe = start == 0 and end == 0
                if not is_probe:
                    with lock:
                        stats["range_hits"] += 1
                        hit = stats["range_hits"]
                    if (
                        fail_after_range_hits is not None
                        and hit > fail_after_range_hits
                    ):
                        body = b"bad gateway"
                        self.send_response(502)
                        self.send_header("Content-Length", str(len(body)))
                        self.send_header("Connection", "close")
                        self.end_headers()
                        self.wfile.write(body)
                        return
                part = payload[start : end + 1]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
                self.send_header("Content-Length", str(len(part)))
                self.send_header("Content-Type", "application/octet-stream")
                self.end_headers()
                self.wfile.write(part)
                with lock:
                    stats["bytes_sent"] += len(part)
                return

            self.send_response(200)
            self.send_header("Content-Length", str(total))
            self.send_header("Content-Type", "application/octet-stream")
            self.end_headers()
            self.wfile.write(payload)
            with lock:
                stats["bytes_sent"] += total

    server = _ThreadedHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}/asset.bin", stats


def _make_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        for name, data in entries.items():
            info = zipfile.ZipInfo(name, date_time=(2026, 12, 31, 0, 0, 0))
            zf.writestr(info, data)
    return buf.getvalue()


@pytest.mark.asyncio
async def test_live_tcp_chunked_throughput_and_lossless_failover(tmp_path: Path):
    """真实本机 TCP 16 MiB 分块下载与中途无损切源实测。"""
    payload = (bytes(range(256)) * 64) * 1024  # 16 MiB
    expected_sha = hashlib.sha256(payload).hexdigest()

    # 1. 纯吞吐基准（16 MiB, 4 并发）
    srv_fast, url_fast, _ = _start_range_server(payload)
    try:
        dest1 = tmp_path / "bench-16mb.bin"
        t0 = time.monotonic()
        res1 = await download_with_mirrors(
            [MirrorCandidate("local_fast", "本机高速镜像", "sync", url_fast)],
            dest1,
            expected_size=len(payload),
            expected_sha256=expected_sha,
            chunk_size=2 * 1024 * 1024,
            max_concurrency=4,
        )
        dt = max(0.001, time.monotonic() - t0)
        mbps = (len(payload) / (1024 * 1024)) / dt
        print(
            f"\n[LIVE BENCH] 16 MiB chunked HTTP: {dt * 1000:.1f} ms ({mbps:.1f} MB/s)"
        )
        assert res1.sha256 == expected_sha
        assert dest1.stat().st_size == len(payload)
    finally:
        srv_fast.shutdown()
        srv_fast.server_close()

    # 2. 真实 TCP 无损切源（镜像 A 下完 3 块后 502，镜像 B 只补拉剩余 5 块）
    srv_a, url_a, stats_a = _start_range_server(payload, fail_after_range_hits=3)
    srv_b, url_b, stats_b = _start_range_server(payload)
    try:
        dest2 = tmp_path / "failover-16mb.bin"
        res2 = await download_with_mirrors(
            [
                MirrorCandidate("local_a", "本机镜像A", "sync", url_a),
                MirrorCandidate("local_b", "本机镜像B", "sync", url_b),
            ],
            dest2,
            expected_size=len(payload),
            expected_sha256=expected_sha,
            chunk_size=2 * 1024 * 1024,  # 8 chunks total
            max_concurrency=1,
        )
        assert res2.sha256 == expected_sha
        assert res2.active_mirror == "local_b"
        assert res2.failover_count == 1
        assert stats_a["range_hits"] >= 3
        assert stats_b["range_hits"] == 5
        print(
            f"[LIVE FAILOVER] Mirror A served 3 chunks, Mirror B finished remaining "
            f"{stats_b['range_hits']} chunks (0 wasted chunks)"
        )
    finally:
        srv_a.shutdown()
        srv_a.server_close()
        srv_b.shutdown()
        srv_b.server_close()


@pytest.mark.asyncio
async def test_live_tcp_async_range_zip_rebuild_benchmark(tmp_path: Path):
    """真实本机 TCP 12 MiB ZIP 增量重建实测（95% 资产未变，验证省流量与 SHA-256 精确一致）。"""
    static_a = b"A" * (6 * 1024 * 1024)
    static_b = b"B" * (5 * 1024 * 1024)
    old_zip = _make_zip(
        {
            "assets/model_a.bin": static_a,
            "assets/model_b.bin": static_b,
            "bin/core.dll": b"OLD-CORE-" * 50000,
        }
    )
    new_zip = _make_zip(
        {
            "assets/model_a.bin": static_a,
            "assets/model_b.bin": static_b,
            "bin/core.dll": b"NEW-CORE-" * 50000,
        }
    )
    baseline = tmp_path / "old.zip"
    baseline.write_bytes(old_zip)
    new_sha = hashlib.sha256(new_zip).hexdigest()

    srv, url, stats = _start_range_server(new_zip)
    try:
        dest = tmp_path / "rebuilt.zip"
        t0 = time.monotonic()
        res = await rebuild_zip_async(
            baseline,
            [MirrorCandidate("local_zip", "本机ZIP镜像", "sync", url)],
            dest,
            expected_sha256=new_sha,
            expected_size=len(new_zip),
            max_concurrency=6,
        )
        dt = max(0.001, time.monotonic() - t0)
        saved_pct = (res.saved_bytes / len(new_zip)) * 100
        print(
            f"\n[LIVE RANGE ZIP] {len(new_zip) / 1024**2:.1f} MiB archive rebuilt in "
            f"{dt * 1000:.1f} ms | remote={res.remote_bytes / 1024:.1f} KiB | "
            f"saved={saved_pct:.1f}% | requests={res.range_requests}"
        )
        assert res.sha256 == new_sha
        assert dest.read_bytes() == new_zip
        assert saved_pct > 90.0
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.asyncio
async def test_live_tcp_prefetch_rate_limit_and_midflight_promote(tmp_path: Path):
    """真实本机 TCP 预下载 1 MB/s 限速 + 中途前台提权全速收尾实测。"""
    payload = b"X" * (4 * 1024 * 1024)  # 4 MiB
    expected_sha = hashlib.sha256(payload).hexdigest()
    bucket = TokenBucket(limit_bps=1024 * 1024)  # 1 MB/s
    limiter = PriorityRateLimiter(bucket, priority="prefetch")

    srv, url, _ = _start_range_server(payload)
    try:
        dest = tmp_path / "throttled.bin"
        promoted_at = 0.0

        async def promote_soon():
            nonlocal promoted_at
            await asyncio.sleep(0.45)
            promoted_at = time.monotonic()
            limiter.promote_to_foreground()

        t0 = time.monotonic()
        promo_task = asyncio.create_task(promote_soon())
        res = await download_with_mirrors(
            [MirrorCandidate("local_cap", "本机限速测试源", "sync", url)],
            dest,
            expected_size=len(payload),
            expected_sha256=expected_sha,
            chunk_size=512 * 1024,
            max_concurrency=2,
            rate_limiter=limiter,
        )
        await promo_task
        total_dt = time.monotonic() - t0
        tail_dt = time.monotonic() - promoted_at
        print(
            f"\n[LIVE PROMOTE] 4 MiB prefetch(1 MB/s) promoted at 450ms -> "
            f"finished in {total_dt * 1000:.0f} ms (post-promote tail: {tail_dt * 1000:.0f} ms)"
        )
        assert res.sha256 == expected_sha
        # 未提权按 1 MB/s 需要 ~3.75s；0.45s 提权后应迅速全速完成（< 1.8s）
        assert total_dt < 1.8
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.asyncio
async def test_live_tcp_chunked_cancel_drains_active_write_threads(
    tmp_path: Path, monkeypatch
):
    """取消分块下载时必须强收口等待全部写线程退出，返回后不再发生任何落盘写入。"""
    from app.core.download import chunked_http

    payload = (bytes(range(256)) * 16) * 1024  # 4 MiB
    expected_sha = hashlib.sha256(payload).hexdigest()
    srv, url, _ = _start_range_server(payload)

    write_started = threading.Event()
    allow_write_finish = threading.Event()
    active_writers = 0
    writes_after_cancel = 0
    cancel_returned = False
    state_lock = threading.Lock()
    orig_worker = chunked_http._run_file_worker

    async def tracked_worker(fn, *args):
        def wrapped():
            nonlocal active_writers, writes_after_cancel
            with state_lock:
                active_writers += 1
                if cancel_returned:
                    writes_after_cancel += 1
            if fn.__name__ == "_write":
                write_started.set()
                allow_write_finish.wait(timeout=5.0)
            try:
                return fn(*args)
            finally:
                with state_lock:
                    active_writers -= 1

        return await orig_worker(wrapped)

    monkeypatch.setattr(chunked_http, "_run_file_worker", tracked_worker)

    try:
        dest = tmp_path / "cancelled.bin"
        task = asyncio.create_task(
            download_with_mirrors(
                [MirrorCandidate("local_cancel", "本机取消测试源", "sync", url)],
                dest,
                expected_size=len(payload),
                expected_sha256=expected_sha,
                chunk_size=512 * 1024,
                max_concurrency=2,
            )
        )
        await asyncio.to_thread(write_started.wait, 5.0)
        assert write_started.is_set()

        task.cancel()
        # 写线程尚未放行前，下载协程不得提前结束
        await asyncio.sleep(0.08)
        assert not task.done()

        allow_write_finish.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        with state_lock:
            cancel_returned = True
            still_writing = active_writers
        assert still_writing == 0
        await asyncio.sleep(0.05)
        assert writes_after_cancel == 0
    finally:
        allow_write_finish.set()
        srv.shutdown()
        srv.server_close()


@pytest.mark.asyncio
async def test_live_tcp_legacy_prefetch_request_throttled_and_promoted(
    tmp_path: Path, monkeypatch
):
    """存量插件请求（仅 url + rid，无 v2 字段）走默认传输时，后台预下载真实限速且提权后立刻全速完成。"""
    from app.core import Config
    from app.core.background_tasks import BackgroundTaskRegistry
    from app.core.downloads import DownloadManager
    from app.models.config import GlobalConfig
    from app.models.schema import DownloadRequest
    from tests.config_support import activate_config

    monkeypatch.setattr(Config, "setting", await activate_config(GlobalConfig.build()))
    payload = b"L" * (1024 * 1024)  # 1 MiB
    srv, url, _ = _start_range_server(payload)
    registry = BackgroundTaskRegistry()
    manager = DownloadManager()
    manager.initialize(
        directory=tmp_path / "downloads",
        max_running=2,
        attempts=1,
        retry_delay=0,
        background=registry,
    )
    # 设为 256 KB/s（不提权 1 MiB 需要约 3.5~4s）
    manager.set_prefetch_rate_limit(enabled=True, limit_kbps=256)

    try:
        legacy_req = DownloadRequest(url=url, rid="v1.0.0")
        assert manager.request(
            legacy_req,
            owner="task:legacy-maa",
            priority="prefetch",
            display_name="MAA 资源",
            category="script",
        )
        # 0.35s 时必然仍在限速传输中（不会像无限制回环那样 ~20ms 完成）
        await asyncio.sleep(0.35)
        mid = manager.query(legacy_req)
        assert mid.state == "running"
        assert mid.priority == "prefetch"
        assert mid.rate_limit_kbps == 256

        t_promote = time.monotonic()
        assert manager.promote(legacy_req.cache_key)
        final_snap = await manager.wait(legacy_req)
        tail_dt = time.monotonic() - t_promote

        assert final_snap.state == "succeeded"
        assert final_snap.path is not None
        assert Path(final_snap.path).read_bytes() == payload
        assert final_snap.priority == "foreground"
        assert final_snap.rate_limit_kbps == 0
        # 提权后剩余部分应在 1.2s 内全速收尾
        assert tail_dt < 1.2
    finally:
        assert await manager.shutdown_all()
        assert await registry.shutdown(timeout=2)
        srv.shutdown()
        srv.server_close()
