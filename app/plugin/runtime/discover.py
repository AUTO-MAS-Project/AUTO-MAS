"""插件发行版和本地工程发现。"""

from __future__ import annotations

import asyncio
import importlib
import importlib.metadata as importlib_metadata
import pkgutil
import site
import tomllib
from dataclasses import dataclass
from pathlib import Path

from packaging.utils import canonicalize_name
from pyproject_metadata import StandardMetadata

from app.config import config_manager
from app.core.config import Config
from app.models.config import PluginRecord
from app.utils import get_logger
from app.utils.common.io import read_file

from ..types import (
    CORE_DISTRIBUTION_NAME,
    LOCAL_LIBRARY_TAG,
    MARKET_GATE_TAG,
    PluginCodeDrift,
    SourceChange,
)
from .dev_selection import is_ignored_plugin_dir
from .markers import (
    PluginMarker,
    detect_plugin_marker,
    scan_plugin_markers,
)
from .metadata import distribution_import_name, parse_to_plugin_record

logger = get_logger("插件发现")

_DISCOVERY_INFO_KEYS = (
    "plugin_name",
    "package_name",
    "version",
    "docs_url",
    "homepage",
    "repository",
    "author",
    "license",
    "requires_dist",
    "display_name_i18n",
    "description_i18n",
    "tags_i18n",
    "import_name",
    "source",
    "is_local",
    "is_core",
)
# 锁顺序硬约束：Manager._busy → refresh_lock；发现阶段不得反向获取 _busy。
refresh_lock = asyncio.Lock()


@dataclass(frozen=True)
class RefreshScope:
    """变化工程及代码标记；发现始终检查完整候选，避免增量刷新绕过冲突校验。"""

    changes: tuple[SourceChange, ...] | None = None


def _build_record(
    marker: PluginMarker,
    meta: object,
    *,
    import_name: str,
    project_dir: Path,
) -> PluginRecord | None:
    record = parse_to_plugin_record(meta, import_name=import_name, marker=marker)
    if record is not None:
        record._project_dir = project_dir
    return record


async def _parse_installed_package(
    dist: importlib_metadata.Distribution,
    marker: PluginMarker,
) -> PluginRecord | None:
    """按已安装发行包定位导入根目录，生成待加载注册记录。"""
    import_name = distribution_import_name(dist)
    if not import_name:
        raise ValueError("发行版缺少 top-level 导入名")
    load_search_root = Path(str(dist.locate_file("."))).resolve()
    package_dir = load_search_root / import_name
    if not load_search_root.is_dir() or not (package_dir / "__init__.py").is_file():
        raise ValueError(f"无法定位普通插件包: {package_dir}")
    return _build_record(
        marker, dist.metadata, import_name=import_name, project_dir=load_search_root
    )


async def _parse_source_package(
    path: Path, marker: PluginMarker
) -> PluginRecord | None:
    """检查本地插件目录结构，按项目声明的实际版本生成待加载记录。"""
    if not path.is_dir() or is_ignored_plugin_dir(path.name):
        return None
    pyproject, src = path / "pyproject.toml", path / "src"
    if not pyproject.is_file() or not src.is_dir():
        raise ValueError("缺少 pyproject.toml 或 src/")
    data = read_file(pyproject)
    if not isinstance(data, dict):
        raise ValueError("pyproject 不是表")
    if path.resolve() == (Config.source_path / "plugins" / "auto_mas_core").resolve():
        from app.plugin.uv.precheck import host_dependencies

        data["project"]["dependencies"] = host_dependencies()
        data["project"].pop("dynamic", None)
    tops = [name for _, name, _ in pkgutil.iter_modules([str(src)])]
    if len(tops) != 1:
        raise ValueError(f"src 顶层模块不唯一: {tops!r}")
    package_dir = src / tops[0]
    if not package_dir.is_dir() or not (package_dir / "__init__.py").is_file():
        raise ValueError(f"无法定位普通插件包: {package_dir}")
    metadata = StandardMetadata.from_pyproject(data, project_dir=path)
    if metadata.version is None:
        raise ValueError("pyproject 缺少 version")
    return _build_record(
        marker,
        metadata.as_rfc822(),
        import_name=tops[0],
        project_dir=src.resolve(),
    )


def _local_plugin_markers() -> list[PluginMarker]:
    allowed = {project.resolve() for project in _source_projects()}
    markers: dict[Path, PluginMarker] = {}
    for root in (Config.plugins_path, Config.source_path / "plugins"):
        for marker in scan_plugin_markers(root):
            if marker.source != "local":
                continue
            path = marker.path.resolve()
            if path in allowed:
                markers[path] = marker
    return sorted(markers.values(), key=lambda item: str(item.path.resolve()))


def _source_projects() -> set[Path]:
    from .dev_selection import iter_local_project_dirs

    return {
        project.resolve()
        for project in iter_local_project_dirs(
            (Config.plugins_path, Config.source_path / "plugins")
        )
    }


