"""统一镜像源注册表、按代理指纹隔离的 EWMA 健康缓存与两阶段轻量竞速测速器。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal
from urllib.parse import urlsplit

import httpx

from app.utils import get_logger
from app.utils.common.zip_range import parse_content_range

if TYPE_CHECKING:
    from app.core.download.runtime_probe import RuntimeMirrorBridge

_logger = get_logger("镜像测速")

MirrorCategory = Literal["official", "sync", "reverse_proxy", "credential"]
RouteMode = Literal["range_zip", "fluxdown", "httpx_full"]

# 常见 GitHub 域名，允许套用通用反代镜像模板（仅当提供官方 content_hash 时才放行）
_GITHUB_HOSTS = frozenset(
    {
        "github.com",
        "raw.githubusercontent.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
    }
)

# 公开免 CDK 探测目标（固定大体积 GitHub Release 压缩包，真实覆盖 Release CDN 与 206 Range 能力）
DEFAULT_GITHUB_PROBE_URL = "https://github.com/astral-sh/uv/releases/download/0.12.3/uv-x86_64-pc-windows-msvc.zip"
DEFAULT_MIRRORCHYAN_PING_URL = "https://mirrorchyan.com/api/resources/AUTO_MAS/latest?os=win&arch=x64&channel=stable&user_agent=AutoMasGui"

_HTML_PREFIXES = (
    b"<!doctype html",
    b"<html",
    b"<head",
    b"<body",
    b"<script",
    b"<title",
)


def is_html_or_error_payload(
    content_type: str | None, prefix: bytes, *, expect_binary: bool = True
) -> bool:
    """识别镜像站返回的 200 伪装网页 / JSON 报错页，防止脏数据污染成品文件。"""
    ct = (content_type or "").lower()
    if "text/html" in ct or "application/xhtml" in ct:
        return True
    trimmed = prefix.lstrip(b"\xef\xbb\xbf \t\r\n")
    lowered = trimmed[:64].lower()
    if any(lowered.startswith(tag) for tag in _HTML_PREFIXES):
        return True
    if expect_binary and len(prefix) <= 64 * 1024:
        if lowered.startswith(b"<?xml") or (
            trimmed.startswith(b"{")
            and len(trimmed) > 2
            and trimmed[1:].lstrip().startswith((b'"', b"}"))
        ):
            if "application/json" in ct or "text/xml" in ct or "text/plain" in ct:
                return True
    return False


def has_non_identity_encoding(headers: httpx.Headers) -> bool:
    """Range 响应若携带 gzip/br/deflate/zstd 压缩编码，字节偏移会错位，必须拒绝。"""
    raw = headers.get("content-encoding", "").strip().lower()
    if not raw or raw == "identity":
        return False
    tokens = [t.strip() for t in raw.split(",") if t.strip()]
    return any(t != "identity" for t in tokens)


def proxy_fingerprint(proxy: httpx.Proxy | str | None) -> str:
    """按代理模式与代理主机生成网络指纹（严格不含认证凭据）。"""
    if proxy is None:
        return "direct"
    raw = str(proxy.url if isinstance(proxy, httpx.Proxy) else proxy).strip()
    if not raw:
        return "direct"
    try:
        parsed = urlsplit(raw)
        host = parsed.hostname or ""
        port = f":{parsed.port}" if parsed.port else ""
        canonical = f"{parsed.scheme.lower()}://{host}{port}"
    except ValueError:
        canonical = "proxy-custom"
    return f"proxy:{hashlib.sha256(canonical.encode('utf-8')).hexdigest()[:12]}"


@dataclass(frozen=True)
class MirrorDefinition:
    """单个镜像源的静态定义。"""

    id: str
    name: str
    category: MirrorCategory
    url_template: str | None = None
    base_url: str | None = None
    enabled: bool = True
    requires_hash: bool = False
    supports_range_default: bool = True
    priority_bias: float = 0.0

    def rewrite_url(self, official_url: str) -> str | None:
        """将官方 URL 重写为当前镜像源 URL；不适用时返回 None。"""
        if not self.enabled:
            return None
        if self.category == "official":
            return official_url
        if self.category == "credential":
            return None
        if self.url_template:
            parsed = urlsplit(official_url)
            host = (parsed.hostname or "").lower()
            if host not in _GITHUB_HOSTS:
                return None
            return self.url_template.replace("{url}", official_url)
        return None


@dataclass
class MirrorMetric:
    """某镜像源在特定网络指纹下的实时健康指标（EWMA + 熔断器）。"""

    mirror_id: str
    ttfb_ms: float | None = None
    ewma_bw_bps: float | None = None
    supports_range: bool | None = None
    multi_conn_ok: bool | None = None
    success_count: int = 0
    failure_count: int = 0
    consecutive_failures: int = 0
    circuit_open_until: float = 0.0
    last_reason: str = ""
    updated_at: float = 0.0

    @property
    def success_rate(self) -> float:
        total = self.success_count + self.failure_count
        if total <= 0:
            return 0.75
        return self.success_count / total

    def is_circuit_open(self, now: float | None = None) -> bool:
        t = time.time() if now is None else now
        return self.circuit_open_until > t

    def is_stale(self, ttl_seconds: float, now: float | None = None) -> bool:
        t = time.time() if now is None else now
        return self.updated_at <= 0 or (t - self.updated_at) > ttl_seconds


@dataclass
class MirrorCandidate:
    """路由决策阶段的单个候选下载源。"""

    mirror_id: str
    name: str
    category: MirrorCategory
    url: str
    score: float = 0.0
    ttfb_ms: float | None = None
    ewma_bw_bps: float | None = None
    supports_range: bool | None = None


class MirrorRegistry:
    """统一镜像注册表，默认内置官方源、通用反代与 Mirror 酱定义。"""

    def __init__(self, mirrors: list[MirrorDefinition] | None = None) -> None:
        self._mirrors: dict[str, MirrorDefinition] = {}
        defaults = mirrors or [
            MirrorDefinition(
                id="ghproxy_com",
                name="GH-Proxy 镜像",
                category="reverse_proxy",
                url_template="https://gh-proxy.com/{url}",
                requires_hash=True,
                priority_bias=5.0,
            ),
            MirrorDefinition(
                id="edgeone_ghproxy",
                name="EdgeOne GH-Proxy 镜像",
                category="reverse_proxy",
                url_template="https://edgeone.gh-proxy.com/{url}",
                requires_hash=True,
                priority_bias=4.5,
            ),
            MirrorDefinition(
                id="ghproxy_net",
                name="GHProxy.net 镜像",
                category="reverse_proxy",
                url_template="https://ghproxy.net/{url}",
                requires_hash=True,
                priority_bias=3.5,
            ),
            MirrorDefinition(
                id="official",
                name="GitHub 官方直连",
                category="official",
                requires_hash=False,
                priority_bias=2.0,
            ),
            MirrorDefinition(
                id="mirrorchyan",
                name="Mirror酱",
                category="credential",
                base_url="https://mirrorchyan.com",
                requires_hash=False,
                supports_range_default=False,
                priority_bias=6.0,
            ),
        ]
        for item in defaults:
            self._mirrors[item.id] = item

    def list_definitions(self) -> list[MirrorDefinition]:
        return list(self._mirrors.values())

    def get(self, mirror_id: str) -> MirrorDefinition | None:
        return self._mirrors.get(mirror_id)

    def register(self, definition: MirrorDefinition) -> None:
        self._mirrors[definition.id] = definition

    def build_candidates(
        self,
        official_url: str,
        *,
        content_hash: str | None,
        extra_mirrors: tuple[str, ...] = (),
        allow_reverse_proxies: bool = True,
    ) -> list[MirrorCandidate]:
        """根据官方 URL 与额外镜像直链生成全部合规候选源（反代强依赖 content_hash）。"""
        candidates: list[MirrorCandidate] = []
        seen_urls: set[str] = set()

        for idx, extra_url in enumerate(extra_mirrors):
            cleaned = extra_url.strip()
            if not cleaned or cleaned in seen_urls:
                continue
            seen_urls.add(cleaned)
            host = urlsplit(cleaned).hostname or f"extra-{idx + 1}"
            candidates.append(
                MirrorCandidate(
                    mirror_id=f"sync:{host}",
                    name=f"同步镜像 ({host})",
                    category="sync",
                    url=cleaned,
                )
            )

        has_hash = bool((content_hash or "").strip())
        for definition in self._mirrors.values():
            if not definition.enabled or definition.category == "credential":
                continue
            if definition.requires_hash and not has_hash:
                continue
            if definition.category == "reverse_proxy" and not allow_reverse_proxies:
                continue
            rewritten = definition.rewrite_url(official_url)
            if not rewritten or rewritten in seen_urls:
                continue
            seen_urls.add(rewritten)
            candidates.append(
                MirrorCandidate(
                    mirror_id=definition.id,
                    name=definition.name,
                    category=definition.category,
                    url=rewritten,
                )
            )

        # 确保官方源始终存在（即使是非 GitHub 站点的直链）
        if official_url not in seen_urls:
            candidates.append(
                MirrorCandidate(
                    mirror_id="official",
                    name="官方直连",
                    category="official",
                    url=official_url,
                )
            )
        return candidates


class MirrorHealthStore:
    """按网络指纹隔离的镜像健康度持久化仓库（EWMA + 分级熔断器，零 SQLite）。"""

    SCHEMA_VERSION = 1
    DEFAULT_TTL_SECONDS = 30 * 60.0  # 默认 30 分钟内免重复主动测速
    PERSIST_TTL_SECONDS = 24 * 3600.0  # 24h 后过期裁剪

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._buckets: dict[str, dict[str, MirrorMetric]] = {}
        self._loaded = False
        self._loaded_mtime: float | None = None

    def reload(self) -> None:
        """强制刷新磁盘健康表，及时同步 Runtime 跨进程写入的新测速结果。"""
        self._loaded = False
        self._loaded_mtime = None
        self._buckets.clear()
        self._ensure_loaded()

    def _ensure_loaded(self) -> None:
        if self._path is not None and self._loaded:
            try:
                current_mtime = self._path.stat().st_mtime
            except OSError:
                current_mtime = None
            if current_mtime is not None and current_mtime != self._loaded_mtime:
                self._loaded = False
                self._buckets.clear()
        if self._loaded:
            return
        self._loaded = True
        if self._path is None or not self._path.is_file():
            self._loaded_mtime = None
            return
        try:
            self._loaded_mtime = self._path.stat().st_mtime
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(raw, dict) or raw.get("version") != self.SCHEMA_VERSION:
            return
        now = time.time()
        fingerprints = raw.get("fingerprints", {})
        if not isinstance(fingerprints, dict):
            return
        for fp, entries in fingerprints.items():
            if not isinstance(entries, dict):
                continue
            bucket: dict[str, MirrorMetric] = {}
            for mirror_id, item in entries.items():
                if not isinstance(item, dict):
                    continue
                updated = float(item.get("updated_at", 0.0))
                if updated > 0 and (now - updated) > self.PERSIST_TTL_SECONDS:
                    continue
                bucket[mirror_id] = MirrorMetric(
                    mirror_id=mirror_id,
                    ttfb_ms=item.get("ttfb_ms"),
                    ewma_bw_bps=item.get("ewma_bw_bps"),
                    supports_range=item.get("supports_range"),
                    multi_conn_ok=item.get("multi_conn_ok"),
                    success_count=int(item.get("success_count", 0)),
                    failure_count=int(item.get("failure_count", 0)),
                    consecutive_failures=int(item.get("consecutive_failures", 0)),
                    circuit_open_until=float(item.get("circuit_open_until", 0.0)),
                    last_reason=str(item.get("last_reason", "")),
                    updated_at=updated,
                )
            if bucket:
                self._buckets[str(fp)] = bucket

    def save(self) -> None:
        if self._path is None:
            return
        self._ensure_loaded()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": self.SCHEMA_VERSION,
            "fingerprints": {
                fp: {mid: asdict(metric) for mid, metric in bucket.items()}
                for fp, bucket in self._buckets.items()
            },
        }
        tmp = self._path.with_suffix(f".tmp.{os.getpid()}")
        tmp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        os.replace(tmp, self._path)
        try:
            self._loaded_mtime = self._path.stat().st_mtime
        except OSError:
            self._loaded_mtime = None

    def get_metric(self, fingerprint: str, mirror_id: str) -> MirrorMetric:
        self._ensure_loaded()
        bucket = self._buckets.setdefault(fingerprint, {})
        metric = bucket.get(mirror_id)
        if metric is None:
            metric = MirrorMetric(mirror_id=mirror_id)
            bucket[mirror_id] = metric
        return metric

    def snapshot_bucket(self, fingerprint: str) -> dict[str, MirrorMetric]:
        self._ensure_loaded()
        return dict(self._buckets.get(fingerprint, {}))

    def record_success(
        self,
        fingerprint: str,
        mirror_id: str,
        *,
        ttfb_ms: float | None = None,
        bw_bps: float | None = None,
        supports_range: bool | None = None,
        multi_conn_ok: bool | None = None,
    ) -> MirrorMetric:
        metric = self.get_metric(fingerprint, mirror_id)
        now = time.time()
        metric.success_count += 1
        metric.consecutive_failures = 0
        metric.circuit_open_until = 0.0
        metric.last_reason = ""
        metric.updated_at = now
        if ttfb_ms is not None and ttfb_ms >= 0:
            metric.ttfb_ms = (
                ttfb_ms
                if metric.ttfb_ms is None
                else (0.7 * ttfb_ms + 0.3 * metric.ttfb_ms)
            )
        if bw_bps is not None and bw_bps > 0:
            metric.ewma_bw_bps = (
                bw_bps
                if metric.ewma_bw_bps is None
                else (0.7 * bw_bps + 0.3 * metric.ewma_bw_bps)
            )
        if supports_range is not None:
            metric.supports_range = supports_range
        if multi_conn_ok is not None:
            metric.multi_conn_ok = multi_conn_ok
        self.save()
        return metric

    def record_failure(
        self,
        fingerprint: str,
        mirror_id: str,
        *,
        reason: str,
        poisoned: bool = False,
        supports_range: bool | None = None,
        multi_conn_ok: bool | None = None,
    ) -> MirrorMetric:
        metric = self.get_metric(fingerprint, mirror_id)
        now = time.time()
        metric.failure_count += 1
        metric.consecutive_failures += 1
        metric.last_reason = reason[:160]
        metric.updated_at = now
        if supports_range is not None:
            metric.supports_range = supports_range
        if multi_conn_ok is not None:
            metric.multi_conn_ok = multi_conn_ok
        if poisoned:
            # 劫持/HTML 脏页/哈希不符：长熔断 60 分钟
            metric.circuit_open_until = now + 3600.0
        elif metric.consecutive_failures >= 2:
            # 指数短熔断：2m -> 5m -> 15m
            cooldown = min(900.0, 120.0 * (2 ** (metric.consecutive_failures - 2)))
            metric.circuit_open_until = now + cooldown
        self.save()
        return metric

    def score_for_mode(
        self,
        metric: MirrorMetric,
        mode: RouteMode,
        *,
        bias: float = 0.0,
    ) -> float:
        """面向不同下载模式的分场景打分（0~100+），未通过硬门槛返回 -1。"""
        if metric.is_circuit_open():
            return -1.0
        if mode == "range_zip" and metric.supports_range is False:
            return -1.0
        if mode == "fluxdown" and (
            metric.supports_range is False or metric.multi_conn_ok is False
        ):
            return -1.0

        ttfb = metric.ttfb_ms if metric.ttfb_ms is not None else 600.0
        bw_mbps = (metric.ewma_bw_bps or (512 * 1024)) / (1024 * 1024)
        ttfb_score = max(0.0, 100.0 - min(ttfb, 2000.0) / 20.0)
        bw_score = min(100.0, bw_mbps * 10.0)
        sr_score = metric.success_rate * 100.0

        if mode == "range_zip":
            base = 0.45 * ttfb_score + 0.35 * bw_score + 0.20 * sr_score
        elif mode == "fluxdown":
            base = 0.60 * bw_score + 0.25 * sr_score + 0.15 * ttfb_score
        else:
            base = 0.55 * bw_score + 0.30 * sr_score + 0.15 * ttfb_score
        return round(base + bias, 2)

    def rank_candidates(
        self,
        candidates: list[MirrorCandidate],
        *,
        fingerprint: str,
        mode: RouteMode,
        registry: MirrorRegistry | None = None,
    ) -> list[MirrorCandidate]:
        """过滤熔断与不满足硬门槛的候选源，按场景得分降序排列。"""
        ranked: list[MirrorCandidate] = []
        for candidate in candidates:
            metric = self.get_metric(fingerprint, candidate.mirror_id)
            defn = registry.get(candidate.mirror_id) if registry is not None else None
            bias = defn.priority_bias if defn is not None else 0.0
            score = self.score_for_mode(metric, mode, bias=bias)
            if score < 0:
                continue
            ranked.append(
                MirrorCandidate(
                    mirror_id=candidate.mirror_id,
                    name=candidate.name,
                    category=candidate.category,
                    url=candidate.url,
                    score=score,
                    ttfb_ms=metric.ttfb_ms,
                    ewma_bw_bps=metric.ewma_bw_bps,
                    supports_range=metric.supports_range,
                )
            )
        ranked.sort(key=lambda item: item.score, reverse=True)
        return ranked


@dataclass
class MirrorProbeOutcome:
    """单次镜像探测结果。"""

    mirror_id: str
    name: str
    category: MirrorCategory
    ok: bool
    ttfb_ms: float | None = None
    bw_bps: float | None = None
    supports_range: bool | None = None
    circuit_open: bool = False
    reason: str = ""
    scores: dict[str, float] = field(default_factory=dict)


class MirrorProber:
    """两阶段轻量并发竞速测速器（单源 <= 256 KiB / <= 3.5s，绝不带 CDK 测 Mirror 酱）。"""

    STAGE2_SAMPLE_BYTES = 1024 * 1024

    def __init__(
        self,
        registry: MirrorRegistry,
        health: MirrorHealthStore,
        *,
        timeout: float = 5.5,
        runtime_bridge: RuntimeMirrorBridge | None = None,
    ) -> None:
        self._registry = registry
        self._health = health
        self._timeout = timeout
        self._runtime_bridge = runtime_bridge

    @property
    def active_engine(self) -> Literal["runtime", "fallback"]:
        """指示当前主动测速是否由 AUTO-MAS-Runtime 统一引擎驱动。"""
        if self._runtime_bridge is not None and self._runtime_bridge.available:
            return "runtime"
        return "fallback"

    async def probe_candidate(
        self,
        client: httpx.AsyncClient,
        candidate: MirrorCandidate,
        *,
        fingerprint: str,
        sample_throughput: bool = True,
        expect_binary: bool = False,
    ) -> MirrorProbeOutcome:
        started = time.monotonic()
        req_headers = {
            "User-Agent": "AutoMasGui",
            "Accept-Encoding": "identity",
            "Range": (
                f"bytes=0-{self.STAGE2_SAMPLE_BYTES - 1}"
                if sample_throughput
                else "bytes=0-0"
            ),
        }
        try:
            async with client.stream("GET", candidate.url, headers=req_headers) as resp:
                headers_at = time.monotonic()
                ttfb_ms = (headers_at - started) * 1000.0
                if resp.status_code not in (200, 206):
                    self._health.record_failure(
                        fingerprint,
                        candidate.mirror_id,
                        reason=f"HTTP {resp.status_code}",
                    )
                    return MirrorProbeOutcome(
                        mirror_id=candidate.mirror_id,
                        name=candidate.name,
                        category=candidate.category,
                        ok=False,
                        ttfb_ms=round(ttfb_ms, 1),
                        reason=f"HTTP {resp.status_code}",
                    )

                ct = resp.headers.get("content-type", "")
                if has_non_identity_encoding(resp.headers) and resp.status_code == 206:
                    supports_range = False
                elif resp.status_code == 206 and parse_content_range(
                    resp.headers.get("content-range", "")
                ):
                    supports_range = True
                else:
                    supports_range = False

                first_chunk = b""
                received = 0
                async for chunk in resp.aiter_bytes(chunk_size=32768):
                    if not first_chunk:
                        first_chunk = chunk[:4096]
                        if is_html_or_error_payload(
                            ct, first_chunk, expect_binary=expect_binary
                        ):
                            self._health.record_failure(
                                fingerprint,
                                candidate.mirror_id,
                                reason="返回疑似 HTML/报错页",
                                poisoned=True,
                                supports_range=False,
                            )
                            return MirrorProbeOutcome(
                                mirror_id=candidate.mirror_id,
                                name=candidate.name,
                                category=candidate.category,
                                ok=False,
                                ttfb_ms=round(ttfb_ms, 1),
                                supports_range=False,
                                circuit_open=True,
                                reason="返回疑似 HTML/报错页（已熔断）",
                            )
                    received += len(chunk)
                    if not sample_throughput:
                        break
                    if (
                        received >= self.STAGE2_SAMPLE_BYTES
                        or (time.monotonic() - headers_at) >= 2.5
                    ):
                        break

                if not first_chunk and is_html_or_error_payload(
                    ct, b"", expect_binary=expect_binary
                ):
                    self._health.record_failure(
                        fingerprint,
                        candidate.mirror_id,
                        reason="返回疑似 HTML/报错页",
                        poisoned=True,
                        supports_range=False,
                    )
                    return MirrorProbeOutcome(
                        mirror_id=candidate.mirror_id,
                        name=candidate.name,
                        category=candidate.category,
                        ok=False,
                        ttfb_ms=round(ttfb_ms, 1),
                        supports_range=False,
                        circuit_open=True,
                        reason="返回疑似 HTML/报错页（已熔断）",
                    )

                bw_bps: float | None = None
                if sample_throughput and received > 0:
                    elapsed = max(0.005, time.monotonic() - headers_at)
                    bw_bps = received / elapsed

            metric = self._health.record_success(
                fingerprint,
                candidate.mirror_id,
                ttfb_ms=ttfb_ms,
                bw_bps=bw_bps,
                supports_range=supports_range,
            )
            defn = self._registry.get(candidate.mirror_id)
            bias = defn.priority_bias if defn else 0.0
            return MirrorProbeOutcome(
                mirror_id=candidate.mirror_id,
                name=candidate.name,
                category=candidate.category,
                ok=True,
                ttfb_ms=round(metric.ttfb_ms or ttfb_ms, 1),
                bw_bps=round(metric.ewma_bw_bps or (bw_bps or 0.0), 1),
                supports_range=metric.supports_range,
                circuit_open=False,
                scores={
                    "range_zip": self._health.score_for_mode(
                        metric, "range_zip", bias=bias
                    ),
                    "fluxdown": self._health.score_for_mode(
                        metric, "fluxdown", bias=bias
                    ),
                    "httpx_full": self._health.score_for_mode(
                        metric, "httpx_full", bias=bias
                    ),
                },
            )
        except Exception as error:
            reason = type(error).__name__
            self._health.record_failure(fingerprint, candidate.mirror_id, reason=reason)
            return MirrorProbeOutcome(
                mirror_id=candidate.mirror_id,
                name=candidate.name,
                category=candidate.category,
                ok=False,
                reason=reason,
            )

    async def probe_mirrorchyan_public(
        self,
        client: httpx.AsyncClient,
        *,
        fingerprint: str,
        ping_url: str = DEFAULT_MIRRORCHYAN_PING_URL,
    ) -> MirrorProbeOutcome:
        """绝不带 CDK 探测 Mirror 酱公开元数据连通性与 TTFB。"""
        if "cdk=" in ping_url.lower():
            raise ValueError("Mirror 酱测速 URL 禁止携带 CDK")
        started = time.monotonic()
        try:
            resp = await client.get(ping_url, headers={"User-Agent": "AutoMasGui"})
            ttfb_ms = (time.monotonic() - started) * 1000.0
            if resp.is_success:
                metric = self._health.record_success(
                    fingerprint, "mirrorchyan", ttfb_ms=ttfb_ms, supports_range=False
                )
                return MirrorProbeOutcome(
                    mirror_id="mirrorchyan",
                    name="Mirror酱",
                    category="credential",
                    ok=True,
                    ttfb_ms=round(metric.ttfb_ms or ttfb_ms, 1),
                    bw_bps=round(metric.ewma_bw_bps or 0.0, 1),
                    supports_range=False,
                    reason="免 CDK 连通探测通过",
                    scores={
                        "httpx_full": self._health.score_for_mode(
                            metric, "httpx_full", bias=6.0
                        )
                    },
                )
            self._health.record_failure(
                fingerprint, "mirrorchyan", reason=f"HTTP {resp.status_code}"
            )
            return MirrorProbeOutcome(
                mirror_id="mirrorchyan",
                name="Mirror酱",
                category="credential",
                ok=False,
                ttfb_ms=round(ttfb_ms, 1),
                supports_range=False,
                reason=f"HTTP {resp.status_code}",
            )
        except Exception as error:
            reason = type(error).__name__
            self._health.record_failure(fingerprint, "mirrorchyan", reason=reason)
            return MirrorProbeOutcome(
                mirror_id="mirrorchyan",
                name="Mirror酱",
                category="credential",
                ok=False,
                supports_range=False,
                reason=reason,
            )

    async def probe_candidates(
        self,
        candidates: list[MirrorCandidate],
        *,
        proxy: httpx.Proxy | None = None,
        sample_throughput: bool = True,
        expect_binary: bool = False,
        include_mirrorchyan: bool = False,
        client: httpx.AsyncClient | None = None,
        mode: RouteMode = "httpx_full",
    ) -> list[MirrorProbeOutcome]:
        """并发轻量探测全部候选镜像；生产态优先委托 AUTO-MAS-Runtime 统一测速并同步健康表。"""
        if (
            client is None
            and self._runtime_bridge is not None
            and self._runtime_bridge.available
        ):
            try:
                outcomes = await self._runtime_bridge.probe_candidates(
                    candidates,
                    proxy=proxy,
                    sample_throughput=sample_throughput,
                    expect_binary=expect_binary,
                    include_mirrorchyan=include_mirrorchyan,
                    timeout_seconds=self._timeout,
                    mode=mode,
                )
                self._health.reload()
                return outcomes
            except ValueError:
                raise
            except Exception as error:
                _logger.warning(
                    f"Runtime 统一测速调用失败，已自动降级到内置探测: {type(error).__name__}: {error}"
                )

        fp = proxy_fingerprint(proxy)
        owns_client = client is None
        http_client = client or httpx.AsyncClient(
            proxy=proxy,
            follow_redirects=True,
            timeout=httpx.Timeout(self._timeout, connect=self._timeout),
        )
        try:
            tasks = [
                self.probe_candidate(
                    http_client,
                    candidate,
                    fingerprint=fp,
                    sample_throughput=sample_throughput,
                    expect_binary=expect_binary,
                )
                for candidate in candidates
            ]
            if include_mirrorchyan:
                tasks.append(self.probe_mirrorchyan_public(http_client, fingerprint=fp))
            return list(await asyncio.gather(*tasks))
        finally:
            if owns_client:
                await http_client.aclose()

    async def ensure_fresh_for_mode(
        self,
        candidates: list[MirrorCandidate],
        *,
        mode: RouteMode,
        proxy: httpx.Proxy | None = None,
        ttl_seconds: float = MirrorHealthStore.DEFAULT_TTL_SECONDS,
        client: httpx.AsyncClient | None = None,
    ) -> list[MirrorCandidate]:
        """切换模式前查健康表；若该模式下无新鲜有效样本，自动发起一次 2~3s 轻量竞速。"""
        fp = proxy_fingerprint(proxy)
        fresh_valid = [
            c
            for c in candidates
            if not self._health.get_metric(fp, c.mirror_id).is_stale(ttl_seconds)
            and self._health.score_for_mode(
                self._health.get_metric(fp, c.mirror_id), mode
            )
            >= 0
        ]
        if not fresh_valid and candidates:
            await self.probe_candidates(
                candidates,
                proxy=proxy,
                sample_throughput=True,
                expect_binary=True,
                include_mirrorchyan=False,
                client=client,
                mode=mode,
            )
        return self._health.rank_candidates(
            candidates, fingerprint=fp, mode=mode, registry=self._registry
        )
