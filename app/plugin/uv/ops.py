"""uv 工具链：查找、镜像、装卸包。

uv 安装由 Runtime 负责；后端只查找并用 ``ProcessRunner`` 调用。
成功镜像持久化到 ``Config.setting.uv.preferred_mirror``（UI 隐藏）。
升版预检见同包 ``precheck``。
"""

from __future__ import annotations

import csv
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
from .environment import (
    active_plugin_discovery_mode,
    effective_core_version,
    in_managed_operation,
)

if TYPE_CHECKING:
    from app.models.config import PluginRecord

logger = get_logger("插件 uv")

# 这次启动没能补上宿主内置托管要的库时的（原因, 恢复办法），给用到它的托管报错用。
# 只放错误类别和包名，不放路径、用户输入或原始报错。
library_failure: tuple[str, str] | None = None

# ── PyPI simple 镜像（顺序即优先级）──
_MIRRORS: list[str] = [
    "https://mirrors.aliyun.com/pypi/simple/",
    "https://pypi.tuna.tsinghua.edu.cn/simple/",
    "https://pypi.mirrors.ustc.edu.cn/simple/",
    "https://pypi.org/simple/",
]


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
    """当前候选 ``--index-url``；已验证成功的镜像置顶且无重复。"""
    from app.core.config import Config

    preferred = Config.setting.uv.preferred_mirror or _MIRRORS[0]
    return list(dict.fromkeys([preferred, *_MIRRORS]))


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


def _installed_requires(package: str, path: Path | None = None) -> set[str]:
    """已装发行包按 Requires-Dist 直接依赖的包名（规范化）；读不到的返回空集。

    给了 ``path`` 时只在该目录里找：启动前插件目录还没进导入路径。
    """
    if path is None:
        try:
            requires = importlib_metadata.distribution(package).requires or []
        except importlib_metadata.PackageNotFoundError:
            return set()
    else:
        found = next(
            (
                dist
                for dist in importlib_metadata.distributions(path=[str(path)])
                if canonicalize_name(dist.name or "") == canonicalize_name(package)
            ),
            None,
        )
        if found is None:
            return set()
        requires = found.requires or []
    return _required_packages(requires)


def _required_packages(requires: Iterable[str]) -> set[str]:
    names = set()
    for text in requires:
        try:
            requirement = Requirement(text)
        except ValueError:
            continue
        if requirement.marker is not None and not requirement.marker.evaluate(
            {"extra": ""}
        ):
            continue
        names.add(canonicalize_name(requirement.name))
    return names


