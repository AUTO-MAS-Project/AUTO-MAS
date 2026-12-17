"""逐包核对目标 SDK、证据摘要与升级，并在整批完整时联合求解依赖。"""

from __future__ import annotations

import json
import shutil
import ssl
import tempfile
from pathlib import Path
from typing import Any

import httpx
from packaging.tags import sys_tags

from plugin_acceptance.common import (
    ToolError,
    filename_safe,
    select_evidence,
    tag_rank,
)
from plugin_acceptance.inputs import Context
from plugin_acceptance.resolve import resolve_batch
from plugin_acceptance.source import download, fetch_links, fetch_metadata
from plugin_acceptance.upgrade import check_upgrade
from plugin_acceptance.wheel_manifest import (
    PluginMetadataError,
    SdkVersionMismatch,
    WheelMetadata,
    inspect_metadata,
    inspect_wheel,
)

PENDING_REASONS = frozenset(
    {
        "evidence_incompatible",
        "evidence_artifact_not_published",
        "yanked",
        "not_published",
        "no_platform_wheel",
        "no_sdk_compatible_wheel",
    }
)


def _result(
    row: dict[str, Any], status: str, reason: str | None, *, ready: bool = False
) -> tuple[dict[str, Any], Path | None, bool]:
    row["status"] = status
    row["reason"] = reason
    return row, None, ready


def _new_row(
    package: str, expected_id: str | None, row_extra: dict[str, Any] | None = None
) -> dict[str, Any]:
    library = expected_id is None
    row: dict[str, Any] = {
        "packageName": package,
        "pluginId": expected_id,
        "library": library,
        "version": None,
        "filename": None,
        "sha256": None,
        "requiresCore": None,
        "evidence": "not_run",
        "upgrade": "not_applicable" if library else "not_run",
        "dependencies": "not_run",
        "status": "pending",
        "reason": None,
    }
    if row_extra:
        row.update(row_extra)
    return row


async def _select_from_evidence(
    ctx: Context,
    row: dict[str, Any],
    package: str,
    expected_id: str | None,
    entry: Any,
    links: list[Any],
    all_links: list[Any],
    client: httpx.AsyncClient,
    staging: Path,
) -> tuple[WheelMetadata | None, Path | None, str | None]:
    """按证据指定的制品下载并校验；返回 (元数据, 路径, 失败/待验收原因)。"""
    library = expected_id is None
    matching = [link for link in links if link.filename == entry.filename]
    if not matching:
        if any(link.filename == entry.filename for link in all_links):
            return None, None, "evidence_incompatible"
        return None, None, "evidence_artifact_not_published"
    link = matching[0]
    if not filename_safe(link.filename):
        return None, None, "filename_unsafe"
    if link.yanked:
        return None, None, "yanked"
    if link.sha256 is not None and link.sha256 != entry.sha256:
        return None, None, "index_digest_mismatch"
    downloaded = await download(client, link, staging)
    if downloaded is None:
        return None, None, "download_failed"
    path, digest = downloaded
    if digest != entry.sha256:
        return None, None, "digest_mismatch"
    try:
        meta = inspect_wheel(
            path,
            sdk_version=str(ctx.sdk),
            expected_plugin_id=expected_id,
            library=library,
        )
    except SdkVersionMismatch:
        return None, None, "sdk_mismatch"
    except PluginMetadataError:
        return None, None, "metadata_invalid"
    row["evidence"] = "matched"
    return meta, path, None


