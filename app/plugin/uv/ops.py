"""uv 工具链：查找、镜像、装卸包。

uv 安装由 Runtime 负责；后端只查找并用 ``ProcessRunner`` 调用。
成功镜像持久化到 ``Config.setting.uv.preferred_mirror``（UI 隐藏）。
升版预检见同包 ``precheck``。
"""

from __future__ import annotations

import importlib
import importlib.metadata as importlib_metadata
import json
import os
import shutil
import sys
import sysconfig
import tempfile
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from app.utils import ProcessRunner, get_logger
from app.utils.common.update_files import (
    native_path,
    remove_tree,
    replace_path,
    resolve_within,
)

from ..errors import PluginError, PluginPrecheckError
from ..package_indexes import DEFAULT_MIRRORS
from ..package_indexes import OFFICIAL_MIRROR as _OFFICIAL_MIRROR
from .environment import (
    active_plugin_discovery_mode,
    effective_core_version,
    in_managed_operation,
)

if TYPE_CHECKING:
    from app.models.config import PluginRecord

logger = get_logger("插件 uv")

# ── PyPI simple 镜像（顺序即优先级；官方 PyPI 跨境解析很慢，强制放最后兜底）──
_MIRRORS = list(DEFAULT_MIRRORS)


def ensure() -> str:
    """返回可用的 uv 路径；找不到则报错（不下载、不安装）。

    查找顺序：``AUTO_MAS_UV_EXE`` → ``runtime/tools/uv/<ver>/uv[.exe]`` → PATH。
    """
    env = (os.environ.get("AUTO_MAS_UV_EXE") or "").strip()
    if env and Path(env).is_file():
        return env

    tools = Path.cwd() / "runtime" / "tools" / "uv"
    if tools.is_dir():
        name = "uv.exe" if sys.platform == "win32" else "uv"
        found: list[tuple[Version, Path]] = []
        for child in tools.iterdir():
            if not child.is_dir():
                continue
            exe = child / name
            if exe.is_file():
                try:
                    version = Version(child.name)
                except InvalidVersion:
                    continue
                found.append((version, exe))
        if found:
            path = str(max(found, key=lambda item: item[0])[1])
            os.environ["AUTO_MAS_UV_EXE"] = path
            return path

    uv_path = shutil.which("uv")
    if not uv_path:
        raise PluginError(
            "未找到 uv：请通过 AUTO-MAS-Runtime 安装，或在系统 PATH 中提供 uv"
        )
    os.environ["AUTO_MAS_UV_EXE"] = uv_path
    return uv_path


def site_dir(*, activate: bool = True) -> Path:
    """定位插件安装目录；启动升级前仅访问文件，校验完成后才加入导入路径。"""
    from app.core.config import Config

    if active_plugin_discovery_mode() == "managed_venv":
        return Path(sysconfig.get_path("purelib"))
    path = Config.plugins_path / "pypi" / "site-packages"
    previous = path.with_suffix(".previous")
    native_site = native_path(path, force=True)
    if (
        not in_managed_operation()
        and not os.path.lexists(native_site)
        and os.path.lexists(native_path(previous, force=True))
    ):
        replace_path(previous, path)
    os.makedirs(native_site, exist_ok=True)
    if activate:
        text = str(resolve_within(path, "."))
        if text not in sys.path:
            sys.path.append(text)
    return path


def candidates() -> list[str]:
    """当前候选 ``--index-url``；已验证成功的镜像置顶且无重复。

    官方 PyPI 跨境解析可能耗时一分多钟，只作为所有镜像都失败后的最后兜底；
    即使旧配置把它记为 preferred_mirror，也不会再被优先尝试。
    """
    from app.core.config import Config

    preferred = Config.setting.uv.preferred_mirror or _MIRRORS[0]
    ordered = list(dict.fromkeys([preferred, *_MIRRORS]))
    official = _OFFICIAL_MIRROR.rstrip("/")
    ordered = [url for url in ordered if url.rstrip("/") != official]
    if any(url.rstrip("/") == official for url in _MIRRORS):
        ordered.append(_OFFICIAL_MIRROR)
    return ordered


