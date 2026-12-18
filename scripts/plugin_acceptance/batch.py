"""升级实测与整批依赖求解：复用宿主锁定元数据与 uv 工具链。"""

from __future__ import annotations

import json
import keyword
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


def _valid_module_name(name: str) -> bool:
    """只允许单个合法标识符作为导入名，避免把元数据拼进 Python 代码。"""
    return name.isidentifier() and not keyword.iskeyword(name)


async def _import_smoke(
    site: Path, host_root: Path, import_name: str
) -> tuple[str, str | None]:
    """在隔离进程中导入插件顶层模块；返回 (passed|tool_error|failed, 原因)。"""
    if not _valid_module_name(import_name):
        return "failed", "upgrade_import_failed"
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
            "import importlib, sys; importlib.import_module(sys.argv[1])",
            import_name,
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
    """从属于该发行包的 dist-info 读取顶层模块名，避免选中依赖包。"""
    from email.parser import Parser

    preferred = package.replace("-", "_")
    canonical = canonicalize_name(package)
    for dist in site.glob("*.dist-info"):
        metadata_path = dist / "METADATA"
        if not metadata_path.is_file():
            continue
        try:
            metadata = Parser().parsestr(metadata_path.read_text(encoding="utf-8"))
        except OSError:
            continue
        if canonicalize_name(metadata.get("Name", "")) != canonical:
            continue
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


async def _host_lock(ctx: Context, work: Path) -> tuple[list[str] | None, str | None]:
    """读取宿主锁定依赖；宿主目录缺少锁文件时返回空列表（独立验收夹具）。"""
    project_file = ctx.host_root / "pyproject.toml"
    lock_file = ctx.host_root / "uv.lock"
    if not project_file.is_file() or not lock_file.is_file():
        return [], None
    cache = work / "host-lock.json"
    if cache.is_file():
        try:
            cached = json.loads(cache.read_text(encoding="utf-8"))
            if isinstance(cached, list):
                return [str(item) for item in cached], None
        except (OSError, ValueError):
            pass
    try:
        project = project_file.read_text(encoding="utf-8")
        lockfile = lock_file.read_text(encoding="utf-8")
        dependencies = await precheck.locked_dependencies(
            project=project,
            lockfile=lockfile,
            python_version=platform.python_version(),
        )
        work.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(dependencies), encoding="utf-8")
        return dependencies, None
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        PluginError,
        TimeoutError,
    ) as error:
        return None, f"无法读取宿主锁定依赖：{error}"[:500]