def local_libraries() -> list[Path]:
    """本地源码库的工程目录：与本地插件同一扫描范围，keywords 带库标记、不带插件标记。

    库不进插件注册表；它参与依赖求解（自身不装进共享环境），``src`` 加入导入路径。
    """
    libraries: list[Path] = []
    for child in sorted(_source_projects()):
        if not child.is_dir() or is_ignored_plugin_dir(child.name):
            continue
        pyproject, src = child / "pyproject.toml", child / "src"
        if not pyproject.is_file() or not src.is_dir():
            continue
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.debug(f"解析本地库失败: {child}: {exc}")
            continue
        project = data.get("project")
        if not isinstance(project, dict):
            logger.warning(f"本地库 project 不是表，已忽略: {child}")
            continue
        keywords = project.get("keywords") or []
        if not isinstance(keywords, list) or not all(
            isinstance(item, str) for item in keywords
        ):
            logger.warning(f"本地库 keywords 必须是字符串列表，已忽略: {child}")
            continue
        if LOCAL_LIBRARY_TAG not in keywords or MARKET_GATE_TAG in keywords:
            continue
        tops = [name for _, name, _ in pkgutil.iter_modules([str(src)])]
        if len(tops) != 1 or not (src / tops[0] / "__init__.py").is_file():
            logger.warning(f"本地库 src 下须恰好一个普通包，已忽略: {child}")
            continue
        libraries.append(child)
    return libraries


