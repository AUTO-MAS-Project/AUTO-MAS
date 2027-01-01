"""AUTO-MAS 下载中心 v2 核心组件。"""

from app.core.download.baselines import BaselineRecord, BaselineStore
from app.core.download.chunked_http import (
    ChunkedDownloadResult,
    MirrorSwitchRequested,
    compute_slow_threshold_bps,
    download_with_mirrors,
)
from app.core.download.mirrors import (
    DEFAULT_GITHUB_PROBE_URL,
    DEFAULT_MIRRORCHYAN_PING_URL,
    MirrorCandidate,
    MirrorDefinition,
    MirrorHealthStore,
    MirrorMetric,
    MirrorProbeOutcome,
    MirrorProber,
    MirrorRegistry,
    has_non_identity_encoding,
    is_html_or_error_payload,
    proxy_fingerprint,
)
from app.core.download.range_zip import (
    RangeRebuildFallback,
    RangeRebuildResult,
    coalesce_ranges,
    rebuild_zip_async,
)
from app.core.download.rate_limiter import PriorityRateLimiter, TokenBucket
from app.core.download.router import ArtifactRouter, RouteResult
from app.core.download.runtime_probe import (
    RuntimeMirrorBridge,
    resolve_runtime_app_root,
    resolve_runtime_executable,
)

__all__ = [
    "ArtifactRouter",
    "BaselineRecord",
    "BaselineStore",
    "ChunkedDownloadResult",
    "DEFAULT_GITHUB_PROBE_URL",
    "DEFAULT_MIRRORCHYAN_PING_URL",
    "MirrorCandidate",
    "MirrorDefinition",
    "MirrorHealthStore",
    "MirrorMetric",
    "MirrorProbeOutcome",
    "MirrorProber",
    "MirrorRegistry",
    "MirrorSwitchRequested",
    "PriorityRateLimiter",
    "RangeRebuildFallback",
    "RangeRebuildResult",
    "RouteResult",
    "RuntimeMirrorBridge",
    "TokenBucket",
    "coalesce_ranges",
    "compute_slow_threshold_bps",
    "download_with_mirrors",
    "has_non_identity_encoding",
    "is_html_or_error_payload",
    "proxy_fingerprint",
    "rebuild_zip_async",
    "resolve_runtime_app_root",
    "resolve_runtime_executable",
]
