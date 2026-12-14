"""业务就绪前必须可用的插件：core、存量配置引用的专项（含版本下限）与本批操作要求的插件。

缺任何一个都按「插件加载」阶段结算启动失败，并给出有上限的缺包清单；受管启动只校验，
补包交给 Runtime 的插件批次，不在业务进程内安装。
"""

from __future__ import annotations

import json
import os
import site
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from importlib import metadata as importlib_metadata
from pathlib import Path
from typing import Any

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from app.core.business_readiness import (
    REQUIRED_PLUGIN_MISSING,
    BusinessStartupError,
    MissingPlugin,
    RequiredPluginSource,
)
from app.core.operation_restore import ULID, check_location
from app.plugin.types import CORE_PLUGIN_NAME, PluginCodeDrift, PluginState
from app.utils import get_logger

logger = get_logger("插件管理")


@dataclass(frozen=True)
class RequiredPlugin:
    """一个必需插件；本批要求只给发行包名，插件 ID 由注册表反查。"""

    plugin_name: str | None
    package_name: str | None
    specifier: SpecifierSet | None
    source: RequiredPluginSource


def managed_plugin_environment() -> bool:
    """受管操作或受管 venv：插件集合由 Runtime 批次决定，业务进程不得自行装包。"""
    from app.plugin.uv.environment import (
        active_plugin_discovery_mode,
        in_managed_operation,
    )

    return in_managed_operation() or active_plugin_discovery_mode() == "managed_venv"


def read_operation_requirements(data_root: Path) -> list[str]:
    """读取当前受管操作交给 Runtime 求解的插件需求；没有操作或本批没有求解输入时为空。

    求解输入属于另一操作或无法解析时失败关闭：本批要求说不清，就不能声称业务就绪。
    """
    operation_id = os.getenv("AUTO_MAS_OPERATION_ID")
    if not operation_id or os.getenv("AUTO_MAS_RESTORE_MANIFEST"):
        # 回退恢复带同一操作编号启动换回的旧环境，失败批次的要求不再适用。
        return []
    if not ULID.fullmatch(operation_id):
        raise BusinessStartupError("plugin_load", "受管操作编号无效，无法核对本批插件")
    # 受管启动由 Runtime 注入 AUTO_MAS_APP_ROOT。非受管启动走不到这里（没有操作编号），
    # 回落到 data_root 只为让直接调用者在测试与本地排查时有确定路径，不代表有求解输入。
    app_root = Path(os.getenv("AUTO_MAS_APP_ROOT", str(data_root)))
    path = (
        app_root / "runtime-state" / "operations" / operation_id / "solver-input.json"
    )
    try:
        # 与 active.json、回退归档同一位置校验：路径或任一上级是符号链接、联接时拒读。
        check_location(path)
        document: Any = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as error:
        raise BusinessStartupError(
            "plugin_load", f"无法读取本批插件要求：{type(error).__name__}"
        ) from error
    requirements = document.get("requirements") if isinstance(document, dict) else None
    if (
        not isinstance(document, dict)
        or document.get("operationId") != operation_id
        or not isinstance(requirements, list)
        or not all(isinstance(item, str) for item in requirements)
    ):
        raise BusinessStartupError("plugin_load", "本批插件要求与当前操作不一致")
    return list(requirements)


