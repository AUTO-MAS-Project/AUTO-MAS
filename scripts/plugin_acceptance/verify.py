"""逐包核对目标 SDK、证据摘要与升级，并对已就绪子集联合求解依赖。"""

from __future__ import annotations

import json
import shutil
import ssl
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
from packaging.tags import sys_tags
from packaging.utils import canonicalize_name

from app.plugin.package_indexes import source_candidates
from plugin_acceptance.batch import (
    check_upgrade,
    host_dependency_names,
    resolve_batch,
)
from plugin_acceptance.inputs import (
    Context,
    ToolError,
    filename_safe,
    select_evidence,
    tag_rank,
)
from plugin_acceptance.source import download, fetch_links, fetch_metadata
from plugin_acceptance.wheel_manifest import (
    PluginMetadataError,
    SdkVersionMismatch,
    WheelMetadata,
    active_requirements,
    inspect_metadata,
    inspect_wheel,
    read_wheel_metadata,
)

PENDING_REASONS = frozenset(
    {
        "evidence_incompatible",
        "evidence_artifact_not_published",
        "yanked",
        "not_published",
        "no_platform_wheel",
        "no_sdk_compatible_wheel",
        "history_scan_exhausted",
    }
)
MAX_HISTORY_SCANS = 10


def _result(
    row: dict[str, Any],
    status: str,
    reason: str | None,
    *,
    ready: bool = False,
) -> tuple[dict[str, Any], Path | None, bool]:
    row["status"] = status
    row["reason"] = reason
    return row, None, ready


def _new_row(ctx: Context, package: str) -> dict[str, Any]:
    library = package in ctx.selection.libraries
    expected = ctx.selection.expected_ids.get(package)
    third_party = expected is None and not library
    return {
        "packageName": package,
        "pluginId": expected,
        "library": library,
        "thirdParty": third_party,
        "version": None,
        "filename": None,
        "sha256": None,
        "requiresCore": None,
        "evidence": "not_run",
        "upgrade": "not_applicable" if library else "not_run",
        "upgradeInfo": {},
        "dependencies": "not_run",
        "status": "pending",
        "reason": None,
    }


async def _select_from_evidence(
    ctx: Context,
    row: dict[str, Any],
    package: str,
    entry: Any,
    links: list[Any],
    all_links: list[Any],
    client: httpx.AsyncClient,
    staging: Path,
) -> tuple[WheelMetadata | None, Path | None, str | None]:
    """按证据指定的制品下载并校验；返回 (元数据, 路径, 失败/待验收原因)。"""
    library = package in ctx.selection.libraries
    expected_id = ctx.selection.expected_ids.get(package)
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
            require_plugin=not library and expected_id is None,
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
    links: list[Any],
    rank: dict[Any, int],
    client: httpx.AsyncClient,
    staging: Path,
) -> tuple[WheelMetadata | None, Path | None, str | None]:
    """无证据摘要时，按版本新到旧选第一个兼容目标 SDK 的 wheel。"""
    library = package in ctx.selection.libraries
    expected_id = ctx.selection.expected_ids.get(package)
    require_plugin = not library and expected_id is None
    active = [link for link in links if not link.yanked]
    if not active:
        return None, None, "yanked"
    versions = sorted({link.version for link in active}, reverse=True)
    for scanned, version in enumerate(versions):
        if scanned >= MAX_HISTORY_SCANS:
            return None, None, "history_scan_exhausted"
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
                    require_plugin=require_plugin,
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
                require_plugin=require_plugin,
            )
        except SdkVersionMismatch:
            path.unlink(missing_ok=True)
            continue
        except PluginMetadataError:
            return None, None, "metadata_invalid"
        row["evidence"] = "missing"
        return meta, path, None
    return None, None, "no_sdk_compatible_wheel"


async def _select_candidate(
    ctx: Context,
    row: dict[str, Any],
    package: str,
    rank: dict[Any, int],
    client: httpx.AsyncClient,
    staging: Path,
) -> tuple[WheelMetadata | None, Path | None, list[Any], str, str | None]:
    """选定候选制品与当前平台兼容链接；返回 (元数据, 路径, 链接, 行状态, 原因)。

    原因非 None 表示未选出候选，行状态即该原因对应的 passed/pending/failed 口径。
    """
    issue = ctx.evidence_issues.get(package)
    entry, problem = select_evidence(ctx.evidence.get(package, []), rank)
    if issue is not None and (entry is None or issue[0] == "failed"):
        return None, None, [], issue[0], issue[1]
    if problem == "conflict":
        return None, None, [], "failed", "evidence_conflict"
    if problem == "incompatible":
        return None, None, [], "pending", "evidence_incompatible"
    raw_links, page_problem = await fetch_links(client, ctx.source, package)
    if page_problem is not None:
        status = "pending" if page_problem in PENDING_REASONS else "failed"
        return None, None, [], status, page_problem
    links = [link for link in raw_links if tag_rank(link.tags, rank) is not None]
    if not links:
        return None, None, [], "pending", "no_platform_wheel"
    if entry is not None:
        meta, path, reason = await _select_from_evidence(
            ctx, row, package, entry, links, raw_links, client, staging
        )
    else:
        meta, path, reason = await _select_without_evidence(
            ctx, row, package, links, rank, client, staging
        )
    if reason is not None:
        status = "pending" if reason in PENDING_REASONS else "failed"
        return None, None, [], status, reason
    return meta, path, links, "selected", None


