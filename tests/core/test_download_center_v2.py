"""下载中心 v2 端到端测试：双轨路由、异步并发 Range 重建、低速无损切源、限速提权、镜像测速与新 API。"""

from __future__ import annotations

import asyncio
import hashlib
import io
import time
import zipfile
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from app.api import downloads as downloads_api
from app.core import Config
from app.core.background_tasks import BackgroundTaskRegistry
from app.core.download import (
    ArtifactRouter,
    BaselineStore,
    MirrorCandidate,
    MirrorDefinition,
    MirrorHealthStore,
    MirrorProber,
    MirrorRegistry,
    PriorityRateLimiter,
    TokenBucket,
    coalesce_ranges,
    compute_slow_threshold_bps,
    download_with_mirrors,
    is_html_or_error_payload,
    proxy_fingerprint,
    rebuild_zip_async,
)
from app.core.downloads import DownloadManager
from app.models.config import GlobalConfig
from app.models.schema import DownloadRequest, MirrorChyanHint
from tests.config_support import activate_config


def _build_zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            info = zipfile.ZipInfo(name, date_time=(2026, 12, 31, 0, 0, 0))
            zf.writestr(info, data)
    return buf.getvalue()


def _range_response(blob: bytes, range_header: str | None) -> httpx.Response:
    total = len(blob)
    if range_header and range_header.startswith("bytes="):
        start_s, end_s = range_header[6:].split("-", 1)
        start = int(start_s)
        end = int(end_s) if end_s else total - 1
        end = min(end, total - 1)
        part = blob[start : end + 1]
        return httpx.Response(
            206,
            content=part,
            headers={
                "Content-Range": f"bytes {start}-{end}/{total}",
                "Content-Length": str(len(part)),
                "Content-Type": "application/zip",
            },
        )
    return httpx.Response(
        200,
        content=blob,
        headers={
            "Content-Length": str(total),
            "Content-Type": "application/zip",
        },
    )


@pytest.mark.asyncio
async def test_token_bucket_rate_limit_and_foreground_promotion():
    """验证预下载限速桶精确生效，且前台提权立刻解除限速。"""
    bucket = TokenBucket(limit_bps=256 * 1024)  # 256 KB/s
    limiter = PriorityRateLimiter(bucket, priority="prefetch")
    assert limiter.active_limit_kbps == 256

    t0 = time.monotonic()
    await limiter.consume(128 * 1024)
    t1 = time.monotonic()
    # 128 KB 在 256 KB/s 下（初始桶 64 KB）应产生明显限速等待
    assert (t1 - t0) >= 0.15
    assert limiter.throttle_waits >= 1

    # 限速感知低速阈值不会高于 rate_limit * 0.4
    assert compute_slow_threshold_bps(256 * 1024) <= int(256 * 1024 * 0.4)

    # 动态提权后立即变为 0 限速且瞬间放行
    limiter.promote_to_foreground()
    assert limiter.active_limit_bps == 0
    t2 = time.monotonic()
    await limiter.consume(10 * 1024 * 1024)
    assert (time.monotonic() - t2) < 0.05