async def prepare_solve_links(
    ctx: Context, work: Path
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """准备合成 SDK core wheel、宿主锁定依赖元数据与约束文件。

    成功返回 (环境信息, None)，失败返回 (None, tool_error 结果)。
    """
    dependencies, error = await _host_lock(ctx, work)
    if error is not None or dependencies is None:
        return None, {"status": "tool_error", "reason": error}
    solve = work / "solve-env"
    links = solve / "links"
    try:
        links.mkdir(parents=True, exist_ok=True)
        precheck.write_core_metadata(links, str(ctx.sdk), dependencies)
        lock_file = ctx.host_root / "uv.lock"
        host_metadata = (
            precheck.locked_host_metadata(
                lock_file.read_text(encoding="utf-8"), dependencies=dependencies
            )
            if lock_file.is_file()
            else {}
        )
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
            except (OSError, InvalidVersion) as write_error:
                return None, {
                    "status": "tool_error",
                    "reason": f"无法写入宿主锁定依赖元数据 {name}：{write_error}"[:500],
                }
        constraints = solve / "constraints.txt"
        constraints.write_text(
            "".join(f"{item}\n" for item in dependencies), encoding="utf-8"
        )
    except (OSError, ValueError, KeyError, TypeError) as error:
        return None, {
            "status": "tool_error",
            "reason": f"无法生成求解输入：{error}"[:500],
        }
    return {
        "links": links,
        "constraints": constraints,
        "dependencies": dependencies,
        "python_version": platform.python_version(),
    }, None


def _ensure_compatible_core(
    ctx: Context, environment: dict[str, Any], requires_core: tuple[str, ...]
) -> None:
    """为旧基线精确锁定的历史 SDK 版本补充合成 core wheel，供升级环境求解。"""
    links: Path = environment["links"]
    for raw in requires_core:
        try:
            requirement = Requirement(raw)
        except ValueError:
            continue
        specifiers = list(requirement.specifier)
        if len(specifiers) != 1 or specifiers[0].operator != "==":
            continue
        version = specifiers[0].version
        try:
            if Version(version) == Version(str(ctx.sdk)):
                continue
        except InvalidVersion:
            continue
        target = links / (
            f"{CORE_DISTRIBUTION_NAME.replace('-', '_')}-{version}-py3-none-any.whl"
        )
        if target.exists():
            continue
        try:
            precheck.write_core_metadata(links, version, environment["dependencies"])
        except (OSError, ValueError):
            continue


async def _install_into(
    ctx: Context,
    environment: dict[str, Any],
    *,
    site: Path,
    package: str,
    wheel: Path,
    expected_version: Version,
    work: Path,
    upgrade: bool = False,
) -> tuple[str, str | None]:
    """在目标目录带依赖求解安装 wheel 并回读版本；返回 (状态, 原因)。"""
    args = [
        "pip",
        "install",
        "--target",
        str(site),
        "--python",
        sys.executable,
        "--find-links",
        str(environment["links"]),
        "--index-url",
        ctx.source,
        "--constraint",
        str(environment["constraints"]),
        "--only-binary",
        ":all:",
        "--prerelease",
        "allow",
    ]
    if upgrade:
        args.append("--upgrade")
    args.append(str(wheel))
    try:
        result = await run_uv(
            args,
            timeout=300,
            env={**os.environ, "UV_CACHE_DIR": str(work / "uv-cache")},
        )
    except ToolError as error:
        return "tool_error", str(error)[:300]
    if result.returncode != 0:
        detail = f"{result.stderr}\n{result.stdout}".strip()
        if result.returncode == 1 and "No solution found" in detail:
            return "failed", "dependency_unresolved"
        return "tool_error", detail[-300:]
    installed = _installed_metadata(site, package)
    if len(installed) != 1:
        return "failed", "upgrade_failed"
    try:
        if Version(str(installed[0]["Version"])) != expected_version:
            return "failed", "upgrade_failed"
    except InvalidVersion:
        return "failed", "upgrade_failed"
    return "passed", None


def _resolve_baseline(
    links: list[SimpleWheelLink],
    candidate_version: Version,
    baseline: Version | None,
    rank: dict[Any, int],
) -> tuple[str | None, SimpleWheelLink | None, bool]:
    """确定基线 wheel；返回 (原因, 链接, 是否撤回)。"""
    if baseline is not None:
        candidates = [
            link
            for link in links
            if link.version == baseline and tag_rank(link.tags, rank) is not None
        ]
        if not candidates:
            return "upgrade_baseline_unavailable", None, False
        link = min(
            candidates,
            key=lambda item: (
                1 if item.yanked else 0,
                tag_rank(item.tags, rank),
                item.filename,
            ),
        )
        return None, link, link.yanked
    history = [
        link
        for link in links
        if link.version < candidate_version and tag_rank(link.tags, rank) is not None
    ]
    active = [link for link in history if not link.yanked]
    if not active:
        return (
            "upgrade_baseline_unavailable" if history else "new_package",
            None,
            False,
        )
    newest = max(link.version for link in active)
    link = min(
        (item for item in active if item.version == newest),
        key=lambda item: (tag_rank(item.tags, rank), item.filename),
    )
    return None, link, False


async def _load_baseline(
    client: Any,
    baseline_link: SimpleWheelLink,
    *,
    expected_id: str | None,
    candidate_version: Version,
    work: Path,
) -> tuple[str, str | None, WheelMetadata | None, Path | None]:
    """下载并核验基线 wheel；返回 (状态, 原因, 元数据, 路径)。"""
    if not filename_safe(baseline_link.filename):
        return "failed", "baseline_integrity_failed", None, None
    downloaded = await download(client, baseline_link, work / "baselines")
    if downloaded is None:
        return "failed", "baseline_download_failed", None, None
    baseline_path, digest = downloaded
    if baseline_link.sha256 is not None and baseline_link.sha256 != digest:
        return "failed", "baseline_integrity_failed", None, None
    try:
        baseline_meta = inspect_wheel(baseline_path)
    except PluginMetadataError:
        return "failed", "baseline_integrity_failed", None, None
    if expected_id is not None and baseline_meta.plugin_id != expected_id:
        return "pending", "upgrade_baseline_identity_unconfirmed", None, None
    if candidate_version <= Version(baseline_meta.version):
        return "failed", "upgrade_not_newer", None, None
    return "passed", None, baseline_meta, baseline_path


async def _install_upgrade(
    ctx: Context,
    *,
    site: Path,
    package: str,
    baseline_meta: WheelMetadata,
    baseline_path: Path,
    candidate: WheelMetadata,
    candidate_path: Path,
    work: Path,
) -> tuple[str, str | None]:
    """在带宿主锁定约束的环境中先装基线再升级候选，并回读版本与核心依赖。"""
    environment, error = await prepare_solve_links(ctx, work)
    if error is not None or environment is None:
        return "tool_error", str((error or {}).get("reason"))[:300]
    _ensure_compatible_core(ctx, environment, baseline_meta.requires_core)
    _ensure_compatible_core(ctx, environment, candidate.requires_core)
    status, failure = await _install_into(
        ctx,
        environment,
        site=site,
        package=package,
        wheel=baseline_path,
        expected_version=Version(baseline_meta.version),
        work=work,
    )
    if status != "passed":
        return status, failure
    status, failure = await _install_into(
        ctx,
        environment,
        site=site,
        package=package,
        wheel=candidate_path,
        expected_version=Version(candidate.version),
        work=work,
        upgrade=True,
    )
    if status != "passed":
        return status, failure
    installed = _installed_metadata(site, package)
    if len(installed) != 1 or _metadata_core(installed[0]) != tuple(
        sorted(candidate.requires_core)
    ):
        return "failed", "upgrade_failed"
    return "passed", None


async def _resolve_and_load_baseline(
    client: Any,
    links: list[SimpleWheelLink],
    rank: dict[Any, int],
    *,
    candidate_version: Version,
    baseline: Version | None,
    expected_id: str | None,
    work: Path,
) -> tuple[str, str | None, dict[str, Any], WheelMetadata | None, Path | None]:
    """确定基线版本并下载核验；返回 (状态, 原因, 补充字段, 元数据, 路径)。"""
    extra: dict[str, Any] = {}
    reason, baseline_link, yanked_baseline = _resolve_baseline(
        links, candidate_version, baseline, rank
    )
    if reason == "new_package":
        return "not_applicable", "new_package", extra, None, None
    if reason is not None or baseline_link is None:
        return "pending", "upgrade_baseline_unavailable", extra, None, None
    extra["baseline"] = str(baseline_link.version) if baseline is None else None
    extra["baselineYanked"] = yanked_baseline
    status, reason, baseline_meta, baseline_path = await _load_baseline(
        client,
        baseline_link,
        expected_id=expected_id,
        candidate_version=candidate_version,
        work=work,
    )
    if status != "passed":
        return status, reason, extra, None, None
    return "passed", None, extra, baseline_meta, baseline_path


async def _upgrade_after_baseline(
    ctx: Context,
    *,
    site: Path,
    package: str,
    baseline_meta: WheelMetadata,
    baseline_path: Path,
    candidate: WheelMetadata,
    candidate_path: Path,
    work: Path,
    run_import_smoke: bool,
) -> tuple[str, str | None]:
    """基线就绪后安装升级候选、回读核验，并按需做隔离导入冒烟。"""
    status, failure = await _install_upgrade(
        ctx,
        site=site,
        package=package,
        baseline_meta=baseline_meta,
        baseline_path=baseline_path,
        candidate=candidate,
        candidate_path=candidate_path,
        work=work,
    )
    if status != "passed":
        return status, failure
    if run_import_smoke:
        module = _import_name(site, package)
        smoke_status, smoke_reason = await _import_smoke(site, ctx.host_root, module)
        if smoke_status != "passed":
            return smoke_status, smoke_reason
    return "passed", None


async def check_upgrade(
    client: Any,
    ctx: Context,
    *,
    package: str,
    expected_id: str | None,
    baseline: Version | None,
    links: list[SimpleWheelLink],
    candidate: WheelMetadata,
    candidate_path: Path,
    rank: dict[Any, int],
    work: Path,
    run_import_smoke: bool = False,
) -> tuple[str, str | None, dict[str, Any]]:
    """返回 (passed|pending|failed|tool_error, 原因, 补充字段)。

    允许显式基线指向已撤回版本以验证撤包替代；未显式给出时自动选未撤回的旧版本，
    候选为首版时记 not_applicable/new_package。升级在带依赖求解的环境中先装基线再升级。
    """
    (
        status,
        reason,
        extra,
        baseline_meta,
        baseline_path,
    ) = await _resolve_and_load_baseline(
        client,
        links,
        rank,
        candidate_version=Version(candidate.version),
        baseline=baseline,
        expected_id=expected_id,
        work=work,
    )
    if status != "passed" or baseline_meta is None or baseline_path is None:
        return status, reason, extra
    status, failure = await _upgrade_after_baseline(
        ctx,
        site=work / "upgrade-sites" / package,
        package=package,
        baseline_meta=baseline_meta,
        baseline_path=baseline_path,
        candidate=candidate,
        candidate_path=candidate_path,
        work=work,
        run_import_smoke=run_import_smoke,
    )
    return status, failure, extra


async def resolve_batch(
    ctx: Context, wheels: list[tuple[str, Path]], work: Path
) -> dict[str, Any]:
    """用宿主锁定依赖元数据与合成 SDK wheel 求解；区分无解与工具故障。"""
    environment, error = await prepare_solve_links(ctx, work)
    if error is not None or environment is None:
        return error or {"status": "tool_error", "reason": "无法生成求解输入"}
    solve = work / "solve"
    solve.mkdir(parents=True, exist_ok=True)
    requirements = solve / "requirements.in"
    requirements.write_text(
        "\n".join(f"{package} @ {path.as_uri()}" for package, path in wheels) + "\n",
        encoding="utf-8",
    )
    output = solve / "resolved.txt"
    python_version = environment["python_version"]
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
        str(environment["links"]),
        "--index-url",
        ctx.source,
        "--constraint",
        str(environment["constraints"]),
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