async def mark_ok(mirror_url: str) -> None:
    """某镜像成功后置顶，并持久化到 ``Config.setting.uv.preferred_mirror``。"""
    needle = mirror_url.rstrip("/")
    if not any(url.rstrip("/") == needle for url in _MIRRORS):
        return

    from app.core.config import Config

    current = (Config.setting.uv.preferred_mirror or _MIRRORS[0]).rstrip("/")
    if current == needle:
        return

    Config.setting.uv.preferred_mirror = mirror_url
    await Config.setting.commit()


def _dependency_dependents(
    excluded: set[str],
    staged: Mapping[str, importlib_metadata.Distribution],
    records: Sequence[PluginRecord],
) -> set[str]:
    """隔离候选和通过发行包声明（含显式 extras）直接或间接依赖它的目标，无需导入插件。"""
    from .precheck import dependency_closure

    raw_requires: dict[str, Sequence[str]] = {
        name: list(dist.requires or ()) for name, dist in staged.items()
    }
    for record in records:
        name = canonicalize_name(record.info.package_name)
        if name not in raw_requires:
            raw_requires[name] = list(record.info.requires_dist)

    closures = {
        name: dependency_closure((name,), lambda dep: raw_requires.get(dep, ()))
        for name in raw_requires
    }
    affected = {name for name, deps in closures.items() if deps & excluded}
    return excluded | affected


def _replace_minimum_pins(
    targets: list[str], floors: Mapping[str, str | Version]
) -> list[str]:
    """把指定插件目标改写为 ``>=下限``（不许降级），其余原样保留。"""
    result = []
    for item in targets:
        if not Path(item).is_dir():
            name = canonicalize_name(Requirement(item).name)
            if name in floors:
                result.append(f"{name}>={floors[name]}")
                continue
        result.append(item)
    return result


def _minimum_failure(
    raised: Mapping[str, Version],
    current: Mapping[str, str],
    result,
    unavailable: bool,
) -> str:
    """抬到版本下限没装成时的原因：要的下限、现装版本，以及是索引里拿不到还是解不开。"""
    from .precheck import conflict_summary, incomplete_message

    if result.incomplete:
        return incomplete_message(result)
    wanted = "、".join(
        f"{name}>={minimum}" + (f"（当前 {current[name]}）" if name in current else "")
        for name, minimum in raised.items()
    )
    if unavailable:
        return f"索引里没有可装的 {wanted}"
    summary = conflict_summary(result)
    return f"没能装上 {wanted}" + (f"：涉及 {summary}" if summary else "")


def _registered_package_names(records: Iterable[PluginRecord]) -> list[str]:
    from app.plugin.types import CORE_PLUGIN_NAME

    return [
        record.info.package_name
        for record in records
        if record.info.package_name
        and record.info.plugin_name != CORE_PLUGIN_NAME
        and record.info.source != "local"
    ]


def _fingerprint_matches_excluding(
    saved: Mapping[str, object],
    current: Mapping[str, object],
    excluded_packages: Collection[str],
) -> bool:
    """判断两份环境指纹除指定损坏包外是否完全一致，避免单包 METADATA 损坏误触发整环境替换。"""
    excluded = {canonicalize_name(name) for name in excluded_packages}
    for key in ("core", "python", "platform", "host", "sources"):
        if saved.get(key) != current.get(key):
            return False
    saved_installed = saved.get("installed")
    current_installed = current.get("installed")
    if not isinstance(saved_installed, dict) or not isinstance(current_installed, dict):
        return False
    if {
        canonicalize_name(k): v
        for k, v in saved_installed.items()
        if canonicalize_name(k) not in excluded
    } != {canonicalize_name(k): v for k, v in current_installed.items()}:
        return False
    saved_plugins = saved.get("plugins")
    current_plugins = current.get("plugins")
    if not isinstance(saved_plugins, list) or not isinstance(current_plugins, list):
        return False

    def _keep(item: object) -> bool:
        if not isinstance(item, str) or Path(item).is_dir():
            return True
        try:
            return canonicalize_name(Requirement(item).name) not in excluded
        except ValueError:
            return True

    return [item for item in saved_plugins if _keep(item)] == current_plugins