@pytest.mark.asyncio
async def test_mirror_prober_rejects_html_poison_and_isolates_proxy_fingerprint(
    tmp_path,
):
    """验证 HTML 伪装页自动触发 60 分钟长熔断、代理指纹隔离，以及 Mirror 酱绝不带 CDK 测速。"""
    payload = b"PK\x03\x04" + b"A" * (64 * 1024)

    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if host == "poison.mirror":
            return httpx.Response(
                200,
                content=b"<!DOCTYPE html><html><body>Rate Limited</body></html>",
                headers={"Content-Type": "text/html; charset=utf-8"},
            )
        if host == "fast.mirror":
            return _range_response(payload, request.headers.get("range"))
        if host == "mirrorchyan.com":
            assert "cdk" not in str(request.url).lower()
            return httpx.Response(
                200, json={"code": 0, "data": {"version_name": "v5.10.0"}}
            )
        return httpx.Response(503)

    registry = MirrorRegistry(
        [
            MirrorDefinition(
                id="poison",
                name="脏反代",
                category="reverse_proxy",
                url_template="https://poison.mirror/{url}",
                requires_hash=True,
            ),
            MirrorDefinition(
                id="fast",
                name="快速镜像",
                category="sync",
                requires_hash=False,
            ),
        ]
    )
    health = MirrorHealthStore(tmp_path / "health.json")
    prober = MirrorProber(registry, health, timeout=3.0)

    candidates = [
        MirrorCandidate(
            "poison", "脏反代", "reverse_proxy", "https://poison.mirror/a.zip"
        ),
        MirrorCandidate("fast", "快速镜像", "sync", "https://fast.mirror/a.zip"),
    ]
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcomes = await prober.probe_candidates(
            candidates,
            sample_throughput=True,
            expect_binary=True,
            include_mirrorchyan=True,
            client=client,
        )

    by_id = {o.mirror_id: o for o in outcomes}
    assert by_id["poison"].ok is False
    assert by_id["poison"].circuit_open is True
    assert by_id["fast"].ok is True
    assert by_id["fast"].supports_range is True
    assert by_id["mirrorchyan"].ok is True
    assert is_html_or_error_payload("text/html", b"<html></html>")

    # 代理指纹隔离：直连被熔断的镜像在切到另一代理指纹下拥有独立健康状态
    fp_direct = proxy_fingerprint(None)
    fp_proxy = proxy_fingerprint("http://127.0.0.1:7890")
    assert fp_direct != fp_proxy
    assert health.get_metric(fp_direct, "poison").is_circuit_open() is True
    assert health.get_metric(fp_proxy, "poison").is_circuit_open() is False


@pytest.mark.asyncio
async def test_chunked_http_lossless_mid_flight_mirror_failover_and_resume(tmp_path):
    """验证分块下载遇到镜像中途断流时，无损切到下一镜像，零重复下载已完成块并校验 SHA-256。"""
    payload = bytes((i * 31) % 251 for i in range(600 * 1024))  # 600 KiB
    expected_sha = hashlib.sha256(payload).hexdigest()
    hits = {"mirror_a": 0, "mirror_b": 0}
    ranges_b: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        rng = request.headers.get("range")
        if host == "mirror-a.test":
            hits["mirror_a"] += 1
            # 探测 + 前 2 块成功，第 3 块模拟 502 断流
            if rng == "bytes=0-0" or hits["mirror_a"] <= 3:
                return _range_response(payload, rng)
            return httpx.Response(502)
        if host == "mirror-b.test":
            hits["mirror_b"] += 1
            if rng and rng != "bytes=0-0":
                ranges_b.append(rng)
            return _range_response(payload, rng)
        return httpx.Response(404)

    candidates = [
        MirrorCandidate("mirror_a", "镜像A", "sync", "https://mirror-a.test/pkg.bin"),
        MirrorCandidate("mirror_b", "镜像B", "sync", "https://mirror-b.test/pkg.bin"),
    ]
    dest = tmp_path / "pkg.bin"
    events: list[str] = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await download_with_mirrors(
            candidates,
            dest,
            expected_size=len(payload),
            expected_sha256=expected_sha,
            chunk_size=128 * 1024,  # 5 chunks
            max_concurrency=1,
            on_event=lambda kind, mid, msg: events.append(f"{kind}:{mid}"),
            client=client,
        )

    assert res.sha256 == expected_sha
    assert res.active_mirror == "mirror_b"
    assert res.failover_count == 1
    assert dest.read_bytes() == payload
    # 镜像 A 已完成 2 块，镜像 B 只补拉剩余 3 块，零浪费
    assert len(ranges_b) == 3
    assert any(e.startswith("mirror_failover:mirror_a") for e in events)


