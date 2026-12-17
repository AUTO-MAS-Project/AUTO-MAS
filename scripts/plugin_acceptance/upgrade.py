"""同版本升级实测：从发行源取已装基线，在隔离目录安装并升级到候选 wheel。"""

from __future__ import annotations

import sys
from email.parser import Parser
from pathlib import Path
from typing import Any

import httpx
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from app.plugin.runtime.market_index import SimpleWheelLink
from app.plugin.uv import precheck
from app.utils import ProcessRunner
from plugin_acceptance.common import (
    ToolError,
    filename_safe,
    tag_rank,
)
from plugin_acceptance.source import download
from plugin_acceptance.wheel_manifest import (
    PluginMetadataError,
    WheelMetadata,
    inspect_wheel,
)


async def run_uv(
    args: list[str], *, timeout: float, env: dict[str, str] | None = None
) -> Any:
    """调用 uv，任何启动或超时故障都归为工具错误。"""
    try:
        uv = precheck.ensure()
        return await ProcessRunner.run_process(uv, *args, timeout=timeout, env=env)
    except Exception as error:
        raise ToolError(f"uv 执行失败：{type(error).__name__}: {error}") from error


def _installed_metadata(site: Path, package: str) -> list[Any]:
    found: list[Any] = []
    for dist in sorted(site.glob("*.dist-info")):
        try:
            metadata = Parser().parsestr(
                (dist / "METADATA").read_text(encoding="utf-8")
            )
        except OSError:
            continue
        if canonicalize_name(metadata.get("Name", "")) == package:
            found.append(metadata)
    return found


def _metadata_core(metadata: Any) -> tuple[str, ...]:
    values: list[str] = []
    for raw in metadata.get_all("Requires-Dist", []) or []:
        try:
            requirement = Requirement(raw)
        except ValueError:
            continue
        if canonicalize_name(requirement.name) == "auto-mas-core":
            values.append(str(requirement))
    return tuple(sorted(values))


async def _install_into(
    wheel: Path, site: Path, package: str, expected_version: Version
) -> Any | None:
    try:
        result = await run_uv(
            [
                "pip",
                "install",
                "--target",
                str(site),
                "--python",
                sys.executable,
                "--no-deps",
                "--offline",
                str(wheel),
            ],
            timeout=180,
        )
    except ToolError:
        return None
    if result.returncode != 0:
        return None
    installed = _installed_metadata(site, package)
    if len(installed) != 1:
        return None
    try:
        if Version(str(installed[0]["Version"])) != expected_version:
            return None
    except InvalidVersion:
        return None
    return installed[0]


async def check_upgrade(
    client: httpx.AsyncClient,
    *,
    package: str,
    expected_id: str,
    baseline: Version,
    links: list[SimpleWheelLink],
    candidate: WheelMetadata,
    candidate_path: Path,
    rank: dict[Any, int],
    work: Path,
) -> tuple[str, str | None]:
    """返回 (passed|pending|failed, 原因)；只证明 wheel 文件替换成功。"""
    baseline_links = [
        link
        for link in links
        if link.version == baseline
        and not link.yanked
        and tag_rank(link.tags, rank) is not None
    ]
    if not baseline_links:
        return "pending", "upgrade_baseline_unavailable"
    link = min(
        baseline_links,
        key=lambda item: (tag_rank(item.tags, rank), item.filename),
    )
    if not filename_safe(link.filename):
        return "failed", "baseline_integrity_failed"
    downloaded = await download(client, link, work / "baselines")
    if downloaded is None:
        return "pending", "upgrade_baseline_unavailable"
    baseline_path, digest = downloaded
    if link.sha256 is not None and link.sha256 != digest:
        return "failed", "baseline_integrity_failed"
    try:
        baseline_meta = inspect_wheel(baseline_path)
    except PluginMetadataError:
        return "failed", "baseline_integrity_failed"
    if baseline_meta.plugin_id != expected_id:
        return "pending", "upgrade_baseline_identity_unconfirmed"
    if Version(candidate.version) <= Version(baseline_meta.version):
        return "failed", "upgrade_not_newer"
    site = work / "upgrade-sites" / package
    installed = await _install_into(
        baseline_path, site, package, Version(baseline_meta.version)
    )
    if installed is None:
        return "failed", "upgrade_failed"
    upgraded = await _install_into(
        candidate_path, site, package, Version(candidate.version)
    )
    if upgraded is None:
        return "failed", "upgrade_failed"
    if _metadata_core(upgraded) != tuple(sorted(candidate.requires_core)):
        return "failed", "upgrade_failed"
    return "passed", None