async def install(
    package_spec: str,
    *,
    plugin_name: str,
    meta_id: UUID | None = None,
    dry_run: bool = False,
    has_shared_environment_readers: Callable[[], bool] | None = None,
    minimum: Version | None = None,
) -> bool:
    """联合安装到候选目录；可热加载时发布文件，否则保留候选并返回需重启。

    ``minimum``：存量配置要求的版本下限（``package_spec`` 已写成 ``>=下限``）；
    装不成时按下限说原因。
    """
    from packaging.requirements import Requirement

    from app.core import Config
    from app.models.schema import PluginInstallation
    from app.plugin.runtime.metadata import validate_install_metadata

    from . import environment
    from .precheck import (
        conflict_summary,
        host_constraints,
        host_dependencies,
        incomplete_message,
        plugin_targets,
        resolve_environment,
    )

    environment.ensure_writable()
    replacing = Requirement(package_spec).name
    replacing_canon = canonicalize_name(replacing)
    target = site_dir()
    all_records = list(Config.plugin_registry.values())
    existing_dists = environment.distributions(target)
    # 依赖的单向关系：目标的旧下游、以及当前已停在 UNLOADED/不兼容旧上游的插件，
    # 不得作为升级锁反向阻断本次安装/升级；仅原样保留其已装文件，交由启动门禁判定。
    preserved_old: set[str] = set()
    dependents = _dependency_dependents(
        {replacing_canon}, existing_dists, all_records
    ) - {replacing_canon}
    preserved_old |= dependents & set(existing_dists)
    for rec in all_records:
        pkg = canonicalize_name(rec.info.package_name) if rec.info.package_name else ""
        if (
            not pkg
            or pkg == replacing_canon
            or rec.info.source == "local"
            or pkg not in existing_dists
        ):
            continue
        if rec.info.state == "unloaded" and rec._plugin_cls is None:
            # 仅跳过已被拒绝挂载（带 last_error）的旧插件；首次装完尚未加载的健康插件照常保留约束。
            if rec.info.last_error:
                preserved_old.add(pkg)
    pinned = [
        item
        for item in plugin_targets(all_records, replacing=replacing)
        if Path(item).is_dir()
        or canonicalize_name(Requirement(item).name) not in preserved_old
    ]
    targets = [*pinned, package_spec]
    sources = {
        str(project.resolve()): project.read_text(encoding="utf-8")
        for item in targets
        if (project := Path(item) / "pyproject.toml").is_file()
    }
    host_deps = host_dependencies()
    pins = host_constraints()
    core_version = effective_core_version()
    with tempfile.TemporaryDirectory(
        prefix=".install-", dir=target.parent, ignore_cleanup_errors=True
    ) as temporary:
        prepared = Path(temporary) / "site-packages"
        result = await resolve_environment(
            targets=targets,
            core_version=core_version,
            dependencies=host_deps,
            constraints=pins,
            destination=None if dry_run else prepared,
            partial=True,
        )
        if not result.ok:
            payload = {
                "outcome": "query_incomplete" if result.incomplete else "unsolvable",
                "stage": "candidate.solve",
                "detail": result.detail,
                "conflicts": list(result.conflicts),
            }
            if result.incomplete:
                raise PluginPrecheckError(
                    incomplete_message(result),
                    payload=payload,
                )
            if minimum is not None:
                raise PluginError(
                    _minimum_failure(
                        {canonicalize_name(replacing): minimum},
                        {
                            name: dist.version
                            for name, dist in environment.distributions(target).items()
                        },
                        result,
                        False,
                    ),
                    payload=payload,
                )
            summary = conflict_summary(result)
            raise PluginError(
                "插件与共享环境的依赖无法共同满足"
                + (f"：涉及 {summary}" if summary else ""),
                payload=payload,
            )
        if dry_run:
            return False
        if any(
            not Path(path).is_file()
            or Path(path).read_text(encoding="utf-8") != declaration
            for path, declaration in sources.items()
        ):
            raise PluginError("本地插件声明在安装准备期间发生变化，请重新安装")
        installed, unreadable_staged = environment.scan_distributions(prepared)
        if unreadable_staged:
            raise PluginError(
                "候选环境存在元数据损坏或版本非法的发行包："
                + "、".join(sorted(unreadable_staged))
            )
        distribution = installed.get(canonicalize_name(replacing))
        if distribution is None:
            raise PluginError("候选环境缺少请求安装的插件")
        version = validate_install_metadata(
            distribution.metadata, package_name=replacing, plugin_name=plugin_name
        )
        environment.preserve_local_packages(target, prepared)
        to_preserve = {name for name in preserved_old if name not in installed}
        if to_preserve:
            environment.preserve_installed_packages(target, prepared, to_preserve)
        # 热发布或移入 .pending 前必须核验候选目录完整性：
        # 应保留的旧插件、目标新装包与求解产物缺一不可，绝不把损坏缺失误当成卸载。
        required_staged = {
            canonicalize_name(replacing),
            *(
                canonicalize_name(Requirement(item).name)
                for item in pinned
                if not Path(item).is_dir()
            ),
            *(canonicalize_name(pkg) for pkg in getattr(result, "resolved", ())),
        }
        expected_staged = {canonicalize_name(replacing): version}
        installed = environment.verify_staged_integrity(
            prepared,
            expected_versions=expected_staged,
            required_packages=required_staged,
        )
        # 求解期间宿主仍可启动 worker，在同步发布前才取读者状态。
        restart_required = bool(
            environment.changed_loaded_dependencies(
                prepared,
                replacing,
                shared_environment_in_use=(
                    has_shared_environment_readers is not None
                    and has_shared_environment_readers()
                ),
            )
        )
        existing_record = Config.plugin_registry.by_name(plugin_name)
        record = environment.InstallationRecord(
            progress=PluginInstallation(
                installationId=uuid4(),
                metaId=meta_id or uuid4(),
                packageName=replacing,
                pluginName=plugin_name,
                version=version,
                state="waiting_restart" if restart_required else "applying",
                message="插件依赖已准备，需要重启后端完成安装"
                if restart_required
                else None,
            ),
            core_version=effective_core_version(),
            host_constraints=pins,
            baseline={
                name: dist.version
                for name, dist in environment.distributions(target).items()
            },
            healthy_plugins=[
                record.info.plugin_name
                for record in Config.plugin_registry.values()
                if record._plugin_cls is not None
                and record.info.state in {"enabled", "disabled"}
            ],
            local_sources=sources,
            previous_record=existing_record.uid
            if existing_record is not None
            else None,
            staged_packages={name: dist.version for name, dist in installed.items()},
        )
        if restart_required:
            pending = target.with_suffix(".pending")
            remove_tree(pending, missing_ok=True)
            replace_path(prepared, pending)
            environment.write_installation(record)
            return True
        environment.write_installation(record)
        try:
            environment.publish_hot(
                prepared,
                replacing,
                required_packages=required_staged,
                expected_versions=expected_staged,
            )
        except BaseException:
            record.progress.state = "failed"
            record.progress.message = "插件文件发布未完成，已保留恢复材料，请重启后端"
            environment.write_installation(record)
            raise
        return False