@pytest.mark.asyncio
async def test_async_range_zip_rebuild_with_coalescing_and_mirror_failover(tmp_path):
    """验证异步并发 Range ZIP 重建：区间合并、多镜像无损切源、流式 SHA-256 校验与大幅省流量。"""
    big_unchanged = b"UNCHANGED-ASSET-" * 15000  # ~240 KB
    old_zip = _build_zip_bytes(
        {
            "assets/big1.dat": big_unchanged,
            "assets/big2.dat": b"SECOND-STATIC-" * 15000,
            "app/version.txt": b"v1.0.0",
        }
    )
    new_zip = _build_zip_bytes(
        {
            "assets/big1.dat": big_unchanged,
            "assets/big2.dat": b"SECOND-STATIC-" * 15000,
            "app/version.txt": b"v1.0.1-hotfix",
        }
    )
    baseline_path = tmp_path / "baseline.zip"
    baseline_path.write_bytes(old_zip)
    new_sha = hashlib.sha256(new_zip).hexdigest()

    # 测试区间合并算法
    assert coalesce_ranges([(0, 100), (200, 300), (500_000, 500_100)]) == [
        (0, 300),
        (500_000, 500_100),
    ]

    a_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal a_calls
        if request.url.host == "range-a.test":
            a_calls += 1
            if a_calls <= 2:
                return _range_response(new_zip, request.headers.get("range"))
            return httpx.Response(503)
        return _range_response(new_zip, request.headers.get("range"))

    dest = tmp_path / "rebuilt.zip"
    candidates = [
        MirrorCandidate(
            "range_a", "Range镜像A", "sync", "https://range-a.test/app.zip"
        ),
        MirrorCandidate(
            "range_b", "Range镜像B", "official", "https://range-b.test/app.zip"
        ),
    ]
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await rebuild_zip_async(
            baseline_path,
            candidates,
            dest,
            expected_sha256=new_sha,
            expected_size=len(new_zip),
            client=client,
        )

    assert dest.read_bytes() == new_zip
    assert res.sha256 == new_sha
    assert res.reused_entries == 2
    assert res.changed_entries == 1
    assert res.failover_count == 1
    assert res.active_mirror == "range_b"
    assert res.saved_bytes > 0


@pytest.mark.asyncio
async def test_router_four_tier_fallback_to_mirrorchyan_full_even_in_prefetch(
    tmp_path, monkeypatch
):
    """验证预下载模式下 4 级增量闭环：OTA 无匹配 -> Range 失败 -> 免费全量失败 -> 自动回落 Mirror 酱全量兜底。"""
    from app.services.common.update import transport as update_transport

    full_blob = b"PK\x03\x04FULL-ARCHIVE-DATA-" * 1024
    full_sha = hashlib.sha256(full_blob).hexdigest()
    mc_calls: list[dict[str, str]] = []

    async def fake_authorize(resource_id, *, cdk, params, proxy=None, timeout=10):
        mc_calls.append({"rid": resource_id, "cdk": cdk, **dict(params)})
        if "current_version" in params:
            # 模拟 Mirror 酱没有增量包（仅返回 full）
            return {
                "code": 0,
                "data": {
                    "update_type": "full",
                    "version_name": "v2",
                    "url": "https://mc.cdn.test/full.zip",
                },
            }
        return {
            "code": 0,
            "data": {
                "update_type": "full",
                "version_name": "v2",
                "url": "https://mc.cdn.test/full.zip",
                "sha256": full_sha,
                "filesize": len(full_blob),
            },
        }

    monkeypatch.setattr(update_transport, "authorize_mirror_download", fake_authorize)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "mc.cdn.test":
            return _range_response(full_blob, request.headers.get("range"))
        # 所有免费镜像与 GitHub 直连均失败
        return httpx.Response(503)

    registry = MirrorRegistry(
        [
            MirrorDefinition(id="official", name="GitHub 直连", category="official"),
        ]
    )
    health = MirrorHealthStore(tmp_path / "h.json")
    prober = MirrorProber(registry, health, timeout=2.0)
    baselines = BaselineStore(tmp_path / "baselines")
    router = ArtifactRouter(
        registry=registry, health=health, prober=prober, baselines=baselines
    )

    req = DownloadRequest(
        url="https://github.com/org/repo/releases/download/v2/app.zip",
        key="maaend:win-x64",
        rid="v2",
        content_hash=full_sha,
        expected_size=len(full_blob),
        allow_incremental=True,
        priority="prefetch",
        mirror_chyan=MirrorChyanHint(
            rid="MaaEnd", channel="beta", current_version="v1", target_version="v2"
        ),
    )
    dest = tmp_path / "final.zip"
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await router.execute(
            req,
            dest,
            mirror_cdk="secret-cdk-123",
            client=client,
        )

    assert dest.read_bytes() == full_blob
    assert result.active_mirror == "mirrorchyan"
    assert result.mode == "full"
    # 调用方已钉扎全量 SHA，跳过未重建 OTA 直接进入 Range/免费全量并最终由 Mirror 酱全量兜底沉淀基线
    assert len(mc_calls) == 1
    assert baselines.get("maaend:win-x64") is not None


