"""升级实测与整批依赖求解：复用宿主锁定元数据与 uv 工具链。"""

from __future__ import annotations

import os
import platform
import sys
from pathlib import Path
from typing import Any

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from app.plugin.errors import PluginError
from app.plugin.types import CORE_DISTRIBUTION_NAME
from app.plugin.uv import precheck
from app.utils import ProcessRunner
from plugin_acceptance.inputs import Context, ToolError, filename_safe, tag_rank
from plugin_acceptance.source import SimpleWheelLink, download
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
    from email.parser import Parser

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
) -> tuple[str, str | None]:
    """在目标目录安装单个 wheel 并回读版本；返回 (状态, 原因)。"""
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
    except ToolError as error:
        return "tool_error", str(error)
    if result.returncode != 0:
        return "failed", "upgrade_failed"
    installed = _installed_metadata(site, package)
    if len(installed) != 1:
        return "failed", "upgrade_failed"
    try:
        if Version(str(installed[0]["Version"])) != expected_version:
            return "failed", "upgrade_failed"
    except InvalidVersion:
        return "failed", "upgrade_failed"
    return "passed", None


async def _import_smoke(
    site: Path, host_root: Path, import_name: str
) -> tuple[str, str | None]:
    """在隔离进程中导入插件顶层模块；返回 (passed|tool_error|failed, 原因)。"""
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("AUTO_MAS_")
    }
    env["PYTHONPATH"] = os.pathsep.join(
        [str(site), str(host_root / "plugins/auto_mas_core/src")]
    )
    try:
        result = await ProcessRunner.run_process(
            sys.executable,
            "-c",
            f"import {import_name}",
            timeout=60,
            cwd=host_root,
            env=env,
        )
    except Exception as error:
        return "tool_error", f"导入冒烟无法执行：{type(error).__name__}: {error}"[:200]
    if result.returncode != 0:
        return "failed", "upgrade_import_failed"
    return "passed", None


def _import_name(site: Path, package: str) -> str:
    """从已安装 dist-info 的 top_level 或 RECORD 读取插件顶层模块名。"""
    preferred = package.replace("-", "_")
    for dist in site.glob("*.dist-info"):
        top_level = dist / "top_level.txt"
        if top_level.is_file():
            names = [
                line.strip()
                for line in top_level.read_text(
                    encoding="utf-8", errors="ignore"
                ).splitlines()
                if line.strip()
            ]
            if len(names) == 1:
                return names[0]
            if preferred in names:
                return preferred
            for item in names:
                if (site / item / "__init__.py").is_file():
                    return item
        record = dist / "RECORD"
        if not record.is_file():
            continue
        tops: set[str] = set()
        for line in record.read_text(encoding="utf-8", errors="ignore").splitlines():
            if "," not in line:
                continue
            name = line.split(",", 1)[0]
            if "/" in name and not name.startswith(("..", "_")):
                tops.add(name.split("/", 1)[0])
        modules = sorted(
            (item[:-3] if item.endswith(".py") else item)
            for item in tops
            if item.endswith(".py") or (site / item / "__init__.py").is_file()
        )
        if not modules:
            continue
        for candidate in (preferred, *modules):
            if candidate in modules:
                return candidate
        return modules[0]
    return preferred


def _baseline_choices(
    links: list[SimpleWheelLink],
    candidate_version: Version,
    rank: dict[Any, int],
) -> list[Version]:
    """自动基线：比候选旧、未撤回且有当前平台兼容 wheel 的版本。"""
    versions = {
        link.version
        for link in links
        if link.version < candidate_version
        and not link.yanked
        and tag_rank(link.tags, rank) is not None
    }
    return sorted(versions, reverse=True)