async def refresh(
    *, scope: RefreshScope | None = None, installed_path: Path | None = None
) -> None:
    """发现插件元数据并统一应用到注册表，不导入插件代码。"""
    importlib.invalidate_caches()
    importlib_metadata.MetadataPathFinder.invalidate_caches()
    scope = scope or RefreshScope()
    async with refresh_lock:
        registry = Config.plugin_registry
        candidates: list[PluginRecord] = []
        seen_paths: set[Path] = set()
        from ..uv.environment import active_plugin_discovery_mode

        managed = active_plugin_discovery_mode() == "managed_venv"
        distributions = (
            importlib_metadata.distributions(path=site.getsitepackages())
            if managed
            else importlib_metadata.distributions()
            if installed_path is None
            else importlib_metadata.distributions(
                path=[str(installed_path), *site.getsitepackages()]
            )
        )
        for dist in distributions:
            try:
                if (
                    managed
                    and canonicalize_name(dist.name or "") == CORE_DISTRIBUTION_NAME
                ):
                    continue  # Load the host SDK plugin from the source project.
                dist_path = getattr(dist, "_path", None)
                marker = (
                    detect_plugin_marker(Path(dist_path))
                    if dist_path is not None
                    else None
                )
                if marker is None or marker.source != "installed":
                    continue
                resolved = marker.path.resolve()
                if resolved in seen_paths:
                    continue
                seen_paths.add(resolved)
                draft = await _parse_installed_package(dist, marker)
            except Exception as exc:
                logger.debug(f"扫描已安装发行版失败: {exc}")
                continue
            if draft is not None:
                candidates.append(draft)

        for marker in _local_plugin_markers():
            resolved = marker.path.resolve()
            if resolved in seen_paths:
                continue
            seen_paths.add(resolved)
            try:
                draft = await _parse_source_package(marker.path, marker)
            except OSError as exc:
                if isinstance(exc, FileNotFoundError) and not marker.path.is_dir():
                    continue
                logger.warning(f"读取本地插件工程失败，已跳过 {marker.path}: {exc}")
                continue
            except Exception as exc:
                logger.debug(f"解析本地插件失败: {marker.path}: {exc}")
                continue
            if draft is not None:
                candidates.append(draft)

        # 先按身份归组并检查冲突，不让后扫描来源覆盖先扫描来源；冲突只隔离受影响候选。
        grouped: dict[str, list[PluginRecord]] = {}
        for draft in candidates:
            if draft.info.plugin_name:
                grouped.setdefault(draft.info.plugin_name, []).append(draft)

        touched = {
            Path(change.local_dir).resolve()
            for change in scope.changes or ()
            if change.code_touched
        }
        resolved: dict[str, PluginRecord] = {}
        rejected: dict[str, str] = {}
        for name, group in grouped.items():
            local = [item for item in group if item.info.source == "local"]
            installed = [item for item in group if item.info.source == "installed"]
            reason = ""
            if len({canonicalize_name(item.info.package_name) for item in group}) > 1:
                reason = "同一身份对应多个发行包"
            elif len(local) > 1:
                reason = "同一插件存在多个本地工程"
            elif len(installed) > 1:
                reason = "同一插件存在多个安装版本或位置"
            if reason:
                origins = "；".join(
                    f"{item.info.package_name} {item.info.version}: {item._project_dir}"
                    for item in group
                )
                rejected[name] = f"插件 `{name}` 发现冲突：{reason}（{origins}）"
                continue
            resolved[name] = local[0] if local else installed[0]

        # 已加载实现即使来源已移除，也在显式卸载/重载前占用原导入名。
        loaded_namespaces: dict[str, str] = {}
        for record in registry.values():
            if record._plugin_cls is None:
                continue
            for namespace in {
                record.info.import_name,
                record._plugin_cls.__module__.split(".", 1)[0],
            }:
                if namespace:
                    loaded_namespaces.setdefault(
                        namespace, record.info.plugin_name or ""
                    )

        registered_names = {
            record.info.plugin_name
            for record in registry.values()
            if record.info.plugin_name
        }
        owners: dict[tuple[str, str], str] = {}
        drafts: dict[str, tuple[PluginRecord, Path | None, bool]] = {}
        # 已登记插件优先占用命名空间，避免新增重复候选挤掉运行中的插件。
        ordered = sorted(
            resolved.items(), key=lambda item: item[0] not in registered_names
        )
        for name, draft in ordered:
            package = canonicalize_name(draft.info.package_name)
            reason = ""
            for kind, key, label in (
                ("import", draft.info.import_name, "导入名"),
                ("package", package, "发行包"),
            ):
                if not key:
                    continue
                owner = owners.get((kind, key))
                if owner is not None and owner != name:
                    reason = f"插件 `{owner}` 与 `{name}` 使用了相同的{label} `{key}`"
                    break
            if not reason and draft.info.import_name:
                loaded_owner = loaded_namespaces.get(draft.info.import_name)
                if loaded_owner is not None and loaded_owner != name:
                    reason = (
                        f"导入名 `{draft.info.import_name}` 仍被已加载插件 "
                        f"`{loaded_owner}` 使用，不能分配给 `{name}`"
                    )
            if reason:
                rejected[name] = reason
                continue
            if draft.info.import_name:
                owners[("import", draft.info.import_name)] = name
            if package:
                owners[("package", package)] = name
            project_dir = draft._project_dir
            drafts[name] = (
                draft,
                project_dir,
                draft.info.source == "local"
                and project_dir is not None
                and project_dir.parent in touched,
            )

        for name, reason in rejected.items():
            logger.warning(f"已隔离插件候选 `{name}`：{reason}")
        preserved = {name for name in rejected if registry.by_name(name) is not None}

        for record in registry.values():
            name = record.info.plugin_name
            if name and name not in drafts and name not in preserved:
                draft = PluginRecord.build(info=record.info.model_dump(mode="python"))
                draft.info.code_drift = PluginCodeDrift.PACKAGE_REMOVED
                drafts[name] = (draft, None, False)

        paths: dict[str, Path | None] = {}
        async with config_manager.transaction():
            for name, (draft, project_dir, code_touched) in drafts.items():
                existing = registry.by_name(name)
                draft_drift = draft.info.code_drift
                info = {key: getattr(draft.info, key) for key in _DISCOVERY_INFO_KEYS}
                if existing is None:
                    registry.add(
                        PluginRecord,
                        payload={
                            "info": {
                                **info,
                                "code_drift": PluginCodeDrift.NORMAL,
                                "enabled": draft.info.enabled,
                                # 系统自动登记的停用记录不代表用户的停用意图。
                                "auto_registered": not draft.info.enabled,
                            }
                        },
                    )
                    await registry.commit()
                    paths[name] = project_dir
                    continue
                source_changed = (
                    existing.info.source != draft.info.source
                    or existing.info.import_name != draft.info.import_name
                    or existing.info.version != draft.info.version
                    or canonicalize_name(existing.info.package_name)
                    != canonicalize_name(draft.info.package_name)
                    or existing._project_dir is not None
                    and existing._project_dir != project_dir
                )
                if draft_drift == PluginCodeDrift.PACKAGE_REMOVED:
                    drift = PluginCodeDrift.PACKAGE_REMOVED
                elif (
                    existing.info.code_drift
                    in (PluginCodeDrift.PACKAGE_REMOVED, PluginCodeDrift.NEEDS_RELOAD)
                    or draft_drift == PluginCodeDrift.NEEDS_RELOAD
                    or code_touched
                    or source_changed
                ):
                    drift = PluginCodeDrift.NEEDS_RELOAD
                else:
                    drift = PluginCodeDrift.NORMAL
                # 发现负责维护元数据，包括界面不允许编辑的多语言字段。
                await existing.update(
                    PluginRecord.build(info={**info, "code_drift": drift}),
                    check_visibility=False,
                )
                paths[name] = project_dir
        # 私有运行时路径不参与配置事务，只在整批元数据提交成功后替换。
        for name, project_dir in paths.items():
            record = registry.by_name(name)
            assert record is not None
            record._project_dir = project_dir
        from app.core.i18n import PluginResources

        PluginResources.set_package_roots(
            {
                record.info.plugin_name: record._project_dir / record.info.import_name
                for record in registry.values()
                if record._project_dir is not None
                and record.info.import_name
                and record.info.code_drift != PluginCodeDrift.PACKAGE_REMOVED
            }
        )
        await PluginResources.get_locales()