@pytest.mark.asyncio
async def test_router_rejects_mismatched_artifact_identity_and_propagates_unconfirmed_cancel(
    tmp_path, monkeypatch
):
    """验证契约红线：不交付/缓存不匹配身份的制品，且 FluxdownCancelUnconfirmed 原样传播不启动新写入者。"""
    from app.services.common.update import transport as update_transport
    from app.utils.common.fluxdown_cli import FluxdownCancelUnconfirmed

    target_blob = b"PK\x03\x04EXPECTED-FULL-ARCHIVE" * 128
    target_sha = hashlib.sha256(target_blob).hexdigest()
    wrong_blob = b"PK\x03\x04DIFFERENT-ARCHIVE-DATA" * 128
    wrong_sha = hashlib.sha256(wrong_blob).hexdigest()

    # 1. Mirror 酱返回错误版本或错误 SHA 时必须拒绝，不得以原身份交付或写入基线
    async def bad_authorize(resource_id, *, cdk, params, proxy=None, timeout=10):
        return {
            "code": 0,
            "data": {
                "update_type": "full",
                "version_name": "v999-wrong",
                "url": "https://mc.cdn.test/wrong.zip",
                "sha256": wrong_sha,
                "filesize": len(wrong_blob),
            },
        }

    monkeypatch.setattr(update_transport, "authorize_mirror_download", bad_authorize)

    def fail_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "mc.cdn.test":
            return _range_response(wrong_blob, request.headers.get("range"))
        return httpx.Response(503)

    registry = MirrorRegistry(
        [MirrorDefinition(id="official", name="GitHub 直连", category="official")]
    )
    health = MirrorHealthStore(tmp_path / "h-id.json")
    prober = MirrorProber(registry, health, timeout=2.0)
    baselines = BaselineStore(tmp_path / "baselines-id")
    router = ArtifactRouter(
        registry=registry, health=health, prober=prober, baselines=baselines
    )

    req = DownloadRequest(
        url="https://github.com/org/repo/releases/download/v2/app.zip",
        key="maaend:win-x64",
        rid="v2",
        content_hash=target_sha,
        expected_size=len(target_blob),
        allow_incremental=True,
        mirror_chyan=MirrorChyanHint(
            rid="MaaEnd", channel="beta", current_version="v1", target_version="v2"
        ),
    )
    dest = tmp_path / "must-not-succeed.zip"
    async with httpx.AsyncClient(transport=httpx.MockTransport(fail_handler)) as client:
        with pytest.raises(RuntimeError):
            await router.execute(req, dest, mirror_cdk="secret-cdk", client=client)
    assert not dest.exists()
    assert baselines.get("maaend:win-x64") is None

    # 2. FluxdownCancelUnconfirmed 必须原样传播，不得被吞进普通降级后继续发起 httpx 写入
    fallback_http_hit = False

    def track_handler(request: httpx.Request) -> httpx.Response:
        nonlocal fallback_http_hit
        fallback_http_hit = True
        return _range_response(target_blob, request.headers.get("range"))

    async def unconfirmed_fluxdown(dl_url, out_path, cb):
        raise FluxdownCancelUnconfirmed("daemon still writing")

    req_flux = DownloadRequest(
        url="https://github.com/org/repo/releases/download/v2/app.zip",
        key="maaend:win-x64",
        rid="v2",
        content_hash=target_sha,
        downloader="fluxdown",
    )
    # 预先写入官方镜像健康记录，避免进入探测分支
    health.record_success(
        "direct", "official", ttfb_ms=20.0, bw_bps=10_000_000.0, supports_range=True
    )
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(track_handler)
    ) as client:
        with pytest.raises(FluxdownCancelUnconfirmed):
            await router.execute(
                req_flux,
                tmp_path / "flux.zip",
                fluxdown_fallback=unconfirmed_fluxdown,
                client=client,
            )
    assert fallback_http_hit is False


