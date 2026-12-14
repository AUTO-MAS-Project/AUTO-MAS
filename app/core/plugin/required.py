#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team

#   This file is part of AUTO-MAS.

#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of
#   the License, or (at your option) any later version.

#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty
#   of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See
#   the GNU Affero General Public License for more details.

#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.

#   Contact: DLmaster_361@163.com

"""业务就绪前必须可用的插件：core 与存量配置引用的专项、游戏适配插件（含版本下限）。

缺任何一个都按「插件加载」阶段结算启动失败，并给出有上限的缺包清单；受管启动只校验，
补包交给 Runtime 的插件批次，不在业务进程内安装。在线批次新装、尚未写进配置的插件
不在此列：导入失败由插件中心显示 fault_load。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from packaging.specifiers import SpecifierSet
from packaging.version import InvalidVersion, Version

from app.core.business_readiness import (
    REQUIRED_PLUGIN_MISSING,
    BusinessStartupError,
    MissingPlugin,
    RequiredPluginSource,
)
from app.plugin.types import CORE_PLUGIN_NAME, PluginCodeDrift, PluginState
from app.utils import get_logger

logger = get_logger("插件管理")


@dataclass(frozen=True)
class RequiredPlugin:
    """一个必需插件：插件 ID、发行包名与版本范围。"""

    plugin_name: str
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


def collect_required_plugins(config_path: Path) -> list[RequiredPlugin]:
    """汇总必需插件：core、存量托管与计划引用的专项、已配置游戏的适配插件。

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
    return required


def _find(records: Iterable[Any], item: RequiredPlugin) -> Any | None:
    for record in records:
        if record.info.plugin_name == item.plugin_name:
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
            plugin_name=item.plugin_name,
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

    同一插件被多处要求（例如托管与已配置游戏）时只保留先核对出的一项，
    修复页每个包只看到一次。
    """
    records = list(records)
    failures: list[MissingPlugin] = []
    seen: set[str] = set()
    for item in required:
        failure = _check(item, _find(records, item), load_errors)
        if failure is None:
            continue
        key = failure.plugin_name or ""
        if key and key in seen:
            continue
        seen.add(key)
        failures.append(failure)
    return failures


def missing_plugins_error(
    missing: list[MissingPlugin], *, note: str | None = None
) -> BusinessStartupError:
    """``note`` 是宿主自己写的提示（如「重启后生效」），附在摘要后，不放异常正文。"""
    names = "、".join(
        item.plugin_name or item.package_name or "?" for item in missing[:5]
    )
    more = f" 等 {len(missing)} 个" if len(missing) > 5 else ""
    return BusinessStartupError(
        "plugin_load",
        f"缺少必需插件：{names}{more}" + (f"；{note}" if note else ""),
        missing=missing,
        code=REQUIRED_PLUGIN_MISSING,
    )


async def enable_discovered_required_plugins(config_path: Path) -> None:
    """存量配置要求、由发现自动登记且尚未接手成功的插件，按旧档接手的方式加载并启用。

    自动登记的记录没有用户的停用意图（例如注册表缺了这一条的 v2.3 旧档，补包后重启；
    上次补到旧版本没接手成功，换包后再启动）。标记持久在注册表里，启用成功或用户在
    插件中心停用后清除；用户停用过的插件不在此列，照常按 disabled 报告。版本不满足或
    因低于下限本轮不启用的插件留给核对报告。加载或启用失败按插件汇总进缺包清单。
    """
    from app.core import Config, Plugin
    from app.core.config.upgrade import install_adapter_plugins

    if not Plugin.initialized:
        return
    records = list(Config.plugin_registry.values())
    targets: dict[str, str] = {}
    for item in collect_required_plugins(config_path):
        name = item.plugin_name
        if item.source != "config" or name in Plugin.held_back or name in targets:
            continue
        record = _find(records, item)
        if (
            record is None
            or not record.info.auto_registered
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


def ensure_required_plugins(config_path: Path) -> None:
    """配置激活前确认必需插件均已加载并启用，否则按插件加载阶段失败。"""
    from app.core import Config, Plugin

    if not Plugin.initialized:
        # 调用方注入的运行时准备没有初始化插件管理器（初始化失败会先抛出），无从核对。
        return
    missing = evaluate_required_plugins(
        collect_required_plugins(config_path),
        Config.plugin_registry.values(),
        load_errors=Plugin.startup_errors,
    )
    if missing:
        raise missing_plugins_error(missing)
