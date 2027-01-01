"""端到端真实联调测试：Python 下载中心通过 RuntimeMirrorBridge 调用真实编译的 auto-mas-runtime.exe。"""

from __future__ import annotations

import asyncio
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from app.core.download import (
    MirrorCandidate,
    MirrorHealthStore,
    MirrorProber,
    MirrorRegistry,
    RuntimeMirrorBridge,
    resolve_runtime_executable,
)


def _start_probe_test_server() -> tuple[ThreadingHTTPServer, str, dict[str, int]]:
    payload = b"PK\x03\x04" + (b"A" * (300 * 1024))
    hits = {"good": 0, "poison": 0, "fake": 0, "mc": 0}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:  # noqa: N802
            if self.path.startswith("/good"):
                hits["good"] += 1
                rng = self.headers.get("Range", "")
                if rng == "bytes=0-0":
                    self.send_response(206)
                    self.send_header("Content-Type", "application/zip")
                    self.send_header("Content-Range", f"bytes 0-0/{len(payload)}")
                    self.send_header("Content-Length", "1")
                    self.end_headers()
                    self.wfile.write(payload[:1])
                else:
                    chunk = payload[: 256 * 1024]
                    self.send_response(206)
                    self.send_header("Content-Type", "application/zip")
                    self.send_header(
                        "Content-Range", f"bytes 0-{len(chunk) - 1}/{len(payload)}"
                    )
                    self.send_header("Content-Length", str(len(chunk)))
                    self.end_headers()
                    self.wfile.write(chunk)
                return

            if self.path.startswith("/poison"):
                hits["poison"] += 1
                body = b"<!DOCTYPE html><html><body>Cloudflare 502</body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if self.path.startswith("/fake"):
                hits["fake"] += 1
                body = payload[: 64 * 1024]
                self.send_response(200)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if self.path.startswith("/mc"):
                hits["mc"] += 1
                body = b'{"code":0,"data":{"version_name":"v1.0.0"}}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            self.send_response(404)
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}", hits


def test_runtime_bridge_live_probe_shared_health_and_report(tmp_path: Path) -> None:
    exe = resolve_runtime_executable()
    if exe is None:
        pytest.skip("auto-mas-runtime executable not built locally")

    server, base_url, hits = _start_probe_test_server()
    try:
        bridge = RuntimeMirrorBridge(executable=exe, app_root=tmp_path)
        assert bridge.available is True

        registry = MirrorRegistry()
        health = MirrorHealthStore(bridge.health_file)
        prober = MirrorProber(registry, health, runtime_bridge=bridge)
        assert prober.active_engine == "runtime"

        candidates = [
            MirrorCandidate(
                mirror_id="ghfast",
                name="GHFast",
                category="reverse_proxy",
                url=f"{base_url}/good.zip",
            ),
            MirrorCandidate(
                mirror_id="ghproxy_com",
                name="Poison",
                category="reverse_proxy",
                url=f"{base_url}/poison.zip",
            ),
            MirrorCandidate(
                mirror_id="official",
                name="FakeRange",
                category="official",
                url=f"{base_url}/fake.zip",
            ),
        ]

        # 1. CDK 硬红线：传入含 cdk= 的 MirrorChyan URL 必须立即抛 ValueError
        with pytest.raises(ValueError, match="CDK"):
            asyncio.run(
                bridge.probe_candidates(
                    candidates,
                    include_mirrorchyan=True,
                    mirrorchyan_url=f"{base_url}/mc?cdk=TOPSECRET",
                )
            )

        # 2. 通过真实 auto-mas-runtime.exe 并发测速
        outcomes = asyncio.run(
            prober.probe_candidates(
                candidates,
                sample_throughput=True,
                expect_binary=True,
                include_mirrorchyan=False,
            )
        )
        by_id = {item.mirror_id: item for item in outcomes}
        assert by_id["ghfast"].ok is True
        assert by_id["ghfast"].supports_range is True
        assert by_id["ghproxy_com"].ok is False
        assert by_id["ghproxy_com"].circuit_open is True
        assert by_id["official"].ok is True
        assert by_id["official"].supports_range is False

        # 3. Runtime 落盘的 mirror-health.json 必须被 Python MirrorHealthStore 零开销无缝读取
        assert bridge.health_file.is_file()
        poison_metric = health.get_metric("direct", "ghproxy_com")
        assert poison_metric.is_circuit_open() is True
        good_metric = health.get_metric("direct", "ghfast")
        assert good_metric.supports_range is True
        assert good_metric.ewma_bw_bps is not None and good_metric.ewma_bw_bps > 0

        # 4. ensure_fresh_for_mode 命中热缓存不应再次发起 HTTP 请求，且 range_zip 只排 ghfast
        hits_before = hits["good"]
        ranked = asyncio.run(
            prober.ensure_fresh_for_mode(candidates, mode="range_zip")
        )
        assert hits["good"] == hits_before
        assert [c.mirror_id for c in ranked] == ["ghfast"]

        # 5. report_outcome 通过 Runtime CLI 回写下载观测并同步到 Python HealthStore
        reported = asyncio.run(
            bridge.report_outcome(
                mirror_id="ghproxy_net",
                ok=True,
                ttfb_ms=32.5,
                bw_bps=15 * 1024 * 1024,
                supports_range=True,
                multi_conn_ok=True,
            )
        )
        assert reported is True
        health.reload()
        net_metric = health.get_metric("direct", "ghproxy_net")
        assert net_metric.success_count == 1
        assert net_metric.ttfb_ms == pytest.approx(32.5, abs=0.2)
        assert net_metric.supports_range is True
        assert net_metric.multi_conn_ok is True
    finally:
        server.shutdown()
        server.server_close()
