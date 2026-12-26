"""在线业务后端的联合求解输入快照组装。

将内存配置快照、首选镜像与站点目录解析保留在 ``app/core/plugin`` 层，
避免 ``app/api/plugin.py`` 直接拼装运行时状态，同时保持 ``app/plugin/runtime/solver_input.py``
严格零 ``app.core`` 导入供停机启动修复使用。
"""

from __future__ import annotations

import asyncio
import os
import site as std_site
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

from packaging.utils import canonicalize_name

from app.config import UiVisibility
from app.core import Config
from app.core.plugin import Plugin
from app.plugin.runtime.solver_input import (
    CatalogDisplayRecord,
    InstalledPluginRecord,
    SolverInputError,
    SolverInputRequest,
    build_solver_input,
)
from app.plugin.types import PluginCodeDrift, restricted_plugin_names
from app.utils.common.supervision import is_supervised


async def build_online_solver_input(request: SolverInputRequest) -> dict[str, Any]:
    """在事件循环内原子快照内存状态，并调用共用只读构造内核生成求解输入。"""
    if request.onlineBatchApply:
        _check_batch_selection(request)
    installed_records = [
        InstalledPluginRecord(
            plugin_name=rec.info.plugin_name,
            package_name=canonicalize_name(rec.info.package_name)
            if rec.info.package_name
            else "",
            version=rec.info.version,
            source=rec.info.source,
            enabled=rec.info.enabled,
            code_drift=rec.info.code_drift.value,
            import_name=rec.info.import_name,
            requires_dist=tuple(rec.info.requires_dist),
            requires=tuple(rec.info.requires),
            display_name_i18n=dict(rec.info.display_name_i18n),
            description_i18n=dict(rec.info.description_i18n),
            tags_i18n={k: tuple(v) for k, v in rec.info.tags_i18n.items()},
            config_types=dict(rec.info.config_types),
        )
        for rec in Config.plugin_registry.values()
    ]
    catalog_display = [
        CatalogDisplayRecord(
            plugin_name=meta.info.plugin_name,
            package_name=canonicalize_name(meta.info.package_name)
            if meta.info.package_name
            else "",
            version=meta.info.version,
            requires_dist=tuple(meta.info.requires_dist),
            display_name_i18n=dict(meta.info.display_name_i18n),
            description_i18n=dict(meta.info.description_i18n),
            tags_i18n={k: tuple(v) for k, v in meta.info.tags_i18n.items()},
        )
        for meta in Config.plugin_catalog.values()
    ]
    preferred_mirror = (
        None
        if request.sources is not None
        else (Config.setting.uv.preferred_mirror or "")
    )
    legacy_plugins_site = Config.plugins_path / "pypi" / "site-packages"
    host_sites = tuple(Path(p) for p in std_site.getsitepackages())

    result = await asyncio.to_thread(
        build_solver_input,
        request,
        installed_records=installed_records,
        catalog_display=catalog_display,
        config_dir=Config.config_path,
        legacy_plugins_site_dir=legacy_plugins_site,
        repo_root=Config.source_path,
        host_site_dirs=host_sites,
        preferred_mirror=preferred_mirror,
    )
    if request.onlineBatchApply:
        protected = restricted_plugin_names()
        for plugin in result.get("plugins", ()):
            if plugin["pluginName"] in protected:
                plugin["protected"] = True
            if plugin.get("action") == "uninstall" and any(
                plugin["affectedData"].get(key, 0) for key in ("scripts", "plans")
            ):
                raise SolverInputError(
                    "UNINSTALL_CONFIG_IN_USE",
                    f"{plugin['displayName']} 仍被现有托管或计划使用，不能只移除插件包",
                )
    # 受管环境直接加载源码里的 Core，热更和整包升级也可能没有 dist-info。
    loaded_sdk = Plugin.core_sdk_version
    if request.onlineBatchApply or (
        request.operationKind in ("same_sdk_hot_update", "full_upgrade") and loaded_sdk
    ):
        result["baselineSdkVersion"] = loaded_sdk
    else:
        try:
            result["baselineSdkVersion"] = version("auto-mas-core")
        except PackageNotFoundError:
            result["baselineSdkVersion"] = None
    return result


def _check_batch_selection(request: SolverInputRequest) -> None:
    from app.mystery.gate import is_unlocked

    if request.operationKind != "online_plugin_batch":
        raise SolverInputError("INVALID_REQUEST", "仅在线插件批次可使用市场选择")
    # 插件批次不切换源码，不能用另一提交的 SDK 和宿主锁变更现役环境。
    expected = os.getenv("AUTO_MAS_EXPECTED_COMMIT") if is_supervised() else None
    if expected and request.target.targetSourceCommit != expected:
        raise SolverInputError("SOURCE_MISMATCH", "当前源码已变化，请重启后重新预览")
    for change in request.requestedInstalls:
        entry = (
            Config.plugin_catalog.get(change.catalogUid) if change.catalogUid else None
        )
        if (
            entry is None
            or str(entry.uid) != change.catalogUid
            or entry.info.plugin_name != change.pluginName
            or canonicalize_name(entry.info.package_name)
            != canonicalize_name(change.packageName)
            or entry.info.version != change.version
            or entry._vis_install() != UiVisibility.SHOW
            or (
                entry.info.plugin_name in restricted_plugin_names()
                and not is_unlocked()
            )
        ):
            raise SolverInputError(
                "CATALOG_SELECTION_CHANGED",
                "市场条目已变化或当前不可安装，请刷新后重选",
            )
        change.requiresDist = list(entry.info.requires_dist)
    if not request.confirmedUninstalls:
        return
    for name in request.confirmedUninstalls:
        record = Config.plugin_registry.by_name(name)
        if (
            record is None
            or name in restricted_plugin_names()
            or record.info.code_drift == PluginCodeDrift.PACKAGE_REMOVED
            or record._vis_uninstall() != UiVisibility.SHOW
        ):
            raise SolverInputError(
                "UNINSTALL_SELECTION_CHANGED", f"{name} 当前不可卸载，请重选"
            )
        kinds = record.info.config_types
        collections = (
            ("script", Config.ScriptConfig),
            ("plan", Config.PlanConfig),
        )
        if any(
            kinds.get(kind) == type(item).__name__
            for kind, collection in collections
            for item in collection.values()
        ):
            raise SolverInputError(
                "UNINSTALL_CONFIG_IN_USE",
                f"{name} 仍被现有配置引用。请先通过停用或配置页处理相关配置，再重新预览",
            )