async def _settle_upgrade(
    ctx: Context,
    row: dict[str, Any],
    package: str,
    client: httpx.AsyncClient,
    links: list[Any],
    candidate: WheelMetadata,
    candidate_path: Path,
    rank: dict[Any, int],
    work: Path,
    *,
    has_evidence: bool,
) -> tuple[bool, str | None]:
    """执行升级实测并写回行字段；返回 (是否终止结算, 升级待验收原因)。"""
    status, upgrade_reason, extra = await check_upgrade(
        client,
        ctx,
        package=package,
        expected_id=ctx.selection.expected_ids.get(package),
        baseline=ctx.baselines.get(package),
        links=links,
        candidate=candidate,
        candidate_path=candidate_path,
        rank=rank,
        work=work,
        run_import_smoke=has_evidence,
    )
    row["upgradeInfo"] = extra
    if status in ("passed", "not_applicable"):
        row["upgrade"] = status
        row["upgradeReason"] = upgrade_reason if status == "not_applicable" else None
        return False, None
    if status == "pending":
        row["upgrade"] = "pending"
        return False, upgrade_reason or "awaiting_upgrade"
    if status == "tool_error":
        row["upgrade"] = "pending"
        row["status"] = "pending"
        row["reason"] = "upgrade_tool_error"
        row["upgradeReason"] = upgrade_reason
        return True, None
    row["upgrade"] = "failed"
    row["status"] = "failed"
    row["reason"] = upgrade_reason or "upgrade_failed"
    return True, None


def _finalize_row(
    row: dict[str, Any], *, has_evidence: bool, pending_reason: str | None
) -> bool:
    """写回依赖求解前的行状态；返回是否进入就绪子集。"""
    if not has_evidence:
        row["status"] = "pending"
        row["reason"] = "awaiting_evidence"
        return False
    if pending_reason is not None:
        # 升级待验收的包不进入依赖求解的就绪子集。
        row["status"] = "pending"
        row["reason"] = pending_reason
        return False
    row["status"] = "pending"
    row["reason"] = "dependencies_not_run"
    return True


async def _check_package(
    ctx: Context,
    package: str,
    rank: dict[Any, int],
    client: httpx.AsyncClient,
    staging: Path,
    work: Path,
) -> tuple[dict[str, Any], Path | None, bool]:
    """核对单个受维护包的发行源制品、证据、升级与候选状态。"""
    row = _new_row(ctx, package)
    meta, path, links, status, reason = await _select_candidate(
        ctx, row, package, rank, client, staging
    )
    if reason is not None:
        return _result(row, status, reason)
    assert meta is not None and path is not None
    row.update(
        version=meta.version,
        filename=path.name,
        sha256=meta.sha256,
        requiresCore=list(meta.requires_core),
    )
    has_evidence = row["evidence"] == "matched"
    pending_reason: str | None = None
    if package not in ctx.selection.libraries:
        terminal, upgrade_pending = await _settle_upgrade(
            ctx,
            row,
            package,
            client,
            links,
            meta,
            path,
            rank,
            work,
            has_evidence=has_evidence,
        )
        if terminal:
            return row, path, False
        pending_reason = upgrade_pending
    return (
        row,
        path,
        _finalize_row(row, has_evidence=has_evidence, pending_reason=pending_reason),
    )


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
        for package in ctx.selection.packages:
            try:
                row, path, is_ready = await _check_package(
                    ctx, package, rank, client, staging, work
                )
            except httpx.HTTPStatusError as error:
                row, path, is_ready = _result(
                    _new_row(ctx, package), "failed", "download_failed"
                )
                row["httpStatus"] = error.response.status_code
            rows[package] = row
            if path is not None:
                selected[package] = path
            if is_ready:
                ready.add(package)
    return rows, selected, ready