def _below_minimum(
    records: list, existing: dict[str, str], minimums: Mapping[str, Version]
) -> dict[str, Version]:
    """已装版本低于下限的插件发行包：规范化包名 → 下限；只看给了下限的已装插件。"""
    raised = {}
    for record in records:
        minimum = minimums.get(record.info.plugin_name)
        if (
            minimum is None
            or record.info.source != "installed"
            or not record.info.package_name
        ):
            continue
        name = canonicalize_name(record.info.package_name)
        version = existing.get(name)
        if version is None:
            continue
        try:
            if Version(version) < minimum:
                raised[name] = minimum
        except InvalidVersion:
            continue
    return raised


async def _solve_minimums(
    targets: list[str],
    raised: Mapping[str, Version],
    pins: list[str],
    prepared: Path,
    installed_path: Path,
    current: Mapping[str, str],
    *,
    core_version: str,
    host_deps: Sequence[str] | None = None,
):
    """带上版本下限求解并装进候选目录；解不开或出错时返回 None，由调用方按原样启动。

    先只抬下限、别的插件钉住；无解时照安装时的做法放开同族插件再解一次。
    ``current`` 是插件环境里现装的版本（规范化包名 → 版本），用来说明没装成的原因。
    """
    from .precheck import host_dependencies, resolve_environment

    deps = host_deps if host_deps is not None else host_dependencies()
    logger.info(
        "存量配置要的插件低于版本下限，加载插件前一并升级：{}",
        "、".join(f"{name}>={version}" for name, version in raised.items()),
    )
    try:
        result = await resolve_environment(
            targets=_replace_minimum_pins(targets, raised),
            core_version=core_version,
            dependencies=deps,
            constraints=pins,
            destination=prepared,
            partial=True,
        )
    except Exception as error:  # noqa: BLE001
        # 离线、镜像没同步、装包出错都不能挡启动；没达标的插件这一轮不接手。
        logger.opt(exception=True).warning(
            "启动前没能把插件升到版本下限，先按现有版本启动：{}", error
        )
        return None
    if not result.ok:
        logger.warning(
            "启动前没能把插件升到版本下限，先按现有版本启动：{}",
            _minimum_failure(raised, current, result, False),
        )
        return None
    return result