async def _select_without_evidence(
    ctx: Context,
    row: dict[str, Any],
    package: str,
    expected_id: str | None,
    links: list[Any],
    rank: dict[Any, int],
    client: httpx.AsyncClient,
    staging: Path,
) -> tuple[WheelMetadata | None, Path | None, str | None]:
    """无证据摘要时，按版本新到旧选第一个精确匹配目标 SDK 的兼容 wheel。"""
    library = expected_id is None
    active = [link for link in links if not link.yanked]
    if not active:
        return None, None, "yanked"
    versions = sorted({link.version for link in active}, reverse=True)
    for version in versions:
        candidates = [link for link in active if link.version == version]
        link = min(
            candidates,
            key=lambda item: (tag_rank(item.tags, rank), item.filename),
        )
        if not filename_safe(link.filename):
            return None, None, "filename_unsafe"
        metadata = await fetch_metadata(client, link)
        if metadata is not None:
            try:
                inspect_metadata(
                    metadata,
                    link.filename,
                    sdk_version=str(ctx.sdk),
                    expected_plugin_id=expected_id,
                    library=library,
                )
            except SdkVersionMismatch:
                continue
            except PluginMetadataError:
                return None, None, "metadata_invalid"
        downloaded = await download(client, link, staging)
        if downloaded is None:
            return None, None, "download_failed"
        path, digest = downloaded
        if link.sha256 is not None and link.sha256 != digest:
            return None, None, "index_digest_mismatch"
        try:
            meta = inspect_wheel(
                path,
                sdk_version=str(ctx.sdk),
                expected_plugin_id=expected_id,
                library=library,
            )
        except SdkVersionMismatch:
            path.unlink(missing_ok=True)
            continue
        except PluginMetadataError:
            return None, None, "metadata_invalid"
        row["evidence"] = "missing"
        return meta, path, None
    return None, None, "no_sdk_compatible_wheel"


async def _check_package(
    ctx: Context,
    package: str,
    expected_id: str | None,
    rank: dict[Any, int],
    client: httpx.AsyncClient,
    staging: Path,
    work: Path,
) -> tuple[dict[str, Any], Path | None, bool]:
    """核对单个受维护包的发行源制品、证据、升级与候选状态。"""
    library = expected_id is None
    row = _new_row(package, expected_id)
    entry, problem = select_evidence(ctx.evidence.get(package, []), rank)
    if problem == "conflict":
        return _result(row, "failed", "evidence_conflict")
    if problem == "incompatible":
        return _result(row, "pending", "evidence_incompatible")
    raw_links, page_problem = await fetch_links(client, ctx.source, package)
    if page_problem is not None:
        status = "pending" if page_problem in PENDING_REASONS else "failed"
        return _result(row, status, page_problem)
    links = [link for link in raw_links if tag_rank(link.tags, rank) is not None]
    if not links:
        return _result(row, "pending", "no_platform_wheel")
    if entry is not None:
        meta, path, reason = await _select_from_evidence(
            ctx, row, package, expected_id, entry, links, raw_links, client, staging
        )
    else:
        meta, path, reason = await _select_without_evidence(
            ctx, row, package, expected_id, links, rank, client, staging
        )
    if reason is not None:
        status = "pending" if reason in PENDING_REASONS else "failed"
        return _result(row, status, reason)
    assert meta is not None and path is not None
    row.update(
        version=meta.version,
        filename=path.name,
        sha256=meta.sha256,
        requiresCore=list(meta.requires_core),
    )
    pending_reason: str | None = "awaiting_evidence" if entry is None else None
    if not library:
        baseline = ctx.baselines.get(package)
        if baseline is None:
            row["upgrade"] = "pending"
            pending_reason = pending_reason or "awaiting_upgrade"
        else:
            status, upgrade_reason = await check_upgrade(
                client,
                package=package,
                expected_id=expected_id,
                baseline=baseline,
                links=links,
                candidate=meta,
                candidate_path=path,
                rank=rank,
                work=work,
            )
            if status == "passed":
                row["upgrade"] = "passed"
            elif status == "pending":
                row["upgrade"] = "pending"
                pending_reason = pending_reason or upgrade_reason or "awaiting_upgrade"
            else:
                row["upgrade"] = "failed"
                row["status"] = "failed"
                row["reason"] = upgrade_reason or "upgrade_failed"
                return row, path, False
    if pending_reason is not None:
        row["status"] = "pending"
        row["reason"] = pending_reason
        return row, path, False
    row["status"] = "pending"
    row["reason"] = "dependencies_not_run"
    return row, path, True