def _declared_dependencies(path: Path) -> set[str] | None:
    """读取 wheel 的 METADATA 中当前环境生效的非 auto-mas-core 依赖名；损坏返回 None。"""
    metadata = read_wheel_metadata(path)
    if metadata is None:
        return None
    return {
        canonicalize_name(requirement.name)
        for requirement in active_requirements(metadata)
        if canonicalize_name(requirement.name) != "auto-mas-core"
    }


async def _explained_by_missing_packages(
    ctx: Context, selected: dict[str, Path], ready: set[str], work: Path
) -> tuple[list[str], str | None]:
    """返回已就绪 wheel 声明的、属于受维护清单但未就绪且不在宿主锁定依赖中的包名。

    只有维护清单内未就绪的包（缺席配套包/共享库）才算子集缺依赖；普通 PyPI
    第三方依赖不会把真实宿主冲突降级为待验收。宿主锁定依赖读取失败时返回
    (空缺失, 失败原因)，由调用方在报告中保留，不把工具故障静默当作「无缺席依赖」。
    """
    host_names, lock_error = await host_dependency_names(ctx, work)
    if host_names is None:
        return [], lock_error
    unavailable = {
        canonicalize_name(name)
        for name in ctx.selection.inventory_packages
        if name not in ready
    }
    missing: set[str] = set()
    for package in ready:
        declared = _declared_dependencies(selected[package])
        if declared is None:
            continue
        missing.update(
            name
            for name in declared
            if name in unavailable and name not in host_names and name != package
        )
    return sorted(missing), None


def _apply_resolution(
    rows: dict[str, dict[str, Any]],
    selected: dict[str, Path],
    ready: set[str],
    resolution: dict[str, Any],
) -> None:
    """按求解结果结算已就绪的子集；不覆盖已失败或已有待验收原因的包。"""
    status = resolution["status"]
    for package, row in rows.items():
        if package not in selected or package not in ready:
            continue
        if status == "passed":
            row["dependencies"] = "passed"
            row["status"] = "passed"
            row["reason"] = None
        elif status == "dependency_unresolved":
            row["dependencies"] = "failed"
            row["status"] = "failed"
            row["reason"] = "dependency_unresolved"
        elif (
            status == "skipped"
            and resolution.get("reason") == "subset_dependency_unresolved"
        ):
            row["dependencies"] = "pending"
            row["status"] = "pending"
            row["reason"] = "subset_dependency_unresolved"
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
    try:
        download_dir.mkdir(parents=True, exist_ok=True)
        for path in accepted:
            shutil.copyfile(path, download_dir / path.name)
    except OSError as error:
        raise ToolError(f"无法写入验收制品目录 {download_dir}：{error}") from error