def collect_required_plugins(
    config_path: Path, *, operation_requirements: Iterable[str]
) -> list[RequiredPlugin]:
    """汇总必需插件：core、存量托管与计划引用的专项、已配置游戏的适配插件、本批要求。

    同一插件多处要求时分别列出、各自按来源核对，缺包清单再按发行包合并。
    """
    from app.core.config.upgrade import (
        _minimum_version,
        adapter_plugin_types,
        configured_game_plugins,
        required_adapter_plugins,
    )

    required = [RequiredPlugin(CORE_PLUGIN_NAME, None, None, "core")]
    try:
        referenced = required_adapter_plugins(config_path)
    except Exception:
        # 与启动下限一致：读不了配置按没有处理，损坏留给配置激活按迁移失败暴露。
        logger.opt(exception=True).debug("读取存量配置引用的专项插件失败，跳过核对")
        referenced = {}
    for name, package in referenced.items():
        if not adapter_plugin_types(name):
            # HSR 引擎按托管里填的路径推断，不接手托管类型，缺了也不妨碍配置激活。
            continue
        minimum = _minimum_version(name)
        required.append(
            RequiredPlugin(
                name,
                package,
                SpecifierSet(f">={minimum}") if minimum is not None else None,
                "config",
            )
        )
    try:
        games = configured_game_plugins(config_path)
    except Exception:
        logger.opt(exception=True).debug("读取已配置游戏的适配插件失败，跳过核对")
        games = {}
    for name, package in games.items():
        # 游戏类型由适配插件登记，缺了游戏集合无法激活，与专项同按存量配置要求。
        minimum = _minimum_version(name)
        required.append(
            RequiredPlugin(
                name,
                package,
                SpecifierSet(f">={minimum}") if minimum is not None else None,
                "config",
            )
        )
    for text in operation_requirements:
        try:
            requirement = Requirement(text)
        except InvalidRequirement as error:
            raise BusinessStartupError(
                "plugin_load", f"本批插件要求无法解析：{text[:100]}"
            ) from error
        if requirement.marker is not None and not requirement.marker.evaluate():
            continue
        required.append(
            RequiredPlugin(
                None,
                canonicalize_name(requirement.name),
                requirement.specifier or None,
                "operation",
            )
        )
    return required


def _installed_version(package: str) -> str | None:
    """本批要求里不是插件的发行包（如插件共用的库），按插件发现的同一范围查版本。

    受管 venv 只看它自己的 site-packages，与插件发现一致；普通启动沿用 ``sys.path``。
    """
    from app.plugin.uv.environment import active_plugin_discovery_mode

    if active_plugin_discovery_mode() == "managed_venv":
        found = importlib_metadata.distributions(
            name=package, path=site.getsitepackages()
        )
        dist = next(iter(found), None)
        return None if dist is None else dist.version
    try:
        return importlib_metadata.version(package)
    except importlib_metadata.PackageNotFoundError:
        return None


def _find(records: Iterable[Any], item: RequiredPlugin) -> Any | None:
    package = canonicalize_name(item.package_name) if item.package_name else None
    for record in records:
        if item.plugin_name is not None:
            if record.info.plugin_name == item.plugin_name:
                return record
        elif package and canonicalize_name(record.info.package_name or "") == package:
            return record
    return None


def _satisfies(specifier: SpecifierSet | None, version: str | None) -> bool:
    if specifier is None:
        return True
    if not version:
        return False
    try:
        # 与求解输入、uv 预检一致：已装的预发布版本照常按版本号比较。下限不放宽，
        # 0.1.4b1 仍低于 >=0.1.4；只是 0.2.0b1 这类高于下限的候选包不会被误判为不满足。
        return Version(version) in specifier.__class__(str(specifier), prereleases=True)
    except InvalidVersion:
        return False


def _check(
    item: RequiredPlugin, record: Any | None, load_errors: Mapping[str, str]
) -> MissingPlugin | None:
    """核对一项必需插件，满足时返回 None。

    版本下限只对 source 为 installed 的发行包核对：本地源码插件（开发态的
    plugins/ 与插件工程）的版本由源码自报，低于下限也不报 version_mismatch，
    这是开发态的有意行为。
    """

    def missing(
        reason: Any, *, version: str | None = None, error_type: str | None = None
    ) -> MissingPlugin:
        return MissingPlugin(
            plugin_name=item.plugin_name
            or (record.info.plugin_name if record is not None else None)
            or None,
            package_name=item.package_name
            or (record.info.package_name if record is not None else None)
            or None,
            required_version=str(item.specifier) if item.specifier else None,
            installed_version=version or None,
            reason=reason,
            source=item.source,
            error_type=error_type,
        )

    if record is None:
        if item.source == "operation" and item.package_name:
            # 本批要求也可能是插件共用的库：按当前环境的发行版判断。
            installed = _installed_version(item.package_name)
            if installed is None:
                return missing("not_installed")
            if _satisfies(item.specifier, installed):
                return None
            return missing("version_mismatch", version=installed)
        return missing("not_installed")
    info = record.info
    name = info.plugin_name or ""
    if (
        info.code_drift == PluginCodeDrift.PACKAGE_REMOVED
        and record._project_dir is None
    ):
        return missing("not_installed", version=info.version)
    if info.source == "installed" and not _satisfies(item.specifier, info.version):
        return missing("version_mismatch", version=info.version)
    if item.source == "operation":
        # 本批求解输入含全部未卸载插件（含停用项），只核对装上且版本满足；是否加载、
        # 启用由存量配置与 core 的要求决定，无关插件出错不拦就绪。
        return None
    if record._plugin_cls is None:
        return missing(
            "load_failed", version=info.version, error_type=load_errors.get(name)
        )
    if info.state != PluginState.ENABLED:
        if not info.enabled:
            return missing("disabled", version=info.version)
        return missing(
            "not_enabled", version=info.version, error_type=load_errors.get(name)
        )
    return None