def _apply_resolution(
    rows: dict[str, dict[str, Any]],
    selected: dict[str, Path],
    ready: set[str],
    resolution: dict[str, Any],
) -> None:
    """单包已就绪但依赖求解未通过时，不误记 passed，也不覆盖已有失败或待验收原因。"""
    status = resolution["status"]
    for package, row in rows.items():
        if package not in selected:
            continue
        if status == "passed":
            row["dependencies"] = "passed"
            if package in ready:
                row["status"] = "passed"
                row["reason"] = None
        elif status == "dependency_unresolved":
            row["dependencies"] = "failed"
            if package in ready:
                row["status"] = "failed"
                row["reason"] = "dependency_unresolved"
        else:
            row["dependencies"] = "not_run"


def _commit_downloads(
    download_dir: Path | None,
    rows: dict[str, dict[str, Any]],
    selected: dict[str, Path],
) -> None:
    """只把已通过验收的制品放入输出目录，待验收与失败制品不冒充通过。"""
    if download_dir is None:
        return
    accepted = [
        path
        for package, path in selected.items()
        if rows[package]["status"] == "passed"
    ]
    if not accepted:
        return
    download_dir.mkdir(parents=True, exist_ok=True)
    for path in accepted:
        shutil.copyfile(path, download_dir / path.name)


async def _collect(
    ctx: Context,
    rank: dict[Any, int],
    work: Path,
) -> tuple[dict[str, dict[str, Any]], dict[str, Path], set[str]]:
    rows: dict[str, dict[str, Any]] = {}
    selected: dict[str, Path] = {}
    ready: set[str] = set()
    staging = work / "wheels"
    staging.mkdir()
    options: dict[str, Any] = {}
    if ctx.source.lower().startswith("https://"):
        try:
            import truststore

            options["verify"] = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        except ImportError:
            pass
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(30.0), follow_redirects=True, **options
    ) as client:
        for package, expected_id in ctx.inventory.items():
            row, path, is_ready = await _check_package(
                ctx, package, expected_id, rank, client, staging, work
            )
            rows[package] = row
            if path is not None:
                selected[package] = path
            if is_ready:
                ready.add(package)
    return rows, selected, ready


async def verify(ctx: Context) -> dict[str, Any]:
    """执行一次配套验收并返回机器可读报告。"""
    rank = {tag: index for index, tag in enumerate(sys_tags())}
    with tempfile.TemporaryDirectory(prefix="auto-mas-acceptance-") as temporary:
        work = Path(temporary)
        rows, selected, ready = await _collect(ctx, rank, work)
        if any(row["status"] == "failed" for row in rows.values()):
            resolution: dict[str, Any] = {
                "status": "skipped",
                "reason": "existing_failures",
            }
        elif len(ready) != len(rows):
            resolution = {"status": "skipped", "reason": "incomplete_batch"}
        else:
            wheels = [
                (package, selected[package]) for package, _ in ctx.inventory.items()
            ]
            resolution = await resolve_batch(ctx, wheels, work)
        _apply_resolution(rows, selected, ready, resolution)
        summary = {
            status: sum(1 for row in rows.values() if row["status"] == status)
            for status in ("passed", "pending", "failed")
        }
        complete = (
            summary["pending"] == 0
            and summary["failed"] == 0
            and resolution["status"] == "passed"
        )
        report = {
            "schema": 1,
            "stage": ctx.stage,
            "hostSha": ctx.host_sha,
            "sdk": str(ctx.sdk),
            "platform": ctx.platform_tag,
            "source": ctx.source,
            "strict": ctx.strict,
            "complete": complete,
            "resolution": resolution,
            "summary": summary,
            "packages": [rows[package] for package, _ in ctx.inventory.items()],
        }
        # 先落报告再交付制品：报告写不出时不留下看似被验收通过的下载。
        if ctx.report_path is not None:
            try:
                ctx.report_path.write_text(
                    json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
            except OSError as error:
                raise ToolError(
                    f"无法写入验收报告 {ctx.report_path}：{error}"
                ) from error
        _commit_downloads(ctx.download_dir, rows, selected)
    return report
