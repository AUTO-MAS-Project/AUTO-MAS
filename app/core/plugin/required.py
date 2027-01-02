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

"""业务就绪前必须可用的插件：core 与存量配置引用的专项、游戏和工具插件（含版本下限）。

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
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from app.core.business_readiness import (
    REQUIRED_PLUGIN_MISSING,
    BusinessStartupError,
    MissingPlugin,
    MissingPluginReason,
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
    batch_version: Version | None = None
    require_enabled: bool = True


def _selected_plugins(config_path: Path) -> list[RequiredPlugin]:
    """本次明确安装或升级的插件须按目标锁加载，市场展示版本仅标识原选择。"""
    from app.core import Config
    from app.core.operation_restore import verifying_plugin_batch

    operation = verifying_plugin_batch(config_path.parent)
    if not operation:
        rollback = verifying_plugin_batch(config_path.parent, rollback=True)
        running = (
            (rollback or {})
            .get("pluginBatch", {})
            .get("lifecycle", {})
            .get("running", {})
        )
        restored = []
        for name, prior in running.items():
            if prior.get("uid"):
                record = Config.plugin_registry.by_name(name)
                if record is None or str(record.uid) != prior["uid"]:
                    raise ValueError(f"回退后原插件身份已变 {name}")
            restored.append(
                RequiredPlugin(name, prior["package"], None, Version(prior["version"]))
            )
        return restored
    if not operation.get("pluginBatch"):
        return []
    selected = operation["pluginBatch"]["selection"]["installs"]
    lifecycle = operation["pluginBatch"].get("lifecycle", {})
    if not selected and not lifecycle:
        return []
    pins = {
        canonicalize_name(pin["packageName"]): Version(pin["version"])
        for pin in operation["candidate"]["pluginPins"]
    }
    enabled = {
        item["pluginName"]
        for item in operation["failureEvidence"]["choices"]
        if item.get("enabled")
    }
    if lifecycle:
        enabled.update(name for name, wanted in lifecycle["enabled"].items() if wanted)
        selected = list(selected)
        names = {item["pluginName"] for item in selected}
        changed = {
            item["name"] for item in lifecycle["items"] if item["action"] != "unload"
        }
        for entry in operation["failureEvidence"]["choices"]:
            name = entry["pluginName"]
            if (
                name not in names
                and (name in enabled or name in changed)
                and canonicalize_name(entry["packageName"]) in pins
            ):
                selected.append(entry)
        for name in lifecycle.get("disabled", []):
            record = Config.plugin_registry.by_name(name)
            if record and (
                record.info.enabled or record.info.state == PluginState.ENABLED
            ):
                raise ValueError(f"用户停用的插件被意外启用 {name}")
        for action in lifecycle["items"]:
            record = Config.plugin_registry.by_name(action["name"])
            if action["action"] == "unload" and record is not None:
                raise ValueError(f"卸载项仍有登记 {action['name']}")
            if (
                action["action"] in ("restore", "reload", "cascade")
                and record
                and str(record.uid) != action["uid"]
            ):
                raise ValueError(f"批次插件身份已变 {action['name']}")
    return [
        RequiredPlugin(
            item["pluginName"],
            item["packageName"],
            None,
            batch_version=pins[canonicalize_name(item["packageName"])],
            require_enabled=item["pluginName"] in enabled,
        )
        for item in selected
    ]


def collect_required_plugins(config_path: Path) -> list[RequiredPlugin]:
    """汇总必需插件：core、存量托管与计划引用的专项、已配置游戏和工具的插件。

    同一插件多处要求时分别列出，缺包清单按插件 ID 去重。
    """
    from app.core.config.upgrade import (
        _minimum_version,
        adapter_plugin_types,
        configured_game_plugins,
        configured_tool_plugins,
        required_adapter_plugins,
    )

    required = [RequiredPlugin(CORE_PLUGIN_NAME, None, None)]

    def add(name: str, package: str | None) -> None:
        minimum = _minimum_version(name)
        required.append(
            RequiredPlugin(
                name,
                package,
                SpecifierSet(f">={minimum}") if minimum is not None else None,
            )
        )

    try:
        referenced = required_adapter_plugins(config_path)
    except Exception:
        # 与启动下限一致：读不了配置按没有处理，损坏留给配置激活按迁移失败暴露。
        logger.opt(exception=True).debug("读取存量配置引用的专项插件失败，跳过核对")
        referenced = {}
    for name, package in referenced.items():
        if not adapter_plugin_types(name):
            # 只有接手配置类型的插件才是激活该配置的前置条件。
            continue
        add(name, package)

    # 游戏和工具的配置类型都由插件登记。分别读取，损坏的配置交给对应集合激活时报错。
    for label, collect in (
        ("游戏", configured_game_plugins),
        ("工具", configured_tool_plugins),
    ):
        try:
            owners = collect(config_path)
        except Exception:
            logger.opt(exception=True).debug(f"读取已配置{label}的插件失败，跳过核对")
            continue
        for name, owner_package in owners.items():
            add(name, owner_package)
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


def installed_version(record: Any | None) -> str | None:
    """注册表现有记录实际装着的版本；来源已撤或没有工程目录时为空。"""
    if (
        record is None
        or record._project_dir is None
        or record.info.code_drift == PluginCodeDrift.PACKAGE_REMOVED
    ):
        return None
    return record.info.version or None


def build_missing_plugin(
    plugin_name: str,
    package_name: str | None,
    reason: MissingPluginReason,
    *,
    record: Any | None = None,
    error_type: str | None = None,
) -> MissingPlugin:
    """统一构造缺包项：补全发行包名、当前已装版本与异常类型名。"""
    return MissingPlugin(
        plugin_name=plugin_name,
        package_name=(
            package_name
            or (record.info.package_name if record is not None else None)
            or None
        ),
        installed_version=installed_version(record),
        reason=reason,
        error_type=error_type,
    )


def _check(
    item: RequiredPlugin, record: Any | None, load_errors: Mapping[str, str]
) -> MissingPlugin | None:
    """核对一项必需插件，满足时返回 None。

    版本下限只对 source 为 installed 的发行包核对：本地源码插件（开发态的
    plugins/ 与插件工程）的版本由源码自报，低于下限也不报 version_mismatch，
    这是开发态的有意行为。
    """
    if record is None:
        return build_missing_plugin(
            item.plugin_name, item.package_name, "not_installed"
        )
    info = record.info
    name = info.plugin_name or ""
    if (
        info.code_drift == PluginCodeDrift.PACKAGE_REMOVED
        and record._project_dir is None
    ):
        return build_missing_plugin(
            item.plugin_name, item.package_name, "not_installed", record=record
        )
    if info.source == "installed" and not _satisfies(item.specifier, info.version):
        return build_missing_plugin(
            item.plugin_name, item.package_name, "version_mismatch", record=record
        )
    if item.batch_version is not None:
        try:
            current = Version(info.version or "")
        except InvalidVersion:
            current = None
        if (
            info.source != "installed"
            or canonicalize_name(info.package_name or "")
            != canonicalize_name(item.package_name or "")
            or current != item.batch_version
        ):
            return build_missing_plugin(
                name, item.package_name, "version_mismatch", record=record
            )
    error_type = load_errors.get(name)
    if record._plugin_cls is None or (item.batch_version is not None and error_type):
        return build_missing_plugin(
            item.plugin_name,
            item.package_name,
            "load_failed",
            record=record,
            error_type=error_type,
        )
    if (
        not item.require_enabled
        and not info.enabled
        and info.state == PluginState.DISABLED
    ):
        return None
    if info.state != PluginState.ENABLED:
        # 自动登记且尚未接手成功的记录没有用户停用意图，启用失败归 not_enabled；
        # 只有用户明确停用的记录才报 disabled。
        if not info.enabled and not info.auto_registered:
            return build_missing_plugin(
                item.plugin_name, item.package_name, "disabled", record=record
            )
        return build_missing_plugin(
            item.plugin_name,
            item.package_name,
            "not_enabled",
            record=record,
            error_type=error_type,
        )
    return None


def preload_missing_plugins(
    config_path: Path, records: Iterable[Any]
) -> list[MissingPlugin]:
    """导入前只按注册表核对缺包与版本下限，不判断加载或启用状态。

    低于迁移期下限的旧档在导入前中止时，用它一并列出其他尚未安装或版本不符的必需插件。
    """
    records = list(records)
    missing: list[MissingPlugin] = []
    seen: set[str] = set()
    for item in collect_required_plugins(config_path):
        if item.plugin_name in seen:
            continue
        record = _find(records, item)
        if record is None or (
            record.info.code_drift == PluginCodeDrift.PACKAGE_REMOVED
            and record._project_dir is None
        ):
            reason: MissingPluginReason = "not_installed"
        elif record.info.source == "installed" and not _satisfies(
            item.specifier, record.info.version
        ):
            reason = "version_mismatch"
        else:
            continue
        seen.add(item.plugin_name)
        missing.append(
            build_missing_plugin(
                item.plugin_name, item.package_name, reason, record=record
            )
        )
    return missing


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
    """存量配置要求、由发现自动登记且尚未接手成功的插件，直接启用已加载的记录。

    自动登记的记录没有用户的停用意图（例如注册表缺了这一条的 v2.3 旧档，补包后重启；
    上次补到旧版本没接手成功，换包后再启动）。标记持久在注册表里，启用成功或用户在
    插件中心停用后清除；用户停用过的插件不在此列，照常按 disabled 报告。版本不满足、
    加载失败或因低于下限本轮不启用的插件留给核对报告；启用失败只记启动摘要，不提前
    抛出，由同一轮必需插件核对一次性汇总全部缺包。
    """
    from app.core import Config, Plugin

    if not Plugin.initialized:
        return
    records = list(Config.plugin_registry.values())
    seen: set[str] = set()
    for item in collect_required_plugins(config_path):
        name = item.plugin_name
        if name == CORE_PLUGIN_NAME or name in Plugin.held_back or name in seen:
            continue
        seen.add(name)
        record = _find(records, item)
        if (
            record is None
            or not record.info.auto_registered
            or record._plugin_cls is None
            or record.info.state == PluginState.ENABLED
            or (
                record.info.source == "installed"
                and not _satisfies(item.specifier, record.info.version)
            )
        ):
            continue
        try:
            await Plugin.enable(record)
        except Exception as error:
            logger.opt(exception=True).warning(f"接手自动登记的必需插件失败: {name}")
            Plugin._remember_startup_error(record, error)


def ensure_required_plugins(config_path: Path) -> None:
    """配置激活前确认必需插件均已加载并启用，否则按插件加载阶段失败。"""
    from app.core import Config, Plugin

    if not Plugin.initialized:
        # 调用方注入的运行时准备没有初始化插件管理器（初始化失败会先抛出），无从核对。
        return
    missing = evaluate_required_plugins(
        [*collect_required_plugins(config_path), *_selected_plugins(config_path)],
        Config.plugin_registry.values(),
        load_errors=Plugin.startup_errors,
    )
    if missing:
        sdk_mismatches = getattr(Plugin, "startup_sdk_mismatches", ())
        note = (
            "本地 plugins/ 中有插件与当前宿主 SDK 版本不一致（BASE-S03），"
            "请更新对应插件仓库，或运行 python scripts/plugin_compliance_check.py --dev --mode dev-preflight 查看明细"
            if any(item.plugin_name in sdk_mismatches for item in missing)
            else None
        )
        raise missing_plugins_error(missing, note=note)
