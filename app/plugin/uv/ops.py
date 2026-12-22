"""uv 工具链：查找、镜像、装卸包。

uv 安装由 Runtime 负责；后端只查找并用 ``ProcessRunner`` 调用。
成功镜像持久化到 ``Config.setting.uv.preferred_mirror``（UI 隐藏）。
升版预检见同包 ``precheck``。
"""

from __future__ import annotations

import importlib
import importlib.metadata as importlib_metadata
import os
import shutil
import sys
import sysconfig
import tempfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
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


def _pinned_versions(pinned: list[str]) -> dict[str, str]:
    """从保留目标里取钉在 ``==版本`` 的已装插件发行包；本地工程目录不在其列。"""
    versions = {}
    for item in pinned:
        if Path(item).is_dir():
            continue
        requirement = Requirement(item)
        specifiers = list(requirement.specifier)
        if len(specifiers) == 1 and specifiers[0].operator == "==":
            versions[canonicalize_name(requirement.name)] = specifiers[0].version
    return versions


def _incompatible_dependents(
    versions: Mapping[str, str],
    current: Mapping[str, importlib_metadata.Distribution],
    staged: Mapping[str, importlib_metadata.Distribution],
) -> dict[str, set[str]]:
    """返回需要适配新版本的已装插件及其原有依赖闭包。"""
    from .precheck import active_requirements, dependency_closure

    remaining = (versions.keys() & current.keys()) - staged.keys()
    incompatible = {
        name
        for name in remaining
        for req in active_requirements(current[name].requires or ())
        if (dep := staged.get(canonicalize_name(req.name))) is not None
        and not req.specifier.contains(dep.version, prereleases=True)
    }
    if not incompatible:
        return {}

    def requires(name: str) -> Sequence[str]:
        return (current[name].requires or ()) if name in current else ()

    affected = {}
    for name in remaining:
        dependencies = dependency_closure((name,), requires)
        if name in incompatible or dependencies & incompatible:
            affected[name] = dependencies
    return affected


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