@pytest.mark.asyncio
async def test_download_manager_isolates_ota_delta_cache_from_full_and_other_base_requests(
    tmp_path, monkeypatch
):
    """同 key/rid 无 content_hash 时，OTA 增量缓存绝不能被全量请求或其他基线版本的增量请求误复用。"""
    monkeypatch.setattr(Config, "setting", await activate_config(GlobalConfig.build()))
    registry = BackgroundTaskRegistry()
    manager = DownloadManager()

    ota_blob = b"DELTA-V1-TO-V2-PATCH"
    full_blob = b"FULL-V2-ARCHIVE-PAYLOAD"
    fetched: list[str] = []

    async def fake_transfer(request: DownloadRequest, path: Path, progress):
        if request.allow_incremental and request.mirror_chyan is not None:
            fetched.append(f"ota:{request.mirror_chyan.current_version}")
            path.write_bytes(ota_blob)
            await progress(len(ota_blob), len(ota_blob), 0)
        else:
            fetched.append("full")
            path.write_bytes(full_blob)
            await progress(len(full_blob), len(full_blob), 0)

    manager.initialize(
        directory=tmp_path / "downloads",
        max_running=2,
        attempts=1,
        retry_delay=0,
        background=registry,
        transfer=fake_transfer,
    )
    try:
        ota_v1_req = DownloadRequest(
            url="https://example.test/app-v2.zip",
            key="maaend:win-x64",
            rid="v2",
            allow_incremental=True,
            mirror_chyan=MirrorChyanHint(
                rid="MaaEnd", channel="beta", current_version="v1", target_version="v2"
            ),
        )
        ota_v0_req = DownloadRequest(
            url="https://example.test/app-v2.zip",
            key="maaend:win-x64",
            rid="v2",
            allow_incremental=True,
            mirror_chyan=MirrorChyanHint(
                rid="MaaEnd", channel="beta", current_version="v0", target_version="v2"
            ),
        )
        full_req = DownloadRequest(
            url="https://example.test/app-v2.zip",
            key="maaend:win-x64",
            rid="v2",
            allow_incremental=False,
        )

        # 1. v1 -> v2 OTA 请求完成后，不同基线（v0 -> v2）与全量请求均不得命中 v1 补丁缓存
        assert manager.request(ota_v1_req, owner="task:ota-v1")
        snap_v1 = await manager.wait(ota_v1_req)
        assert snap_v1.state == "succeeded" and snap_v1.path
        assert Path(snap_v1.path).read_bytes() == ota_blob

        assert manager.query(ota_v0_req).state == "not_found"
        assert manager.query(full_req).state == "not_found"

        # 2. 同 key/rid 的全量请求触发独立下载，交付真正的全量包而非 v1 补丁
        assert manager.request(full_req, owner="task:full")
        snap_full = await manager.wait(full_req)
        assert snap_full.state == "succeeded" and snap_full.path
        assert Path(snap_full.path).read_bytes() == full_blob
        assert snap_full.path != snap_v1.path
        assert fetched == ["ota:v1", "full"]

        # 3. 已有完整目标包后，v0 -> v2 增量请求可安全复用完整目标包，但绝不复用 v1 补丁
        reused = manager.query(ota_v0_req)
        assert reused.state == "succeeded"
        assert reused.path == snap_full.path
    finally:
        assert await manager.shutdown_all()
        assert await registry.shutdown(timeout=2)