async def prepare_environment(
    minimums: Mapping[str, Version] | None = None,
) -> None:
    """首次导入前联合修复插件环境；校验成功后替换目录，不触发禁用或清配置。

    ``minimums``：存量配置要的插件（插件 ID → 版本下限）。已装版本低于下限时，这次
    求解带上下限，整族在任何插件模块导入前换成达标的版本；解不开时只记警告、按现有
    版本继续，没达标的插件由插件管理器这一轮不启用。
    """
    if in_managed_operation() or active_plugin_discovery_mode() == "managed_venv":
        return

    from app.core import Config
    from app.utils.common.tools import to_pep440

    from ..runtime.metadata import validate_install_metadata
    from ..types import CORE_DISTRIBUTION_NAME, CORE_PLUGIN_NAME
    from . import environment
    from .precheck import (
        CoreCompat,
        StartupConflictDiagnosis,
        conflict_summary,
        host_constraints,
        host_dependencies,
        installed_package_closure,
        plugin_targets,
        resolve_environment,
        startup_conflicts,
    )

    target = site_dir(activate=False)
    sys.path[:] = [item for item in sys.path if item != str(target.resolve())]
    installation = environment.read_installation()
    if await environment.apply_pending():
        return
    if installation is not None and installation.progress.state != "succeeded":
        from app.plugin.runtime import discover

        # 回滚可能移除了新插件；刷新实际发行状态后才生成保留依赖。
        await discover.refresh(installed_path=target)
    host_deps = host_dependencies()
    pins = host_constraints()
    records = list(Config.plugin_registry.values())
    registered: set[str] = {
        canonicalize_name(name) for name in _registered_package_names(records)
    }
    saved_quarantine = environment.read_quarantine(target)
    quarantine_corrupted = saved_quarantine is None
    retrying = set() if saved_quarantine is None else (saved_quarantine & registered)
    if saved_quarantine is not None and retrying != saved_quarantine:
        environment.write_quarantine(target, retrying)
    targets = plugin_targets(records, installed_path=target)
    _, unreadable_target = environment.scan_distributions(target)
    fingerprint = environment.environment_fingerprint(
        target, targets=targets, pins=pins
    )
    core_version = fingerprint["core"]
    marker = target.parent / "environment.json"
    unchanged = False
    if marker.is_file():
        try:
            saved_fp = json.loads(marker.read_text(encoding="utf-8"))
            unchanged = saved_fp == fingerprint
            if (
                not unchanged
                and unreadable_target
                and isinstance(saved_fp, dict)
                and _fingerprint_matches_excluding(
                    saved_fp, fingerprint, unreadable_target
                )
            ):
                logger.warning(
                    "在线插件目录存在元数据损坏的包（{}），其余健康环境未变，保留现有插件目录并跳过重建",
                    "、".join(sorted(unreadable_target)),
                )
                unchanged = True
        except ValueError:
            logger.warning("插件环境记录损坏，重新准备依赖")
    previous = target.with_suffix(".previous")
    # 环境没变也要求解：已装版本低于存量配置要的下限，不能被指纹短路。
    existing = fingerprint["installed"]
    raised = _below_minimum(records, existing, minimums or {})
    stable = unchanged and not raised
    if stable and not retrying:
        environment.cleanup_published_backup(previous)
        return

    retry_specs: dict[str, str] = {}
    for record in records:
        package = canonicalize_name(record.info.package_name)
        if package not in retrying or record.info.source == "local":
            continue
        minimum = (minimums or {}).get(record.info.plugin_name)
        raw_version = record.info.version
        try:
            parsed_version = Version(raw_version) if raw_version else None
        except InvalidVersion:
            parsed_version = None
        if minimum is not None and (parsed_version is None or minimum > parsed_version):
            parsed_version = minimum
        retry_specs[package] = (
            f"{package}>={parsed_version}" if parsed_version is not None else package
        )
    # 隔离记录可能先于目录切换落盘；在线包仍存在时也要按恢复目标重新校验。
    if retry_specs:
        targets = plugin_targets(
            records, installed_path=target, retry_specs=retry_specs
        )

    logger.info("正在检查并准备插件依赖环境，完成后加载插件")
    with tempfile.TemporaryDirectory(
        prefix=".prepare-", dir=target.parent, ignore_cleanup_errors=True
    ) as temporary:
        prepared = Path(temporary) / "site-packages"

        async def solve(
            items: list[str],
            *,
            partial: bool = False,
            preserved_dists: Mapping[str, importlib_metadata.Distribution]
            | None = None,
        ) -> CoreCompat:
            remove_tree(prepared, missing_ok=True)
            return await resolve_environment(
                targets=items,
                core_version=core_version,
                dependencies=host_deps,
                constraints=pins,
                preserved_dists=preserved_dists,
                destination=prepared,
                partial=partial,
            )

        result = None
        if stable:
            try:
                result = await solve(targets, partial=True)
            except PluginPrecheckError as error:
                logger.warning("暂时无法重试隔离插件，保留现有插件环境：{}", error)
                return
        elif raised:
            result = await _solve_minimums(
                targets,
                raised,
                pins,
                prepared,
                target,
                existing,
                core_version=core_version,
                host_deps=host_deps,
            )
            if result is None:
                remove_tree(prepared, missing_ok=True)
                if unchanged and not retrying:
                    environment.cleanup_published_backup(previous)
                    return
        if result is None:
            result = await solve(targets, partial=bool(retrying))
        if not result.ok and not stable:
            # 保留当前版本无解时，才允许联合升级；禁用包仍参与，不降级、不转远端源码包。
            targets = plugin_targets(
                records, upgrade=True, installed_path=target, retry_specs=retry_specs
            )
            result = await solve(targets, partial=bool(retrying))
        installed_target = environment.distributions(target)
        excluded: set[str] = set()
        preserved: set[str] = set()
        preserved_closure: set[str] = set()
        staged_rejected = False
        while True:
            if result.ok:
                # 源码覆盖只选择当前实现，保留发行副本以便源码移除后回落；
                # 旧发行回退副本损坏或不完整时，在换目录前取消本次重建、保留现场，继续加载健康源码与其他插件。
                try:
                    environment.preserve_local_packages(target, prepared)
                except PluginError as error:
                    logger.warning(
                        "本地源码插件的旧发行回退副本校验失败（待修复），取消本次环境重建并保留现有环境继续启动：{}",
                        error,
                    )
                    return
                if preserved_closure:
                    try:
                        environment.preserve_installed_packages(
                            target, prepared, preserved_closure
                        )
                    except PluginError as error:
                        logger.warning(
                            "无法将已验证兼容的在线闭包合并进新环境，保留现有环境并继续启动：{}",
                            error,
                        )
                        return
                installed, unreadable_staged = environment.scan_distributions(prepared)
                blocked = excluded.intersection(installed)
                if not blocked:
                    if unreadable_staged:
                        logger.warning(
                            "候选插件目录存在元数据损坏或版本非法的发行包（{}），取消切换并保留现有插件环境继续启动",
                            "、".join(sorted(unreadable_staged)),
                        )
                        return
                    break
                staged_rejected = True
            else:
                preserved_map = {
                    pkg: installed_target[pkg]
                    for pkg in preserved_closure
                    if pkg in installed_target
                }
                # 普通启动无解仍交给调用方报错。已有隔离记录可按原目标继续恢复。
                diagnosis = (
                    await startup_conflicts(
                        result,
                        targets,
                        registered - excluded - preserved,
                        installed_target=installed_target,
                        retrying=retrying,
                        core_version=core_version,
                        constraints=pins,
                        preserved_dists=preserved_map or None,
                    )
                    if retrying
                    else StartupConflictDiagnosis()
                )
                newly_preserved: set[str] = set()
                for pkg in sorted(diagnosis.unreinstallable):
                    closure = installed_package_closure(
                        pkg,
                        installed_target,
                        core_version=core_version,
                        constraints=pins,
                    )
                    if closure is not None:
                        newly_preserved.add(pkg)
                        preserved_closure |= closure
                preserved |= newly_preserved
                # 仅稳定态重试时，不因重试把已稳定运行的插件踢出；其余情况按归因隔离冲突项。
                detected_conflicts = (
                    set(diagnosis.conflicts) & retrying
                    if stable
                    else set(diagnosis.conflicts)
                )
                blocked = (
                    detected_conflicts
                    if detected_conflicts
                    else (set() if newly_preserved else retrying - excluded)
                )
                if not blocked and not newly_preserved:
                    if staged_rejected or preserved:
                        logger.warning(
                            "隔离或保留在线闭包后插件依赖无解，保留现有环境并继续启动：{}",
                            result.detail,
                        )
                        return
                    summary = conflict_summary(result)
                    raise PluginError(
                        f"插件自动升级失败：{result.detail}"
                        + (f"（涉及 {summary}）" if summary else ""),
                        payload={"conflicts": list(result.conflicts)},
                    )
            excluded |= blocked
            if blocked and (result.ok or diagnosis.conflicts):
                excluded = _dependency_dependents(
                    excluded,
                    installed if result.ok else installed_target,
                    records,
                )
            preserved -= excluded
            preserved_closure -= excluded
            if (
                stable
                and not preserved
                and retrying <= excluded
                and excluded.isdisjoint(existing)
            ):
                environment.cleanup_published_backup(previous)
                return
            remaining = [
                record
                for record in records
                if canonicalize_name(record.info.package_name) not in excluded
            ]
            uv_records = [
                record
                for record in remaining
                if canonicalize_name(record.info.package_name) not in preserved
            ]
            # 每轮必须减少实际交给 uv 求解的根目标，避免依赖重新带回已隔离/保留的包。
            new_targets = plugin_targets(
                uv_records,
                upgrade=not result.ok and not stable,
                installed_path=prepared if result.ok else target,
                retry_specs=None if result.ok else retry_specs,
            )
            if remaining == records and new_targets == targets:
                logger.warning(
                    "无法从重建环境移除被隔离或待保留的包，保留现有插件环境并继续启动"
                )
                return
            if excluded:
                logger.warning(
                    "启动时隔离插件环境中的包：{}", "、".join(sorted(excluded))
                )
            if preserved:
                logger.info(
                    "启动时保留在线已验证兼容的包（源暂缺 wheel）：{}",
                    "、".join(sorted(preserved)),
                )
            records = remaining
            targets = new_targets
            preserved_map = {
                pkg: installed_target[pkg]
                for pkg in preserved_closure
                if pkg in installed_target
            }
            remove_tree(prepared, missing_ok=True)
            if not targets:
                prepared.mkdir()
                retry = CoreCompat(ok=True)
            else:
                try:
                    retry = await solve(
                        targets,
                        partial=True,
                        preserved_dists=preserved_map or None,
                    )
                except PluginError as error:
                    if not (stable or staged_rejected or preserved):
                        raise
                    logger.warning(
                        "隔离后无法重建插件环境，保留现有环境并继续启动：{}", error
                    )
                    return
            result = retry
        retained = {
            canonicalize_name(Requirement(item).name)
            for item in targets
            if not Path(item).is_dir()
        }
        try:
            installed = environment.verify_staged_integrity(
                prepared,
                required_packages=retained | preserved_closure,
            )
        except PluginError as error:
            logger.warning(
                "候选插件目录完整性校验未通过，取消切换并保留现有插件环境继续启动：{}",
                error,
            )
            return
        for record in records:
            if (
                record.info.plugin_name == CORE_PLUGIN_NAME
                or record.info.source == "local"
            ):
                continue
            if canonicalize_name(record.info.package_name) not in retained:
                continue
            dist = installed.get(canonicalize_name(record.info.package_name))
            if dist is None:
                logger.warning(
                    "候选插件目录缺少发行包 {}（目录不完整），取消切换并保留现有插件环境继续启动",
                    record.info.package_name,
                )
                return
            validate_install_metadata(
                dist.metadata,
                package_name=record.info.package_name,
                plugin_name=record.info.plugin_name,
            )
            for raw in dist.requires or []:
                requirement = Requirement(raw)
                if canonicalize_name(requirement.name) == canonicalize_name(
                    CORE_DISTRIBUTION_NAME
                ) and (requirement.marker is None or requirement.marker.evaluate()):
                    if not requirement.specifier.contains(
                        to_pep440(core_version), prereleases=True
                    ):
                        raise PluginError(
                            f"插件升级后仍不兼容主程序：{record.info.plugin_name}"
                        )
        remove_tree(previous, missing_ok=True)
        # Distribution 保存暂存路径，改名后不能再从该对象读取元数据。
        fingerprint["installed"] = {
            name: dist.version for name, dist in installed.items()
        }
        quarantined = ((retrying | excluded) & registered) - installed.keys()
        # 先记录新隔离的包，确保切换中断后仍有机会重试；恢复成功后再清除记录。
        # 若原隔离记录文件已损坏且本轮有新隔离项，先另存坏文件再落盘新记录；
        # 持久化失败时绝不切换目录，避免新隔离项丢失。
        if quarantined - retrying:
            try:
                if quarantine_corrupted:
                    environment.preserve_corrupt_quarantine(target)
                    quarantine_corrupted = False
                environment.write_quarantine(target, retrying | quarantined)
            except OSError as error:
                logger.warning(
                    "无法持久化本轮新增隔离记录，取消切换插件环境以保留旧环境：{}",
                    error,
                )
                return
        # 两次同盘改名之间不 await；若进程中断，下次启动会恢复 previous。
        replace_path(target, previous)
        try:
            replace_path(prepared, target)
        except OSError:
            replace_path(previous, target)
            raise
        importlib.invalidate_caches()
        importlib_metadata.MetadataPathFinder.invalidate_caches()
        fingerprint["plugins"] = plugin_targets(
            [
                r
                for r in records
                if not r.info.package_name
                or canonicalize_name(r.info.package_name) not in unreadable_target
            ],
            installed_path=target,
        )
        environment.write_environment_fingerprint(target, fingerprint)
        if not quarantine_corrupted and retrying - quarantined:
            environment.write_quarantine(target, quarantined)
        environment.cleanup_published_backup(previous)
    importlib.invalidate_caches()
    logger.info("插件依赖准备完成，开始加载插件")


async def uninstall(package_name: str) -> None:
    """``uv pip uninstall``（目标目录）。"""
    if active_plugin_discovery_mode() == "managed_venv":
        raise PluginError("受管环境的卸载须通过插件批次执行")

    from .environment import read_quarantine, write_quarantine

    target = site_dir()
    result = await ProcessRunner.run_process(
        ensure(),
        "pip",
        "uninstall",
        package_name,
        "--python",
        sys.executable,
        "--target",
        str(target),
        timeout=300,
    )
    if result.returncode != 0:
        logger.error(f"uv 卸载失败: {package_name}")
        raise PluginError(
            f"uv 卸载失败: {package_name}",
            payload={
                "stdout": (result.stdout or "")[-2000:],
                "stderr": (result.stderr or "")[-2000:],
            },
        )
    importlib.invalidate_caches()
    importlib_metadata.MetadataPathFinder.invalidate_caches()
    quarantined = read_quarantine(target)
    package = canonicalize_name(package_name)
    if quarantined is not None and package in quarantined:
        quarantined.remove(package)
        write_quarantine(target, quarantined)
    logger.info(f"uv 卸载成功: {package_name}")