async def install(
    package_spec: str,
    *,
    plugin_name: str,
    meta_id: UUID | None = None,
    dry_run: bool = False,
    has_shared_environment_readers: Callable[[], bool] | None = None,
    libraries: Sequence[str] = (),
    minimum: Version | None = None,
) -> bool:
    """联合安装到候选目录；可热加载时发布文件，否则保留候选并返回需重启。

    ``libraries``：宿主内置托管要的库（需求串），和已装插件一样留在重建后的环境里；
    按需求原样求解，新插件要更高版本时可以一起升。

    ``minimum``：存量配置要求的版本下限（``package_spec`` 已写成 ``>=下限``）；
    装不成时按下限说原因。
    """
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
    package = canonicalize_name(replacing)
    pinned = plugin_targets(Config.plugin_registry.values(), replacing=replacing)
    # 只让目标、宿主和本地源码决定上游版本。其余已装插件在候选目录中保留。
    local = [item for item in pinned if Path(item).is_dir()]
    targets = [*local, *libraries, package_spec]
    versions = _pinned_versions(pinned)
    sources = {
        str(project.resolve()): project.read_text(encoding="utf-8")
        for item in targets
        if (project := Path(item) / "pyproject.toml").is_file()
    }
    target = site_dir()
    pins = host_constraints()
    core_version = effective_core_version()
    with tempfile.TemporaryDirectory(
        prefix=".install-", dir=target.parent, ignore_cleanup_errors=True
    ) as temporary:
        prepared = Path(temporary) / "site-packages"
        result = await resolve_environment(
            targets=targets,
            core_version=core_version,
            dependencies=host_dependencies(),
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
                        {package: minimum},
                        {
                            name: dist.version
                            for name, dist in environment.distributions(target).items()
                        },
                        result,
                        unavailable=not result.host_conflicts,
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
        installed, unreadable_staged = environment.scan_distributions(prepared)
        if unreadable_staged:
            raise PluginError(
                "候选环境存在元数据损坏或版本非法的发行包："
                + "、".join(sorted(unreadable_staged))
            )
        distribution = installed.get(package)
        if distribution is None:
            raise PluginError("候选环境缺少请求安装的插件")
        version = validate_install_metadata(
            distribution.metadata, package_name=replacing, plugin_name=plugin_name
        )
        # 新版上游已确定。旧下游若需要适配，只能在这些版本下选择新版。
        current = environment.distributions(target)
        dependents = _incompatible_dependents(versions, current, installed)
        required_staged = {package, *result.resolved}
        required_staged.update(
            canonicalize_name(Requirement(item).name) for item in libraries
        )
        if dependents:
            extra = Path(temporary) / "dependents"
            compatible = await resolve_environment(
                targets=[
                    *local,
                    *(f"{name}>={versions[name]}" for name in sorted(dependents)),
                ],
                core_version=core_version,
                dependencies=host_dependencies(),
                constraints=pins,
                preserved_dists=installed,
                destination=extra,
            )
            if compatible.ok:
                environment.preserve_installed_packages(
                    extra, prepared, compatible.resolved
                )
                required_staged.update(compatible.resolved)
                installed = environment.distributions(prepared)
            elif minimum is not None and any(
                package not in deps for deps in dependents.values()
            ):
                # 补装下限时，共用上游的其他专项仍需兼容；目标自己的下游不能反向锁定目标。
                raise PluginError(
                    _minimum_failure(
                        {package: minimum},
                        {name: dist.version for name, dist in current.items()},
                        compatible,
                        unavailable=False,
                    ),
                    payload={
                        "outcome": "unsolvable",
                        "stage": "candidate.solve",
                        "detail": compatible.detail,
                        "conflicts": list(compatible.conflicts),
                    },
                )
            else:
                logger.warning(
                    "下游插件暂无兼容版本，保留已装文件：{}",
                    "、".join(sorted(dependents)),
                )
        if any(
            not Path(path).is_file()
            or Path(path).read_text(encoding="utf-8") != declaration
            for path, declaration in sources.items()
        ):
            raise PluginError("本地插件声明在安装准备期间发生变化，请重新安装")
        environment.preserve_local_packages(target, prepared)
        # 热发布和重启都会移除候选中缺失的文件，连同未参与求解的依赖一起保留。
        # 求解产物缺失必须让完整性检查报错，不能拿旧文件补齐。
        retained = (
            current.keys()
            - required_staged
            - environment.distributions(prepared).keys()
        )
        environment.preserve_installed_packages(target, prepared, retained)
        required_staged.update(versions, retained)
        expected_staged = {
            package: version,
            **{name: installed[name].version for name in versions if name in installed},
        }
        installed = environment.verify_staged_integrity(
            prepared,
            expected_versions=expected_staged,
            required_packages=required_staged,
        )
        # 注册表版本由安装后的发现流程统一刷新。
        upgraded = {
            name: (old, installed[name].version)
            for name, old in versions.items()
            if Version(installed[name].version) != Version(old)
        }
        for name, (old, new) in upgraded.items():
            if Version(new) < Version(old):
                raise PluginError(
                    f"安装 {replacing} 需要降级已装插件 {name}：{old} → {new}"
                )
        records = {
            canonicalize_name(record.info.package_name): record
            for record in Config.plugin_registry.values()
            if record.info.package_name
        }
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
        ) or any(
            # 已加载的插件换版只能交给新进程；不能文件已换、进程里还是旧模块。
            records[name]._plugin_cls is not None
            for name in upgraded
            if name in records
        )
        family_note = ""
        if upgraded:
            family_note = "同族插件一起升级：" + "、".join(
                f"{records[name].info.plugin_name if name in records else name}"
                f" {old} → {new}"
                for name, (old, new) in upgraded.items()
            )
            logger.info("安装 {} 时{}", replacing, family_note)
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
                + (f"；{family_note}" if family_note else "")
                if restart_required
                else family_note or None,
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
            co_upgraded={name: new for name, (_, new) in upgraded.items()},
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
    raised: Mapping[str, Version],
    pins: list[str],
    prepared: Path,
    current: Mapping[str, str],
    *,
    core_version: str,
):
    """只为低于存量配置下限的插件按固定宿主约束求解；失败返回 None，保留现有环境启动。

    ``current`` 是插件环境里现装的版本（规范化包名 → 版本），用来说明没装成的原因。
    """
    from .precheck import host_dependencies, resolve_environment

    logger.info(
        "存量配置要的插件低于版本下限，加载插件前单独补升：{}",
        "、".join(f"{name}>={version}" for name, version in sorted(raised.items())),
    )
    try:
        result = await resolve_environment(
            targets=[f"{name}>={version}" for name, version in sorted(raised.items())],
            core_version=core_version,
            dependencies=host_dependencies(),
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
            _minimum_failure(raised, current, result, unavailable=False),
        )
        return None
    return result