def evaluate_required_plugins(
    required: Iterable[RequiredPlugin],
    records: Iterable[Any],
    *,
    load_errors: Mapping[str, str],
) -> list[MissingPlugin]:
    """逐项核对必需插件，返回没能就绪的部分。

    同一发行包被多处要求（例如存量配置与本批要求）时只保留先核对出的一项，
    按 core、存量配置、本批要求的顺序，修复页每个包只看到一次。
    """
    records = list(records)
    failures: list[MissingPlugin] = []
    seen: set[str] = set()
    for item in required:
        failure = _check(item, _find(records, item), load_errors)
        if failure is None:
            continue
        key = canonicalize_name(failure.package_name or failure.plugin_name or "")
        if key and key in seen:
            continue
        seen.add(key)
        failures.append(failure)
    return failures


def missing_plugins_error(missing: list[MissingPlugin]) -> BusinessStartupError:
    names = "、".join(
        item.plugin_name or item.package_name or "?" for item in missing[:5]
    )
    more = f" 等 {len(missing)} 个" if len(missing) > 5 else ""
    return BusinessStartupError(
        "plugin_load",
        f"缺少必需插件：{names}{more}",
        missing=missing,
        code=REQUIRED_PLUGIN_MISSING,
    )


async def enable_discovered_required_plugins(config_path: Path) -> None:
    """存量配置要求、本次启动才登记进注册表的插件，按旧档接手的方式加载并启用。

    原注册表里没有记录就没有用户的停用意图（例如注册表缺了这一条的 v2.3 旧档，补包后
    重启）；用户停用过的插件不在此列，照常按 disabled 报告。版本不满足或因低于下限
    本轮不启用的插件留给核对报告。加载或启用失败按插件汇总进缺包清单。
    """
    from app.core import Config, Plugin
    from app.core.config.upgrade import install_adapter_plugins

    if not Plugin.initialized or not Plugin.discovered_plugins:
        return
    records = list(Config.plugin_registry.values())
    targets: dict[str, str] = {}
    for item in collect_required_plugins(config_path, operation_requirements=()):
        name = item.plugin_name
        if (
            item.source != "config"
            or name not in Plugin.discovered_plugins
            or name in Plugin.held_back
            or name in targets
        ):
            continue
        record = _find(records, item)
        if (
            record is None
            or record.info.state == PluginState.ENABLED
            or record._project_dir is None
            or (
                record.info.source == "installed"
                and not _satisfies(item.specifier, record.info.version)
            )
        ):
            continue
        targets[name] = item.package_name or record.info.package_name
    if targets:
        await install_adapter_plugins(targets)


def ensure_required_plugins(config_path: Path, data_root: Path) -> None:
    """配置激活前确认必需插件均已加载并启用，否则按插件加载阶段失败。"""
    from app.core import Config, Plugin

    if not Plugin.initialized:
        # 调用方注入的运行时准备没有初始化插件管理器（初始化失败会先抛出），无从核对。
        return
    required = collect_required_plugins(
        config_path, operation_requirements=read_operation_requirements(data_root)
    )
    missing = evaluate_required_plugins(
        required, Config.plugin_registry.values(), load_errors=Plugin.startup_errors
    )
    if missing:
        raise missing_plugins_error(missing)
