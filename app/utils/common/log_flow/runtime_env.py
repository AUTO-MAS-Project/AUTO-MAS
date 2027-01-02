"""插件导入目录的查询与解析。运行环境由宿主或执行器装配，本模块不依赖应用层。"""

import sys
import sysconfig
from collections.abc import Callable, Iterator
from contextlib import contextmanager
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


type CatalogProvider = Callable[[frozenset[str] | None], PluginImportCatalog | None]

_catalog_provider: CatalogProvider | None = None


def set_catalog_provider(provider: CatalogProvider | None) -> None:
    """注册当前进程的插件导入目录查询入口。"""
    global _catalog_provider
    _catalog_provider = provider


@contextmanager
def bind_catalog_provider(provider: CatalogProvider | None) -> Iterator[None]:
    """在上下文内临时替换插件导入目录查询入口，退出时恢复原提供方。"""
    global _catalog_provider
    previous = _catalog_provider
    _catalog_provider = provider
    try:
        yield
    finally:
        _catalog_provider = previous


def plugin_import_catalog(
    names: frozenset[str] | None = None,
) -> PluginImportCatalog | None:
    """通过当前进程已装配的入口查询插件导入目录。"""
    if _catalog_provider is None:
        return None
    return _catalog_provider(names)


def capture_catalog(
    sources: tuple[PluginSourceRoot, ...],
    installed: tuple[str, ...],
    *,
    sdk_root: Path | str,
    restricted: bool = True,
) -> PluginImportCatalog | None:
    try:
        dependencies = Path(sysconfig.get_path("purelib"))
        return PluginImportCatalog(
            sdk_root=str(sdk_root),
            dependency_root=str(dependencies.resolve()),
            sources=sources,
            installed=installed,
            restricted=restricted,
        )
    except (OSError, ValueError, RuntimeError):
        return None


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


def resolve_process_import_plan(names: frozenset[str]) -> WorkerImportPlan | None:
    """解析当前进程的日志分析导入计划；未装配目录提供方时放行纯宿主/标准库引用。"""
    if not names:
        return None
    if _catalog_provider is None:
        if names.issubset(frozenset({"app"}) | sys.stdlib_module_names):
            return None
        raise SessionOpenError("本轮插件导入环境不可用")
    return resolve_import_plan(names, _catalog_provider(names))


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