def _compliance_dependents(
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


async def _family_release(
    package_specs: list[str],
    pinned: list[str],
    pins: list[str],
    *,
    core_version: str,
    installed_path: Path | None = None,
) -> dict[str, str] | None:
    """其余插件全钉住无解时，算出要一起放开的已装插件（包名 → 当前版本）。

    范围：目标单独求解得到的依赖闭包里出现的已装插件，再加上直接依赖了目标或
    已放开包的已装插件，反复到不再增加。别的插件照旧钉住。

    目标单独求解也确定无解、且不涉及主程序钉住的包时返回 None：问题不在别的插件，
    是索引里拿不到能装的目标（连同它的依赖）。
    """
    from app.plugin.runtime.discover import local_libraries

    from .precheck import host_dependencies, resolve_environment

    installed = _pinned_versions(pinned)
    if not installed:
        return {}
    # 只求解不安装；本地源码库照常参与，别的插件不放进来，免得它们的钉子挡住求解。
    alone = await resolve_environment(
        targets=[*package_specs, *(str(library) for library in local_libraries())],
        core_version=core_version,
        dependencies=host_dependencies(),
        constraints=pins,
        partial=True,
    )
    if not alone.ok:
        if alone.incomplete or alone.host_conflicts:
            return {}
        return None
    targets = {canonicalize_name(Requirement(spec).name) for spec in package_specs}
    released = {name for name in alone.resolved if name in installed}
    frontier = released | targets
    grown = True
    while grown:
        grown = False
        for name in sorted(installed.keys() - released):
            if _installed_requires(name, installed_path) & frontier:
                released.add(name)
                frontier.add(name)
                grown = True
    return {name: installed[name] for name in sorted(released)}


def _release_pins(pinned: list[str], released: dict[str, str]) -> list[str]:
    """把放开的插件从 ``==当前版本`` 改成 ``>=当前版本``（不许降级），其余原样保留。"""
    result = []
    for item in pinned:
        if not Path(item).is_dir():
            name = canonicalize_name(Requirement(item).name)
            if name in released:
                result.append(f"{name}>={released[name]}")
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


def _verify_staged_compliance(
    prepared: Path,
    target: Path,
    installed: Mapping[str, importlib_metadata.Distribution],
    *,
    primary_packages: Sequence[str] = (),
    registered_packages: Collection[str] = (),
    include_unchanged: bool = False,
    unreadable_packages: Mapping[str, str] | None = None,
    compliance_mode: str | None = None,
    plugin_name: str | None = None,
    replacing: str | None = None,
    version: str | None = None,
    core_version: str | None = None,
) -> None:
    """在暂存目录发布到在线 site-packages 之前，校验本轮新增或换版的全部插件候选。

    候选集合包含：
    - ``primary_packages``：本次显式请求安装/升级的包；
    - ``registered_packages``：当前注册表中已登记且在暂存目录中版本发生变化的包
      （即便新版本误删 ``auto-mas-plugin`` 关键字也照常纳入拦截）；
    - 其余在暂存目录中新增或版本变化且携带 ``MARKET_GATE_TAG`` 的发行包。

    启动重建可纳入未换版插件；严格档同时检查受检插件依赖的 AUTO-MAS 库。
    任一候选在强阻断档位未通过时抛出
    ``PluginPrecheckError``，在线 ``target`` 保持原样。
    """
    from app.plugin.runtime.dev_selection import market_compliance_mode
    from app.plugin.types import CORE_DISTRIBUTION_NAME, MARKET_GATE_TAG

    from . import environment

    active_compliance = compliance_mode or market_compliance_mode()
    if active_compliance not in {"shadow", "enforce-new", "enforce-strict"}:
        return

    from app.plugin.compliance import inspect_staged_distribution
    from app.plugin.compliance.sdk_manifest import ROOT as COMPLIANCE_ROOT

    from .precheck import installed_library_dependencies

    default_exc = (
        COMPLIANCE_ROOT / "app" / "plugin" / "compliance" / "legacy_exceptions.toml"
    )
    current_versions: dict[str, str] = {}
    if not include_unchanged:
        for name, dist in environment.distributions(target).items():
            try:
                current_versions[name] = dist.version
            except (OSError, UnicodeError):
                continue
    core_canon = canonicalize_name(CORE_DISTRIBUTION_NAME)
    primary_set = {canonicalize_name(pkg) for pkg in primary_packages if pkg}
    registered_set = {canonicalize_name(pkg) for pkg in registered_packages if pkg}

    staged_plugins: list[tuple[str, importlib_metadata.Distribution]] = []
    for name, dist in sorted(installed.items()):
        if name == core_canon:
            continue
        if name in primary_set:
            staged_plugins.append((name, dist))
            continue
        try:
            dist_ver = dist.version
            has_market_tag = MARKET_GATE_TAG in str(dist.metadata.get("Keywords") or "")
        except (OSError, UnicodeError):
            staged_plugins.append((name, dist))
            continue
        if (include_unchanged or current_versions.get(name) != dist_ver) and (
            name in registered_set or has_market_tag
        ):
            staged_plugins.append((name, dist))
    if active_compliance == "enforce-strict":
        plugin_names = {name for name, _ in staged_plugins}
        staged_plugins.extend(
            (name, installed[name])
            for name in installed_library_dependencies(plugin_names, installed)
            if name not in plugin_names
        )
    unreadable_map = unreadable_packages or {}
    if not staged_plugins and not unreadable_map:
        return

    all_findings: list[object] = []
    blocked_packages: list[str] = []
    for bad_pkg, err_detail in sorted(unreadable_map.items()):
        canon_bad = canonicalize_name(bad_pkg)
        if active_compliance == "shadow":
            logger.warning(
                "候选插件 {} 元数据（METADATA）损坏不可读（shadow 模式仅记录告警，不阻断）：{}",
                canon_bad,
                err_detail,
            )
            continue
        all_findings.append(f"{canon_bad} 元数据（METADATA）损坏不可读：{err_detail}")
        if canon_bad not in blocked_packages:
            blocked_packages.append(canon_bad)
    for cand_name, cand_dist in staged_plugins:
        try:
            findings, blocked = inspect_staged_distribution(
                cand_dist,
                prepared,
                enforcement=active_compliance,  # type: ignore[arg-type]
                release_mode=True,
                core_version=core_version,
                exceptions_file=default_exc if default_exc.is_file() else None,
            )
        except (OSError, UnicodeError, ValueError, TypeError, csv.Error) as error:
            if active_compliance == "shadow":
                logger.warning(
                    "候选插件 {} 合规影子检查读取失败（shadow 模式仅记录告警，不阻断）：{}",
                    cand_name,
                    error,
                )
                continue
            all_findings.append(f"{cand_name} 元数据或文件清单不可读：{error}")
            blocked_packages.append(cand_name)
            continue
        all_findings.extend(findings)
        if blocked:
            blocked_packages.append(cand_name)

    if not all_findings:
        return

    summary = "；".join(str(item) for item in all_findings[:3])
    if blocked_packages:
        payload: dict[str, object] = {
            "blockedPackages": blocked_packages,
            "enforcement": active_compliance,
            "findings": [str(item) for item in all_findings],
        }
        if plugin_name is not None:
            payload["plugin"] = plugin_name
        if replacing is not None:
            payload["package"] = replacing
        if version is not None:
            payload["version"] = version
        raise PluginPrecheckError(
            f"候选插件集合（{', '.join(blocked_packages)}）未通过市场合规准入校验，已拒绝安装/更新（存量环境不受影响）：{summary}",
            payload=payload,
        )
    logger.warning(
        "候选插件集合合规影子检查告警（{}）：{}",
        active_compliance,
        summary,
    )


async def install(
    package_spec: str,
    *,
    plugin_name: str,
    meta_id: UUID | None = None,
    dry_run: bool = False,
    has_shared_environment_readers: Callable[[], bool] | None = None,
    libraries: Sequence[str] = (),
    minimum: Version | None = None,
    compliance_mode: str | None = None,
) -> bool:
    """联合安装到候选目录；可热加载时发布文件，否则保留候选并返回需重启。

    ``libraries``：宿主内置托管要的库（需求串），和已装插件一样留在重建后的环境里；
    按需求原样求解，新插件要更高版本时可以一起升。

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
    pinned = plugin_targets(Config.plugin_registry.values(), replacing=replacing)
    # 宿主内置托管要的库不在注册表里，不带上的话重建环境会把它移走。
    targets = [*pinned, *libraries, package_spec]
    sources = {
        str(project.resolve()): project.read_text(encoding="utf-8")
        for item in targets
        if (project := Path(item) / "pyproject.toml").is_file()
    }
    target = site_dir()
    pins = host_constraints()
    core_version = effective_core_version()
    from app.plugin.runtime.dev_selection import market_compliance_mode

    active_compliance = compliance_mode or market_compliance_mode()
    only_binary = active_compliance in {"enforce-new", "enforce-strict"}
    # 为求解放开钉子的已装插件：规范化包名 → 原版本。
    released: dict[str, str] = {}
    # 目标单独求解也无解：索引里拿不到能装的目标。
    unavailable = False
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
            only_binary=only_binary,
        )
        if not result.ok:
            # 别的插件全钉住时无解：同族插件之间写了次版本上限，要一起升才解得开。
            family = await _family_release(
                [package_spec], pinned, pins, core_version=core_version
            )
            unavailable = family is None
            released = family or {}
            if released:
                logger.info(
                    "安装 {} 时其余插件全部钉住无解，放开同族插件再求解：{}",
                    package_spec,
                    "、".join(
                        f"{name}>={version}" for name, version in released.items()
                    ),
                )
                remove_tree(prepared, missing_ok=True)
                result = await resolve_environment(
                    targets=[
                        *_release_pins(pinned, released),
                        *libraries,
                        package_spec,
                    ],
                    core_version=core_version,
                    dependencies=host_dependencies(),
                    constraints=pins,
                    destination=None if dry_run else prepared,
                    partial=True,
                    only_binary=only_binary,
                )
        if not result.ok:
            if result.incomplete:
                raise PluginPrecheckError(
                    incomplete_message(result),
                    payload={
                        "detail": result.detail,
                        "conflicts": list(result.conflicts),
                    },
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
                        unavailable,
                    ),
                    payload={
                        "detail": result.detail,
                        "conflicts": list(result.conflicts),
                    },
                )
            summary = conflict_summary(result)
            raise PluginError(
                "插件与共享环境的依赖无法共同满足"
                + (f"：涉及 {summary}" if summary else ""),
                payload={"detail": result.detail, "conflicts": list(result.conflicts)},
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
        distribution = installed.get(canonicalize_name(replacing))
        if distribution is None:
            if unreadable_staged:
                _verify_staged_compliance(
                    prepared,
                    target,
                    installed,
                    primary_packages=(replacing,),
                    registered_packages=_registered_package_names(
                        Config.plugin_registry.values()
                    ),
                    unreadable_packages=unreadable_staged,
                    compliance_mode=compliance_mode,
                    plugin_name=plugin_name,
                    replacing=replacing,
                    core_version=core_version,
                )
            raise PluginError("候选环境缺少请求安装的插件")
        version = validate_install_metadata(
            distribution.metadata, package_name=replacing, plugin_name=plugin_name
        )
        # 在候选目录发布到在线 site-packages 之前，对本次新装或同一次求解换版的全部插件候选
        # 执行零执行静态合规准入校验：任一候选不合规均拒绝发布，保留完整旧环境不受影响。
        _verify_staged_compliance(
            prepared,
            target,
            installed,
            primary_packages=(replacing,),
            registered_packages=_registered_package_names(
                Config.plugin_registry.values()
            ),
            unreadable_packages=unreadable_staged,
            compliance_mode=compliance_mode,
            plugin_name=plugin_name,
            replacing=replacing,
            version=version,
            core_version=core_version,
        )
        environment.preserve_local_packages(target, prepared)
        # 无论合规档位是否开启，热发布或移入 .pending 前都必须核验候选目录完整性：
        # 应保留的旧插件、目标新装包、同族升级包与求解产物缺一不可，绝不把损坏缺失误当成卸载。
        required_staged = {
            canonicalize_name(replacing),
            *(
                canonicalize_name(Requirement(item).name)
                for item in (*pinned, *libraries)
                if not Path(item).is_dir()
            ),
            *(canonicalize_name(pkg) for pkg in getattr(result, "resolved", ())),
        }
        expected_staged = {
            canonicalize_name(replacing): version,
            **{
                canonicalize_name(name): installed[name].version
                for name in released
                if name in installed
            },
        }
        installed = environment.verify_staged_integrity(
            prepared,
            expected_versions=expected_staged,
            required_packages=required_staged,
        )
        # 放开钉子后实际换了版本的已装插件；注册表版本由安装后的发现流程统一刷新。
        upgraded = {
            name: (old, installed[name].version)
            for name, old in released.items()
            if name in installed and Version(installed[name].version) != Version(old)
        }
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


def _lift_minimums(targets: list[str], raised: Mapping[str, Version]) -> list[str]:
    """把低于下限的插件目标换成 ``>=下限``，其余原样保留。"""
    result = []
    for item in targets:
        if not Path(item).is_dir():
            name = canonicalize_name(Requirement(item).name)
            if name in raised:
                result.append(f"{name}>={raised[name]}")
                continue
        result.append(item)
    return result


async def _solve_minimums(
    targets: list[str],
    raised: Mapping[str, Version],
    pins: list[str],
    prepared: Path,
    installed_path: Path,
    current: Mapping[str, str],
    *,
    core_version: str,
):
    """带上版本下限求解并装进候选目录；解不开或出错时返回 None，由调用方按原样启动。

    先只抬下限、别的插件钉住；无解时照安装时的做法放开同族插件再解一次。
    ``current`` 是插件环境里现装的版本（规范化包名 → 版本），用来说明没装成的原因。
    """
    from .precheck import host_dependencies, resolve_environment

    # 抬下限的目标单独求解也无解：索引里拿不到能装的版本。
    unavailable = False
    logger.info(
        "存量配置要的插件低于版本下限，加载插件前一并升级：{}",
        "、".join(f"{name}>={version}" for name, version in raised.items()),
    )
    try:
        # 同族插件之间写了次版本上限，别的插件钉住时这一次常常无解，属预期内的重试。
        result = await resolve_environment(
            targets=_lift_minimums(targets, raised),
            core_version=core_version,
            dependencies=host_dependencies(),
            constraints=pins,
            destination=prepared,
            partial=True,
            retry_note="只抬下限，接下来放开同族插件再求解",
        )
        if not result.ok:
            pinned = [
                item
                for item in targets
                if Path(item).is_dir()
                or canonicalize_name(Requirement(item).name) not in raised
            ]
            family = await _family_release(
                [f"{name}>={version}" for name, version in raised.items()],
                pinned,
                pins,
                core_version=core_version,
                installed_path=installed_path,
            )
            unavailable = family is None
            released = family or {}
            if released:
                logger.info(
                    "只抬下限无解，放开同族插件再求解：{}",
                    "、".join(
                        f"{name}>={version}" for name, version in released.items()
                    ),
                )
                remove_tree(prepared, missing_ok=True)
                result = await resolve_environment(
                    targets=_lift_minimums(_release_pins(targets, released), raised),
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
            _minimum_failure(raised, current, result, unavailable),
        )
        return None
    return result


def _library_targets(
    libraries: Sequence[str], existing: Mapping[str, str]
) -> tuple[list[str], list[str]]:
    """宿主内置托管要的库的求解目标：已装且满足的钉 ``==现版本``，其余照需求原样。

    第二项是还没装上或版本不满足的需求。
    """
    targets, missing = [], []
    for text in libraries:
        requirement = Requirement(text)
        name = canonicalize_name(requirement.name)
        version = existing.get(name)
        if version is not None and requirement.specifier.contains(
            version, prereleases=True
        ):
            targets.append(f"{name}=={version}")
        else:
            targets.append(text)
            missing.append(text)
    return targets, missing


def _kept_libraries(
    libraries: Sequence[str], existing: Mapping[str, str], *, upgrade: bool = False
) -> list[str]:
    """兜底求解时留住已装的宿主库：按现装版本钉住，``upgrade`` 时写成 ``>=现版本``
    （和已装插件的联合升级一样不降级）；从没装上的不带，库装不上不挡启动。"""
    kept = []
    for text in libraries:
        name = canonicalize_name(Requirement(text).name)
        version = existing.get(name)
        if version is not None:
            kept.append(f"{name}>={version}" if upgrade else f"{name}=={version}")
    return kept


async def _solve_libraries(
    targets: list[str],
    missing: list[str],
    pins: list[str],
    prepared: Path,
    *,
    core_version: str,
    preserved_dists: Mapping[str, importlib_metadata.Distribution] | None = None,
):
    """带上宿主内置托管要的库求解并装进候选目录；解不开或出错时返回 None。

    库装不上不挡启动：调用方退回不带库的原有流程，用到它的功能运行时再报错。
    """
    from .precheck import conflict_summary, host_dependencies, resolve_environment

    if missing:
        logger.info(
            "宿主内置托管要的库还没装上，一并装进插件环境：{}", "、".join(missing)
        )
    try:
        result = await resolve_environment(
            targets=targets,
            core_version=core_version,
            dependencies=host_dependencies(),
            constraints=pins,
            preserved_dists=preserved_dists,
            destination=prepared,
            partial=True,
        )
    except Exception as error:  # noqa: BLE001
        logger.opt(exception=True).warning(
            "宿主内置托管要的库没装上，先照常启动，联网后重启会再装：{}", error
        )
        return None
    if not result.ok:
        summary = conflict_summary(result)
        logger.warning(
            "宿主内置托管要的库没装上，先照常启动：{}{}",
            result.detail,
            f"（涉及 {summary}）" if summary else "",
        )
        return None
    return result


def _move_new_distributions(
    target: Path, extra: Path, existing: Mapping[str, str]
) -> str | None:
    """把 ``extra`` 里新装的发行包文件移进 ``target``；只添不覆盖，返回拒绝原因或 None。

    中途移动失败时撤掉已移入的文件再抛出，``target`` 回到原样。
    """
    from . import environment

    moves: list[Path] = []
    extra_dists, unreadable_extra = environment.scan_distributions(extra)
    if unreadable_extra:
        return f"补装候选元数据损坏或版本非法：{'、'.join(sorted(unreadable_extra))}"
    for name, distribution in extra_dists.items():
        if name in existing:
            if distribution.version == existing[name]:
                continue
            return f"补装会改动已装的 {name}"
        try:
            relatives = environment.read_record_files(
                distribution, extra, package_name=name, verify_exists=True
            )
        except PluginError as error:
            return str(error)
        for relative in relatives:
            if (target / relative).exists():
                return f"{name} 的文件和插件环境里已有的文件重名"
            moves.append(relative)
    moved: list[Path] = []
    try:
        for relative in moves:
            destination = target / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            # 同盘改名；目标已存在时 Windows 上直接失败，不会覆盖。
            (extra / relative).rename(destination)
            moved.append(relative)
    except BaseException:
        for relative in moved:
            (target / relative).unlink(missing_ok=True)
        environment._remove_empty_parents(target, set(moved))
        raise
    importlib.invalidate_caches()
    importlib_metadata.MetadataPathFinder.invalidate_caches()
    return None


async def _add_libraries(
    target: Path, missing: list[str], replacing: str | None
) -> None:
    """往刚换入的插件环境里追加还缺的宿主库及其新依赖；已有发行包全钉在现版本不动。

    换入的候选是安装那一刻按当时的配置建的，之后才加的托管要的库在这里按最新配置补上。
    只往 ``target`` 里添新文件：旧环境仍在 ``.previous``，这次启动没确认成功时照常整目录
    回滚。补不上不挡启动，原因记进 ``library_failure``，用到库的托管运行时带上它报错。
    """
    global library_failure

    from app.core import Config

    from . import environment
    from .precheck import (
        _requirement_name,
        host_constraints,
        host_dependencies,
        plugin_targets,
        resolve_environment,
    )

    logger.info(
        "换入的插件环境里没有宿主内置托管要的库，按当前配置补装：{}",
        "、".join(missing),
    )
    retry_online = "联网后重启 AUTO-MAS 会自动安装"
    failure: tuple[str, str] | None = None
    try:
        host = host_constraints()
        existing = {
            name: dist.version
            for name, dist in environment.distributions(target).items()
        }
        # 本地源码工程以目录参与求解；它们的发行副本不钉版本，免得和源码自相冲突。
        local = [
            item
            for item in plugin_targets(
                Config.plugin_registry.values(),
                replacing=replacing,
                installed_path=target,
            )
            if Path(item).is_dir()
        ]
        own = {name for item in local if (name := _requirement_name(item))}
        kept = [
            f"{name}=={version}"
            for name, version in sorted(existing.items())
            if name not in own
        ]
        with tempfile.TemporaryDirectory(
            prefix=".libraries-", dir=target.parent, ignore_cleanup_errors=True
        ) as temporary:
            extra = Path(temporary) / "site-packages"
            # 已装的包写成约束：求解时钉住，也不再输出和安装，只装缺的库和它新带来的依赖。
            result = await resolve_environment(
                targets=[*local, *missing],
                core_version=effective_core_version(),
                dependencies=host_dependencies(),
                constraints=[*host, *kept],
                destination=extra,
                partial=True,
            )
            if not result.ok:
                if result.incomplete:
                    failure = ("部分镜像没有响应，其余判定依赖解不开", retry_online)
                else:
                    pinned = {
                        canonicalize_name(Requirement(item).name) for item in host
                    }
                    involved = "、".join(
                        f"{name}（主程序依赖）" if name in pinned else name
                        for name in result.conflicts
                    )
                    failure = (
                        "依赖解不开" + (f"，涉及 {involved}" if involved else ""),
                        "稍后重启 AUTO-MAS 会再尝试安装，仍装不上请更新涉及的插件",
                    )
            elif extra.exists() and (
                refused := _move_new_distributions(target, extra, existing)
            ):
                failure = (refused, "重启 AUTO-MAS 会再尝试安装")
    except PluginPrecheckError:
        logger.opt(exception=True).warning("补装宿主内置托管要的库时没连上镜像")
        failure = ("网络不通或镜像没有响应", retry_online)
    except Exception as error:  # noqa: BLE001
        # 补装出错不能挡启动：旧环境的回滚只看安装记录和 .previous，这里不碰它们。
        logger.opt(exception=True).warning("补装宿主内置托管要的库出错")
        failure = (
            f"补装出错，错误类型 {type(error).__name__}",
            "重启 AUTO-MAS 会再尝试安装",
        )
    library_failure = failure
    if failure is not None:
        logger.warning(
            "换入的插件环境里没能补上宿主内置托管要的库，先照常启动：{}；{}",
            *failure,
        )


async def prepare_environment(
    minimums: Mapping[str, Version] | None = None,
    libraries: Sequence[str] = (),
    *,
    compliance_mode: str | None = None,
) -> None:
    """首次导入前联合修复插件环境；校验成功后替换目录，不触发禁用或清配置。

    ``minimums``：存量配置要的插件（插件 ID → 版本下限）。已装版本低于下限时，这次
    求解带上下限，整族在任何插件模块导入前换成达标的版本；解不开时只记警告、按现有
    版本继续，没达标的插件由插件管理器这一轮不启用。

    ``libraries``：宿主内置托管要的库（需求串，例如 MaaEnd 用的 MFW 解析库）。它们
    不是插件，只作为求解目标装进同一个插件环境；已装且满足时不触发求解，装不上时
    只记警告、照常启动。
    """
    if in_managed_operation() or active_plugin_discovery_mode() == "managed_venv":
        return

    from app.core import Config
    from app.utils.common.tools import to_pep440

    from ..runtime.dev_selection import market_compliance_mode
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
        # 候选环境在安装时已带上当时要的库；之后才加的托管要的库，按最新配置往换入的
        # 环境里追加（不重建：旧环境要留作回滚）。已有时不求解、不联网。
        _, missing = _library_targets(
            libraries,
            {
                name: dist.version
                for name, dist in environment.distributions(target).items()
            },
        )
        if missing:
            await _add_libraries(
                target,
                missing,
                installation.progress.packageName if installation else None,
            )
        return
    if installation is not None and installation.progress.state != "succeeded":
        from app.plugin.runtime import discover

        # 回滚可能移除了新插件；刷新实际发行状态后才生成保留依赖。
        await discover.refresh(installed_path=target)
    pins = host_constraints()
    records = list(Config.plugin_registry.values())
    registered = {
        canonicalize_name(name) for name in _registered_package_names(records)
    }
    saved_quarantine = environment.read_quarantine(target)
    quarantine_corrupted = saved_quarantine is None
    retrying = set() if saved_quarantine is None else (saved_quarantine & registered)
    if saved_quarantine is not None and retrying != saved_quarantine:
        environment.write_quarantine(target, retrying)
    active_compliance = compliance_mode or market_compliance_mode()
    isolate_conflicts = active_compliance in {"enforce-new", "enforce-strict"}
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
    # 宿主内置托管要的库：已装且满足就钉在现版本，指纹里的已装版本照常管住它。
    pinned_libraries, missing = _library_targets(libraries, existing)
    stable = unchanged and not raised and not missing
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
                dependencies=host_dependencies(),
                constraints=pins,
                preserved_dists=preserved_dists,
                destination=prepared,
                partial=partial,
                only_binary=isolate_conflicts,
            )

        result = None
        if stable:
            try:
                result = await solve([*targets, *pinned_libraries], partial=True)
            except PluginPrecheckError as error:
                logger.warning("暂时无法重试隔离插件，保留现有插件环境：{}", error)
                return
        elif raised:
            result = await _solve_minimums(
                [*targets, *libraries],
                raised,
                pins,
                prepared,
                target,
                existing,
                core_version=core_version,
            )
            if result is None:
                remove_tree(prepared, missing_ok=True)
                if unchanged and not missing and not retrying:
                    environment.cleanup_published_backup(previous)
                    return
        if result is None and libraries:
            result = await _solve_libraries(
                [*targets, *pinned_libraries],
                missing,
                pins,
                prepared,
                core_version=core_version,
            )
            if result is None:
                remove_tree(prepared, missing_ok=True)
                if unchanged and not retrying:
                    environment.cleanup_published_backup(previous)
                    return
        # 兜底求解也带上已装的宿主库，不然重建的环境会把它移走；带上它无解时才不带。
        kept = _kept_libraries(libraries, existing)
        # 不带已装的宿主库才解开、库会被移出插件环境时，记下来提醒。
        dropped: list[str] = []
        if result is None:
            # 带库求解失败时库都已装且满足：同样的目标刚解过，不再重复。
            if kept and kept != pinned_libraries:
                result = await solve([*targets, *kept], partial=bool(retrying))
            if result is None or not result.ok:
                result = await solve(targets, partial=bool(retrying))
                if result.ok:
                    dropped = kept
        if not result.ok and not stable:
            # 保留当前版本无解时，才允许联合升级；禁用包仍参与，不降级、不转远端源码包。
            targets = plugin_targets(
                records, upgrade=True, installed_path=target, retry_specs=retry_specs
            )
            kept_upgrade = _kept_libraries(libraries, existing, upgrade=True)
            result = None
            if kept_upgrade:
                result = await solve([*targets, *kept_upgrade], partial=bool(retrying))
            if result is None or not result.ok:
                result = await solve(targets, partial=bool(retrying))
                if result.ok:
                    dropped = kept
        if dropped:
            logger.warning(
                "带上已装的宿主内置托管要的库，插件依赖无解，只好不带它重建插件环境："
                "{} 会被移出插件环境，用到它的内置托管（MaaEnd）运行时会报错，"
                "下次启动再尝试装回",
                "、".join(dropped),
            )
        installed_target = environment.distributions(target)
        excluded: set[str] = set()
        preserved: set[str] = set()
        preserved_closure: set[str] = set()
        staged_rejected = False
        while True:
            diagnosis = StartupConflictDiagnosis()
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
                    try:
                        _verify_staged_compliance(
                            prepared,
                            target,
                            installed,
                            primary_packages=tuple(retrying & installed.keys()),
                            registered_packages=registered,
                            include_unchanged=active_compliance == "enforce-strict",
                            unreadable_packages=unreadable_staged,
                            compliance_mode=active_compliance,
                            core_version=core_version,
                        )
                    except PluginPrecheckError as error:
                        blocked = set(error.payload.get("blockedPackages", ()))
                        if not blocked:
                            raise
                        # 严格档还会检查与本次最低版本升级无关的旧包，交由下方依赖隔离处理。
                        if (
                            active_compliance != "enforce-strict"
                            and raised
                            and unchanged
                            and not missing
                            and blocked - retrying
                        ):
                            logger.warning(
                                "启动前的最低版本升级未通过合规检查，保留现有插件环境：{}",
                                error,
                            )
                            return
                        logger.warning("启动前的插件候选被合规检查拒绝：{}", error)
                    else:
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
                    if isolate_conflicts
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
                excluded = _compliance_dependents(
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
            remaining_libraries = [
                item
                for item in pinned_libraries
                if canonicalize_name(Requirement(item).name) not in excluded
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
            if (
                remaining == records
                and remaining_libraries == pinned_libraries
                and new_targets == targets
            ):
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
            pinned_libraries = remaining_libraries
            targets = new_targets
            preserved_map = {
                pkg: installed_target[pkg]
                for pkg in preserved_closure
                if pkg in installed_target
            }
            remove_tree(prepared, missing_ok=True)
            retry = None
            if pinned_libraries:
                retry = await _solve_libraries(
                    [*targets, *pinned_libraries],
                    [item for item in missing if item in pinned_libraries],
                    pins,
                    prepared,
                    core_version=core_version,
                    preserved_dists=preserved_map or None,
                )
            if retry is None and not targets:
                remove_tree(prepared, missing_ok=True)
                prepared.mkdir()
                retry = CoreCompat(ok=True)
            if retry is None:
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
