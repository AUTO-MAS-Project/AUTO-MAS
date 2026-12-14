"""在线业务后端的联合求解输入快照组装。

将内存配置快照、首选镜像与站点目录解析保留在 ``app/core/plugin`` 层，
避免 ``app/api/plugin.py`` 直接拼装运行时状态，同时保持 ``app/plugin/runtime/solver_input.py``
严格零 ``app.core`` 导入供停机启动修复使用。
"""

from __future__ import annotations

import asyncio
import site as std_site
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from packaging.utils import canonicalize_name

from app.core import Config
from app.plugin.runtime.solver_input import (
    CatalogDisplayRecord,
    InstalledPluginRecord,
    SolverInputOut,
    SolverInputRequest,
    build_solver_input,
)


async def build_online_solver_input(request: SolverInputRequest) -> SolverInputOut:
    """在事件循环内原子快照内存状态，并调用共用只读构造内核生成求解输入。"""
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
            config_types=tuple(sorted(v for v in rec.info.config_types.values() if v)),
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
    try:
        result["baselineSdkVersion"] = version("auto-mas-core")
    except PackageNotFoundError:
        result["baselineSdkVersion"] = None
    return SolverInputOut.model_validate(result)