async def check_upgrade(
    client: Any,
    *,
    package: str,
    expected_id: str | None,
    baseline: Version | None,
    links: list[SimpleWheelLink],
    candidate: WheelMetadata,
    candidate_path: Path,
    rank: dict[Any, int],
    work: Path,
    host_root: Path | None = None,
) -> tuple[str, str | None, dict[str, Any]]:
    """返回 (passed|pending|failed|tool_error, 原因, 补充字段)。

    允许显式基线指向已撤回版本以验证撤包替代；未显式给出时自动选旧版本，
    候选为首版时记 not_applicable/new_package 而不阻塞严格模式。
    """
    extra: dict[str, Any] = {}
    yanked_baseline = False
    if baseline is None:
        choices = _baseline_choices(links, Version(candidate.version), rank)
        has_any_history = any(
            link.version < Version(candidate.version)
            and tag_rank(link.tags, rank) is not None
            for link in links
        )
        if not choices:
            if not has_any_history:
                return "not_applicable", "new_package", extra
            # 有旧版本但全部都撤回或没有兼容平台 wheel，不用撤回版本冒充已装基线。
            return "pending", "upgrade_baseline_unavailable", extra
    if baseline is not None:
        baseline_links = [
            link
            for link in links
            if link.version == baseline and tag_rank(link.tags, rank) is not None
        ]
        if not baseline_links:
            return "pending", "upgrade_baseline_unavailable", extra
        baseline_link = min(
            baseline_links,
            key=lambda item: (
                1 if item.yanked else 0,
                tag_rank(item.tags, rank),
                item.filename,
            ),
        )
        yanked_baseline = baseline_link.yanked
    else:
        choices = _baseline_choices(links, Version(candidate.version), rank)
        if not choices:
            return "pending", "upgrade_baseline_unavailable", extra
        chosen_version = choices[0]
        baseline_link = min(
            (
                link
                for link in links
                if link.version == chosen_version
                and tag_rank(link.tags, rank) is not None
            ),
            key=lambda item: (tag_rank(item.tags, rank), item.filename),
        )
        baseline = chosen_version
        extra["baseline"] = str(chosen_version)
    extra["baselineYanked"] = yanked_baseline
    if not filename_safe(baseline_link.filename):
        return "failed", "baseline_integrity_failed", extra
    downloaded = await download(client, baseline_link, work / "baselines")
    if downloaded is None:
        return "failed", "baseline_download_failed", extra
    baseline_path, digest = downloaded
    if baseline_link.sha256 is not None and baseline_link.sha256 != digest:
        return "failed", "baseline_integrity_failed", extra
    try:
        baseline_meta = inspect_wheel(baseline_path)
    except PluginMetadataError:
        return "failed", "baseline_integrity_failed", extra
    if expected_id is not None and baseline_meta.plugin_id != expected_id:
        return "pending", "upgrade_baseline_identity_unconfirmed", extra
    if Version(candidate.version) <= Version(baseline_meta.version):
        return "failed", "upgrade_not_newer", extra
    site = work / "upgrade-sites" / package
    status, reason = await _install_into(
        baseline_path, site, package, Version(baseline_meta.version)
    )
    if status == "tool_error":
        return "tool_error", reason, extra
    if status != "passed":
        return "failed", reason, extra
    status, reason = await _install_into(
        candidate_path, site, package, Version(candidate.version)
    )
    if status == "tool_error":
        return "tool_error", reason, extra
    if status != "passed":
        return "failed", reason, extra
    installed = _installed_metadata(site, package)
    if len(installed) != 1 or _metadata_core(installed[0]) != tuple(
        sorted(candidate.requires_core)
    ):
        return "failed", "upgrade_failed", extra
    if host_root is not None:
        module = _import_name(site, package)
        smoke_status, smoke_reason = await _import_smoke(site, host_root, module)
        if smoke_status == "tool_error":
            return "tool_error", smoke_reason, extra
        if smoke_status == "failed":
            return "failed", smoke_reason, extra
    return "passed", None, extra


async def resolve_batch(
    ctx: Context, wheels: list[tuple[str, Path]], work: Path
) -> dict[str, Any]:
    """用宿主锁定依赖元数据与合成 SDK wheel 求解；区分无解与工具故障。"""
    try:
        project = (ctx.host_root / "pyproject.toml").read_text(encoding="utf-8")
        lockfile = (ctx.host_root / "uv.lock").read_text(encoding="utf-8")
        python_version = platform.python_version()
        dependencies = await precheck.locked_dependencies(
            project=project, lockfile=lockfile, python_version=python_version
        )
        host_metadata = precheck.locked_host_metadata(
            lockfile, dependencies=dependencies
        )
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        PluginError,
        TimeoutError,
    ) as error:
        return {
            "status": "tool_error",
            "reason": f"无法读取宿主锁定依赖：{error}"[:500],
        }
    solve = work / "solve"
    links = solve / "links"
    try:
        links.mkdir(parents=True, exist_ok=True)
        precheck.write_core_metadata(links, str(ctx.sdk), dependencies)
        for name, (version, raw_meta) in sorted(host_metadata.items()):
            canon = canonicalize_name(name)
            if canon == canonicalize_name(CORE_DISTRIBUTION_NAME):
                continue
            if any(
                canonicalize_name(existing.name.split("-", 1)[0]) == canon
                for existing in links.glob("*.whl")
            ):
                continue
            try:
                precheck.write_raw_metadata_wheel(links, canon, version, raw_meta)
            except (OSError, InvalidVersion) as error:
                return {
                    "status": "tool_error",
                    "reason": f"无法写入宿主锁定依赖元数据 {name}：{error}"[:500],
                }
        constraints = solve / "constraints.txt"
        constraints.write_text("\n".join(dependencies) + "\n", encoding="utf-8")
        requirements = solve / "requirements.in"
        requirements.write_text(
            "\n".join(f"{package} @ {path.as_uri()}" for package, path in wheels)
            + "\n",
            encoding="utf-8",
        )
    except (OSError, ValueError) as error:
        return {"status": "tool_error", "reason": f"无法生成求解输入：{error}"[:500]}
    output = solve / "resolved.txt"
    args = [
        "pip",
        "compile",
        str(requirements),
        "--python",
        sys.executable,
        "--python-version",
        ".".join(python_version.split(".")[:2]),
        "--only-binary",
        ":all:",
        "--find-links",
        str(links),
        "--index-url",
        ctx.source,
        "--constraint",
        str(constraints),
        "--prerelease",
        "allow",
        "--no-header",
        "--no-annotate",
        "--output-file",
        str(output),
    ]
    env = {**os.environ, "UV_CACHE_DIR": str(work / "uv-cache")}
    try:
        result = await run_uv(args, timeout=300, env=env)
    except ToolError as error:
        return {"status": "tool_error", "reason": str(error)[:500]}
    if result.returncode == 0:
        return {"status": "passed"}
    detail = f"{result.stderr}\n{result.stdout}".strip()
    if result.returncode == 1 and "No solution found" in detail:
        return {"status": "dependency_unresolved"}
    return {"status": "tool_error", "reason": detail[-500:]}
