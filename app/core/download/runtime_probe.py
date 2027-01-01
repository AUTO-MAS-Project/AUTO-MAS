"""AUTO-MAS-Runtime 统一镜像测速桥接器。

职责分工：
- 主动测速 / 缓存过期重测：直接调用 `auto-mas-runtime mirror probe`（Go 并发探测、严格 206 Range 判定、
  HTML/报错脏页熔断、按代理指纹分桶隔离、EWMA 平滑与跨进程文件锁持久化）；
- 高频路由决策：由 Python `MirrorHealthStore` 直接只读 `<app-root>/runtime-state/mirror-health.json`，
  零子进程启动开销；
- 真实下载反馈回写：支持调用 `auto-mas-runtime mirror report` 或直接原子更新同一 schema v1 文件。
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from app.utils import get_logger

if TYPE_CHECKING:
    from app.core.download.mirrors import MirrorCandidate, MirrorProbeOutcome

logger = get_logger("Runtime测速桥接")

RUNTIME_EXECUTABLE_NAME = (
    "auto-mas-runtime.exe" if sys.platform == "win32" else "auto-mas-runtime"
)


def _proxy_to_str(proxy: httpx.Proxy | str | None) -> str:
    if proxy is None:
        return ""
    return str(proxy.url if isinstance(proxy, httpx.Proxy) else proxy).strip()


def resolve_runtime_executable(
    explicit: Path | str | None = None,
    *,
    repo_root: Path | None = None,
) -> Path | None:
    """按与 Electron launchConfig 一致的优先级定位 `auto-mas-runtime` 可执行文件。"""
    candidates: list[Path] = []
    if explicit is not None and str(explicit).strip():
        candidates.append(Path(explicit))

    env_exe = os.environ.get("AUTO_MAS_RUNTIME_EXE", "").strip()
    if env_exe:
        candidates.append(Path(env_exe))

    base_root = repo_root or Path(__file__).resolve().parents[3]
    candidates.extend(
        [
            base_root / "resources" / RUNTIME_EXECUTABLE_NAME,
            Path.cwd() / "resources" / RUNTIME_EXECUTABLE_NAME,
            # 本地开发态常见并列仓构建产物（AUTO-MAS-dev 同级的 AUTO-MAS-Runtime/bin）
            base_root.parent / "AUTO-MAS-Runtime" / "bin" / RUNTIME_EXECUTABLE_NAME,
        ]
    )

    for candidate in candidates:
        try:
            resolved = candidate.expanduser().resolve()
            if resolved.is_file():
                return resolved
        except OSError:
            continue

    found = shutil.which(RUNTIME_EXECUTABLE_NAME) or shutil.which("auto-mas-runtime")
    if found:
        return Path(found).resolve()
    return None


def resolve_runtime_app_root(fallback_root: Path | None = None) -> Path:
    """解析 Runtime `--app-root`（与 `<app-root>/runtime-state/mirror-health.json` 对齐）。"""
    for env_name in ("AUTO_MAS_BACKEND_RUNTIME_ROOT", "AUTO_MAS_RUNTIME_ROOT"):
        val = os.environ.get(env_name, "").strip()
        if val:
            return Path(val).expanduser().resolve()
    if fallback_root is not None:
        return fallback_root.resolve()
    return Path.cwd().resolve()


class RuntimeMirrorBridge:
    """面向 `auto-mas-runtime mirror probe / report` 的异步子进程封装。"""

    def __init__(
        self,
        *,
        executable: Path | None,
        app_root: Path,
        command_timeout: float = 15.0,
    ) -> None:
        self._executable = executable
        self._app_root = app_root.resolve()
        self._command_timeout = command_timeout

    @classmethod
    def discover(
        cls,
        *,
        app_root: Path | None = None,
        explicit_executable: Path | str | None = None,
        repo_root: Path | None = None,
        command_timeout: float = 15.0,
    ) -> RuntimeMirrorBridge:
        exe = resolve_runtime_executable(explicit_executable, repo_root=repo_root)
        root = resolve_runtime_app_root(app_root)
        return cls(
            executable=exe,
            app_root=root,
            command_timeout=command_timeout,
        )

    @property
    def executable(self) -> Path | None:
        return self._executable

    @property
    def app_root(self) -> Path:
        return self._app_root

    @property
    def available(self) -> bool:
        return self._executable is not None and self._executable.is_file()

    @property
    def health_file(self) -> Path:
        return self._app_root / "runtime-state" / "mirror-health.json"

    async def _exec_ndjson(self, sub_args: list[str]) -> dict[str, Any]:
        if not self.available or self._executable is None:
            raise RuntimeError("auto-mas-runtime executable unavailable")
        self._app_root.mkdir(parents=True, exist_ok=True)
        cmd = [
            str(self._executable),
            "--app-root",
            str(self._app_root),
            "--output",
            "ndjson",
            *sub_args,
        ]
        creationflags = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        )
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            creationflags=creationflags,
        )
        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                proc.communicate(), timeout=self._command_timeout
            )
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise TimeoutError("auto-mas-runtime mirror command timed out") from None

        result_event: dict[str, Any] | None = None
        for raw_line in stdout_bytes.decode("utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict) and parsed.get("type") == "result":
                result_event = parsed

        if result_event is None:
            stderr_text = stderr_bytes.decode("utf-8", errors="replace").strip()
            raise RuntimeError(
                f"runtime mirror command exited {proc.returncode} without result: {stderr_text[:200]}"
            )
        if not result_event.get("success", False):
            raise RuntimeError(
                str(
                    result_event.get("message")
                    or result_event.get("code")
                    or "runtime mirror failed"
                )
            )
        details = result_event.get("details")
        return details if isinstance(details, dict) else {}

    async def probe_candidates(
        self,
        candidates: list[MirrorCandidate],
        *,
        proxy: httpx.Proxy | str | None = None,
        sample_throughput: bool = True,
        expect_binary: bool = False,
        include_mirrorchyan: bool = False,
        mirrorchyan_url: str | None = None,
        timeout_seconds: float = 3.5,
        mode: str = "httpx_full",
    ) -> list[MirrorProbeOutcome]:
        """委托 Runtime 执行并发竞速测速并解析为标准 MirrorProbeOutcome 列表。"""
        from app.core.download.mirrors import MirrorProbeOutcome

        if (
            include_mirrorchyan
            and mirrorchyan_url
            and "cdk=" in mirrorchyan_url.lower()
        ):
            raise ValueError("Mirror 酱测速 URL 禁止携带 CDK")

        args: list[str] = [
            "mirror",
            "probe",
            "--mode",
            mode,
            "--timeout-ms",
            str(max(500, int(timeout_seconds * 1000))),
            f"--sample-throughput={'true' if sample_throughput else 'false'}",
            f"--expect-binary={'true' if expect_binary else 'false'}",
            f"--include-mirrorchyan={'true' if include_mirrorchyan else 'false'}",
        ]
        if mirrorchyan_url:
            args.extend(["--mirrorchyan-url", mirrorchyan_url])
        proxy_str = _proxy_to_str(proxy)
        if proxy_str:
            args.extend(["--proxy", proxy_str])
        for cand in candidates:
            args.extend(["--candidate", f"{cand.mirror_id}={cand.url}"])

        details = await self._exec_ndjson(args)
        raw_outcomes = details.get("outcomes")
        if not isinstance(raw_outcomes, list):
            return []

        outcomes: list[MirrorProbeOutcome] = []
        for item in raw_outcomes:
            if not isinstance(item, dict):
                continue
            raw_scores = item.get("scores")
            scores = (
                {str(k): float(v) for k, v in raw_scores.items()}
                if isinstance(raw_scores, dict)
                else {}
            )
            outcomes.append(
                MirrorProbeOutcome(
                    mirror_id=str(item.get("mirror_id", "")),
                    name=str(item.get("name", "")),
                    category=item.get("category", "official"),  # type: ignore[arg-type]
                    ok=bool(item.get("ok", False)),
                    ttfb_ms=(
                        float(item["ttfb_ms"])
                        if item.get("ttfb_ms") is not None
                        else None
                    ),
                    bw_bps=(
                        float(item["bw_bps"])
                        if item.get("bw_bps") is not None
                        else None
                    ),
                    supports_range=(
                        bool(item["supports_range"])
                        if item.get("supports_range") is not None
                        else None
                    ),
                    circuit_open=bool(item.get("circuit_open", False)),
                    reason=str(item.get("reason", "")),
                    scores=scores,
                )
            )
        return outcomes

    async def report_outcome(
        self,
        *,
        mirror_id: str,
        ok: bool,
        proxy: httpx.Proxy | str | None = None,
        ttfb_ms: float | None = None,
        bw_bps: float | None = None,
        supports_range: bool | None = None,
        multi_conn_ok: bool | None = None,
        poisoned: bool = False,
        reason: str = "",
    ) -> bool:
        """将真实下载结果或故障熔断反馈回写进 Runtime 统一健康表。"""
        if not self.available:
            return False
        args: list[str] = [
            "mirror",
            "report",
            "--mirror-id",
            mirror_id,
            f"--ok={'true' if ok else 'false'}",
            f"--poisoned={'true' if poisoned else 'false'}",
        ]
        proxy_str = _proxy_to_str(proxy)
        if proxy_str:
            args.extend(["--proxy", proxy_str])
        if ttfb_ms is not None and ttfb_ms >= 0:
            args.extend(["--ttfb-ms", f"{ttfb_ms:.2f}"])
        if bw_bps is not None and bw_bps > 0:
            args.extend(["--bw-bps", f"{bw_bps:.2f}"])
        if supports_range is not None:
            args.extend(["--supports-range", "true" if supports_range else "false"])
        if multi_conn_ok is not None:
            args.extend(["--multi-conn-ok", "true" if multi_conn_ok else "false"])
        if reason:
            args.extend(["--reason", reason[:160]])
        try:
            await self._exec_ndjson(args)
            return True
        except Exception as error:
            logger.debug(f"Runtime mirror report 回写失败（已忽略）: {error}")
            return False