def _markdown(report: dict[str, Any]) -> str:
    """将验收报告渲染成逐包支持表行，待验收包保留已查到的版本与摘要。"""
    lines = [
        "| 宿主提交 | 平台 | 实际 SDK | 插件名 | wheel 版本 | SHA-256 | 证据 | 升级 | 结果与原因 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in report["packages"]:
        name = row["pluginId"] or row["packageName"]
        result = row["status"]
        if row["reason"]:
            result = f"{result} / {row['reason']}"
        for failure in row.get("downloadFailures", ()):
            status = f" HTTP {failure['httpStatus']}" if "httpStatus" in failure else ""
            result += f"；{failure['source']} 下载失败{status}"
        lines.append(
            "| "
            + " | ".join(
                [
                    f"`{str(report['hostSha'])[:10]}`",
                    report["platform"],
                    report["sdk"],
                    name,
                    row["version"] or "-",
                    row["sha256"] or "-",
                    row["evidence"],
                    row["upgrade"],
                    result,
                ]
            )
            + " |"
        )
    if report.get("skippedReports"):
        lines.append("")
        lines.append("未采用报告：")
        for item in report["skippedReports"]:
            lines.append(f"- {item['file']}：{item['reason']}")
    return "\n".join(lines) + "\n"


_ABSENT = {
    "not_published",
    "no_platform_wheel",
    "evidence_artifact_not_published",
    "upgrade_baseline_unavailable",
}
_DOWNLOAD = {"download_failed", "baseline_download_failed"}
_RETRY = (
    _ABSENT
    | _DOWNLOAD
    | {"query_failed", "upgrade_dependency_missing", "upgrade_source_unavailable"}
)


async def verify(ctx: Context) -> dict[str, Any]:
    """执行一次配套验收并返回机器可读报告。"""
    rank = {tag: index for index, tag in enumerate(sys_tags())}
    with tempfile.TemporaryDirectory(prefix="auto-mas-acceptance-") as temporary:
        # 一份验收报告只引用一个源。换源时隔离暂存目录，避免串用不同轮的制品。
        sources = source_candidates() if ctx.automatic_source else [ctx.source]
        partial = None
        missing_packages: set[str] = set()
        download_failures: dict[str, list[dict[str, Any]]] = {}
        for index, source in enumerate(sources):
            ctx = replace(ctx, source=source)
            work = Path(temporary) / str(index)
            work.mkdir()
            rows, selected, ready = await _collect(ctx, rank, work)
            unavailable = any(row["reason"] in _RETRY for row in rows.values())
            definitive = any(
                row["reason"] == "yanked"
                or (row["status"] == "failed" and row["reason"] not in _RETRY)
                for row in rows.values()
            )
            for package, row in rows.items():
                if row["reason"] in _ABSENT:
                    missing_packages.add(package)
                if row["reason"] in _DOWNLOAD:
                    failure = {"source": source, "reason": row["reason"]}
                    if "httpStatus" in row:
                        failure["httpStatus"] = row["httpStatus"]
                    download_failures.setdefault(package, []).append(failure)
            if unavailable and not definitive:
                # 非严格验收允许交付已就绪的子集。仅缺包时保留整轮结果，不拼接不同来源。
                if (
                    not ctx.strict
                    and ready
                    and all(row["status"] != "failed" for row in rows.values())
                    and (partial is None or len(ready) > len(partial[-1]))
                ):
                    partial = ctx, work, rows, selected, ready
                if index + 1 < len(sources):
                    continue
                if partial is not None:
                    ctx, work, rows, selected, ready = partial
                # 下载遇阻且其他索引尚未同步时，按待验收结算。严格模式仍要求全部通过。
                for package in missing_packages & download_failures.keys():
                    row = rows[package]
                    if row["reason"] in _ABSENT | _DOWNLOAD:
                        row.update(
                            status="pending",
                            reason="download_failed",
                            downloadFailures=download_failures[package],
                        )
            full_ready = (
                ctx.selection.full_batch and len(ready) == len(rows) and bool(rows)
            )
            if ready:
                wheels = [(package, selected[package]) for package in sorted(ready)]
                resolution = await resolve_batch(ctx, wheels, work)
                # 先按原始求解结果换源，耗尽后再判断是否由未选中的配套包引起。
                if (
                    not definitive
                    and index + 1 < len(sources)
                    and resolution.get("reason")
                    in {"index_versions", "source_unavailable"}
                ):
                    continue
                if resolution["status"] == "dependency_unresolved" and not full_ready:
                    missing, lock_error = await _explained_by_missing_packages(
                        ctx, selected, ready, work
                    )
                    if missing:
                        resolution = {
                            "status": "skipped",
                            "reason": "subset_dependency_unresolved",
                            "missingDependencies": missing,
                        }
                    elif lock_error is not None:
                        # 宿主锁定依赖读不出时保留工具故障原因，不静默归为缺席依赖。
                        resolution = dict(resolution, attributionError=lock_error)
            elif any(row["status"] == "failed" for row in rows.values()):
                resolution = {"status": "skipped", "reason": "existing_failures"}
            else:
                resolution = {"status": "skipped", "reason": "incomplete_batch"}
            break
        _apply_resolution(rows, selected, ready, resolution)
        summary = {
            status: sum(1 for row in rows.values() if row["status"] == status)
            for status in ("passed", "pending", "failed")
        }
        tool_errors = sum(
            1
            for row in rows.values()
            if row["status"] == "pending" and row["reason"] == "upgrade_tool_error"
        ) + (1 if resolution["status"] == "tool_error" else 0)
        complete = (
            summary["pending"] == 0
            and summary["failed"] == 0
            and resolution["status"] == "passed"
        )
        report = {
            "schema": 2,
            "stage": ctx.stage,
            "hostSha": ctx.host_sha,
            "sdk": str(ctx.sdk),
            "platform": ctx.platform_tag,
            "source": ctx.source,
            "strict": ctx.strict,
            "complete": complete,
            "selected": ctx.selection.packages,
            "fullBatch": ctx.selection.full_batch,
            "resolution": resolution,
            "summary": dict(summary, toolErrors=tool_errors),
            "skippedReports": ctx.skipped_reports,
            "packages": [rows[package] for package in ctx.selection.packages],
        }
        # 先落报告与支持表再交付制品：写不出时不留下看似被验收通过的下载。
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
        if ctx.markdown_path is not None:
            try:
                ctx.markdown_path.write_text(_markdown(report), encoding="utf-8")
            except OSError as error:
                raise ToolError(
                    f"无法写入支持表 {ctx.markdown_path}：{error}"
                ) from error
        _commit_downloads(ctx.download_dir, rows, selected)
    return report