async def prepare_environment(
    minimums: Mapping[str, Version] | None = None,
    libraries: Sequence[str] = (),
) -> None:
    """应用待生效安装，并仅在存量配置要求下限时按固定宿主约束补升目标插件。

    启动期不再把全部插件与固定宿主依赖塞进求解器求全员交集；兼容判定交给挂载阶段
    逐个核对。解不开或校验失败时只记警告并保留现有目录继续启动。

    保留 ``libraries`` 参数以兼容旧调用，启动时不再补装宿主库。
    """
    if in_managed_operation() or active_plugin_discovery_mode() == "managed_venv":
        return

    from app.core import Config
    from app.utils.common.tools import to_pep440

    from ..runtime.metadata import validate_install_metadata
    from ..types import CORE_DISTRIBUTION_NAME, CORE_PLUGIN_NAME
    from . import environment
    from .precheck import host_constraints, plugin_targets

    target = site_dir(activate=False)
    sys.path[:] = [item for item in sys.path if item != str(target.resolve())]
    installation = environment.read_installation()
    if await environment.apply_pending():
        return
    if installation is not None and installation.progress.state != "succeeded":
        from app.plugin.runtime import discover

        # 回滚可能移除了新插件；刷新实际发行状态后才核对版本下限。
        await discover.refresh(installed_path=target)

    previous = target.with_suffix(".previous")
    records = list(Config.plugin_registry.values())
    valid_installed, _ = environment.scan_distributions(target)
    existing = {name: dist.version for name, dist in valid_installed.items()}
    raised = _below_minimum(records, existing, minimums or {})
    if not raised:
        environment.cleanup_published_backup(previous)
        return

    pins = host_constraints()
    core_version = environment.effective_core_version()
    with tempfile.TemporaryDirectory(
        prefix=".prepare-", dir=target.parent, ignore_cleanup_errors=True
    ) as temporary:
        prepared = Path(temporary) / "site-packages"
        result = await _solve_minimums(
            raised, pins, prepared, existing, core_version=core_version
        )
        if result is None:
            environment.cleanup_published_backup(previous)
            return

        required_staged = set(raised) | set(result.resolved)
        try:
            environment.preserve_local_packages(target, prepared)
            staged = environment.distributions(prepared)
            retained = valid_installed.keys() - required_staged - staged.keys()
            environment.preserve_installed_packages(target, prepared, retained)
            installed = environment.verify_staged_integrity(
                prepared,
                required_packages=required_staged | retained,
            )
        except PluginError as error:
            logger.warning(
                "候选插件目录校验未通过，取消切换并保留现有插件环境继续启动：{}",
                error,
            )
            environment.cleanup_published_backup(previous)
            return

        for record in records:
            if (
                record.info.plugin_name == CORE_PLUGIN_NAME
                or record.info.source == "local"
            ):
                continue
            pkg = canonicalize_name(record.info.package_name)
            if pkg not in raised:
                continue
            dist = installed.get(pkg)
            if dist is None:
                logger.warning(
                    "候选插件目录缺少待补升插件 {}，取消切换并保留现有插件环境继续启动",
                    record.info.package_name,
                )
                environment.cleanup_published_backup(previous)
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
                        logger.warning(
                            "插件 {} 升级后仍不兼容当前主程序版本 {}，保留现有插件环境继续启动",
                            record.info.plugin_name,
                            core_version,
                        )
                        environment.cleanup_published_backup(previous)
                        return

        remove_tree(previous, missing_ok=True)
        # 两次同盘改名之间不 await；若进程中断，下次启动会恢复 previous。
        replace_path(target, previous)
        try:
            replace_path(prepared, target)
        except OSError:
            replace_path(previous, target)
            raise
        importlib.invalidate_caches()
        importlib_metadata.MetadataPathFinder.invalidate_caches()
        fingerprint = environment.environment_fingerprint(
            target,
            targets=plugin_targets(records, installed_path=target),
            pins=pins,
        )
        fingerprint["installed"] = {
            name: dist.version for name, dist in installed.items()
        }
        environment.write_environment_fingerprint(target, fingerprint)
        environment.cleanup_published_backup(previous)
    importlib.invalidate_caches()
    logger.info("插件下限补升完成，开始加载插件")


async def uninstall(package_name: str) -> None:
    """``uv pip uninstall``（目标目录）。"""
    if active_plugin_discovery_mode() == "managed_venv":
        raise PluginError("受管环境的卸载须通过插件批次执行")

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
    logger.info(f"uv 卸载成功: {package_name}")