@pytest.mark.asyncio
async def test_download_center_v2_api_overview_promote_settings_and_storage(
    tmp_path, monkeypatch
):
    """验证下载中心 v2 新增 API：overview、promote 提权、限速热更、镜像状态与存储清理。"""
    monkeypatch.setattr(Config, "setting", await activate_config(GlobalConfig.build()))
    registry = BackgroundTaskRegistry()
    manager = DownloadManager()
    started = asyncio.Event()
    release_download = asyncio.Event()

    async def slow_transfer(request, path, progress):
        started.set()
        await progress(512 * 1024, 2 * 1024 * 1024, 1024 * 1024)
        await release_download.wait()
        path.write_bytes(b"ok-package")
        await progress(10, 10, 1024 * 1024)

    manager.initialize(
        directory=tmp_path / "downloads",
        max_running=2,
        attempts=1,
        retry_delay=0,
        background=registry,
        transfer=slow_transfer,
    )
    monkeypatch.setattr(downloads_api, "Downloads", manager)

    app = FastAPI()
    app.include_router(downloads_api.router)

    try:
        req = DownloadRequest(
            url="https://example.test/maaend.zip",
            key="maaend:win-x64",
            rid="v3.9.0",
            display_name="MaaEnd v3.9.0",
            category="script",
            priority="prefetch",
        )
        assert manager.request(req, owner="task:demo")
        await asyncio.wait_for(started.wait(), timeout=3)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            # 1. 默认预下载限速 1024 KB/s (1 MB/s)
            overview = (await client.get("/api/download/overview")).json()["data"]
            assert overview["active_count"] == 1
            assert overview["rate_limit"]["enabled"] is True
            assert overview["rate_limit"]["limit_kbps"] == 1024
            assert overview["tasks"][0]["priority"] == "prefetch"
            assert overview["tasks"][0]["rate_limit_kbps"] == 1024

            # 2. 持久化并热更新限速到 512 KB/s
            upd_resp = (
                await client.post(
                    "/api/download/settings",
                    json={"enabled": True, "limit_kbps": 512},
                )
            ).json()
            assert upd_resp["code"] == 200
            assert upd_resp["data"]["active_limit_kbps"] == 512
            assert Config.setting.download.prefetch_rate_limit_enabled is True
            assert Config.setting.download.prefetch_rate_limit_kbps == 512
            assert manager.query(req).rate_limit_kbps == 512

            # 2.1 持久化失败时明确返回错误且不提前改写内存限速
            async def _fail_update(*args, **kwargs):
                raise RuntimeError("disk full")

            monkeypatch.setattr(type(Config.setting), "update", _fail_update)
            fail_resp = (
                await client.post(
                    "/api/download/settings",
                    json={"enabled": True, "limit_kbps": 256},
                )
            ).json()
            assert fail_resp["code"] == 500
            assert fail_resp["status"] == "error"
            assert fail_resp["data"]["active_limit_kbps"] == 512
            assert Config.setting.download.prefetch_rate_limit_kbps == 512
            assert manager.query(req).rate_limit_kbps == 512

            # 3. 前台一键提权，立刻解除限速
            promo = (
                await client.post(
                    "/api/download/promote", json={"key": "maaend:win-x64"}
                )
            ).json()
            assert promo["code"] == 200
            snap = manager.query(req)
            assert snap.priority == "foreground"
            assert snap.rate_limit_kbps == 0

            # 放行完成并释放
            release_download.set()
            final_snap = await manager.wait(req)
            assert final_snap.state == "succeeded"

            # 4. 镜像状态与存储统计
            ms = (await client.get("/api/download/mirrors/status")).json()["data"]
            assert ms["network_fingerprint"] == "direct"
            assert len(ms["mirrors"]) >= 4

            st = (await client.get("/api/download/storage")).json()["data"]
            assert st["cache_files"] >= 1
    finally:
        release_download.set()
        assert await manager.shutdown_all()
        assert await registry.shutdown(timeout=2)
