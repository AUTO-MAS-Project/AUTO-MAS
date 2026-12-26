"""宿主确定插件环境，执行器只从本轮授权快照选择分析所需的入口。"""

import sysconfig
from pathlib import Path

from pydantic import BaseModel, ValidationError

from .contracts import (
    PipelineSpec,
    PluginSourceRoot,
    WorkerFactorySpec,
    WorkerImportPlan,
)
from .session import SessionOpenError

_HOST_BUILTIN_PACKAGES = frozenset({"app", "auto_mas_core"})


class PluginImportCatalog(BaseModel, frozen=True):
    sdk_root: str
    dependency_root: str
    sources: tuple[PluginSourceRoot, ...]
    installed: tuple[str, ...]
    restricted: bool = True


def capture_catalog(
    sources: tuple[PluginSourceRoot, ...],
    installed: tuple[str, ...],
    *,
    restricted: bool = True,
) -> PluginImportCatalog | None:
    from app.core.config import Config
    from app.plugin.uv.environment import active_plugin_discovery_mode

    try:
        # site_dir 即使不激活也可能恢复旧目录或建目录。只读取当前布局。
        dependencies = (
            Path(sysconfig.get_path("purelib"))
            if active_plugin_discovery_mode() == "managed_venv"
            else Config.plugins_path / "pypi" / "site-packages"
        )
        return PluginImportCatalog(
            sdk_root=str(Config.source_path / "plugins" / "auto_mas_core" / "src"),
            dependency_root=str(dependencies.resolve()),
            sources=sources,
            installed=installed,
            restricted=restricted,
        )
    except (OSError, ValueError, RuntimeError):
        return None


def host_catalog(
    names: frozenset[str] | None = None,
) -> PluginImportCatalog | None:
    from app.core.config import Config

    sources = []
    installed = []
    for record in Config.plugin_registry.values():
        name = record.info.import_name
        if not name or record._plugin_cls is None or record._project_dir is None:
            continue
        if names is not None and name not in names:
            continue
        if record.info.source == "local":
            try:
                root = str(record._project_dir.resolve())
            except (OSError, ValueError, RuntimeError):
                return None
            sources.append(PluginSourceRoot(name=name, import_root=root))
        else:
            installed.append(name)
    return capture_catalog(tuple(sources), tuple(installed), restricted=False)


def restore_catalog(payload: object) -> PluginImportCatalog | None:
    if payload is None:
        return None
    try:
        catalog = PluginImportCatalog.model_validate(payload)
    except ValidationError:
        return None
    roots = (
        catalog.sdk_root,
        catalog.dependency_root,
        *(entry.import_root for entry in catalog.sources),
    )
    if not catalog.restricted or any(not Path(root).is_absolute() for root in roots):
        return None
    return catalog


def referenced_packages(config: PipelineSpec) -> frozenset[str]:
    # PipelineSpec 已按 prepare_report 筛掉不参与本轮分析的归并器。
    refs = list(config.functions)
    if config.preprocess:
        refs.append(config.preprocess)
    if post := config.postprocess:
        refs.append(post.factory if isinstance(post, WorkerFactorySpec) else post)
    refs.extend(
        spec.factory for spec in (config.source, config.sink, config.processor) if spec
    )
    return frozenset(ref.module.partition(".")[0] for ref in refs)


def resolve_import_plan(
    names: frozenset[str], catalog: PluginImportCatalog | None
) -> WorkerImportPlan | None:
    if not names:
        return None
    if catalog is None:
        raise SessionOpenError("本轮插件导入环境不可用")
    sources = tuple(source for source in catalog.sources if source.name in names)
    local = {source.name for source in sources}
    if len(local) != len(sources):
        raise SessionOpenError("本轮插件源码入口冲突")
    allowed = local | set(catalog.installed) | _HOST_BUILTIN_PACKAGES
    if catalog.restricted and names.difference(allowed):
        raise SessionOpenError("日志分析引用了本轮未授权的插件")
    if (
        not sources
        and names.isdisjoint(catalog.installed)
        and "auto_mas_core" not in names
    ):
        # 宿主应用内模块或标准库无需注入插件依赖路径。
        return None
    return WorkerImportPlan(
        sdk_root=catalog.sdk_root,
        dependency_root=catalog.dependency_root,
        sources=sources,
    )
