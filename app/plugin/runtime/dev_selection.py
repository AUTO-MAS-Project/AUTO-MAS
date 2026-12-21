"""开发态本地插件选择与源码预检。"""

from __future__ import annotations

import ast
import os
import tomllib
from collections.abc import Iterable
from pathlib import Path

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

from app.plugin.runtime.core_version import current_core_version
from app.plugin.types import (
    CORE_DISTRIBUTION_NAME,
    CORE_PLUGIN_NAME,
    PLUGIN_ID_TAG_PREFIX,
)
from app.utils import get_logger

logger = get_logger("开发插件选择")


def local_source_project_root(project_dir: Path | None) -> Path | None:
    """从插件 _project_dir（通常为 src/）解析包含 pyproject.toml 的工程根目录。"""
    if project_dir is None:
        return None
    resolved = project_dir.resolve()
    if (resolved / "pyproject.toml").is_file():
        return resolved
    if resolved.name == "src" and (resolved.parent / "pyproject.toml").is_file():
        return resolved.parent
    return None


def local_source_sdk_mismatch(project_root: Path) -> str | None:
    """只读检查当前环境生效的 SDK 约束，仅在明确不兼容时返回原因。"""
    try:
        with (project_root / "pyproject.toml").open("rb") as file:
            project = tomllib.load(file).get("project")
    except (OSError, ValueError):
        return None
    dependencies = project.get("dependencies") if isinstance(project, dict) else None
    if not isinstance(dependencies, list):
        return None

    sdk = canonicalize_name(CORE_DISTRIBUTION_NAME)
    version = None
    for raw in dependencies:
        if not isinstance(raw, str):
            continue
        try:
            requirement = Requirement(raw)
        except InvalidRequirement:
            continue
        if canonicalize_name(requirement.name) != sdk:
            continue
        if requirement.marker is not None and not requirement.marker.evaluate():
            continue
        if version is None:
            version = Version(current_core_version())
        if not requirement.specifier.contains(version, prereleases=True):
            return f"当前 SDK {version} 不满足 auto-mas-core{requirement.specifier}"
    return None


def check_local_source_syntax(project_dir: Path, import_name: str) -> str | None:
    """重载拆卸前对本地源码包执行零执行编译检查（ast.parse + compile）；通过返回 None。"""
    package_dir = (project_dir / import_name).resolve()
    if not (package_dir / "__init__.py").is_file():
        return f"插件包入口缺失: {package_dir / '__init__.py'}"
    for py_file in sorted(package_dir.rglob("*.py")):
        if "__pycache__" in py_file.parts:
            continue
        try:
            tree = ast.parse(py_file.read_bytes(), filename=str(py_file))
            compile(tree, str(py_file), "exec")
        except (OSError, SyntaxError, ValueError) as exc:
            return f"{py_file.name}: {exc}"
    return None


def iter_local_project_dirs(scan_dirs: Iterable[Path]) -> list[Path]:
    """枚举 plugins 下的单包与 monorepo（*/packages/*）工程，按实际路径去重。"""
    projects: dict[Path, Path] = {}
    for root in scan_dirs:
        if not root.is_dir():
            continue
        for child in sorted(root.iterdir()):
            if child.name.startswith(".") or child.name == "pypi" or not child.is_dir():
                continue
            members = [
                meta.parent
                for meta in sorted((child / "packages").glob("*/pyproject.toml"))
                if not meta.parent.name.startswith(".")
                and meta.parent.name != "pypi"
                and meta.is_file()
            ]
            # 有子包的仓库允许顶层 pyproject.toml 仅声明 workspace。
            if (child / "pyproject.toml").is_file() and (
                not members or (child / "src").is_dir()
            ):
                members.insert(0, child)
            for project in members:
                projects.setdefault(project.resolve(), project)
    return list(projects.values())


def selected_dev_plugins(repo_root: Path | None = None) -> set[str] | None:
    """读取显式选中的开发本地插件集合；未配置时返回 None（保持默认全量扫描）。

    支持两种来源（环境变量优先）：
    1. `AUTO_MAS_DEV_PLUGINS=id1,id2`（逗号分隔目录名或 plugin_id）
    2. `<repo_root>/.automas-dev-plugins.toml` 中的 `plugins = ["id1", "id2"]`
    """
    raw_env = os.environ.get("AUTO_MAS_DEV_PLUGINS", "").strip()
    if raw_env:
        selected = {item.strip() for item in raw_env.split(",") if item.strip()}
        selected.add(CORE_PLUGIN_NAME)
        return selected

    if repo_root is not None:
        selection_file = repo_root / ".automas-dev-plugins.toml"
        if selection_file.is_file():
            try:
                data = tomllib.loads(selection_file.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                logger.warning(
                    "开发插件白名单 {} 解析失败，已仅保留核心插件（不再回退全量扫描）：{}",
                    selection_file,
                    exc,
                )
                return {CORE_PLUGIN_NAME}
            raw_list = data.get("plugins")
            if not isinstance(raw_list, list) or not all(
                isinstance(item, str) for item in raw_list
            ):
                logger.warning(
                    "开发插件白名单 {} 的 plugins 必须是字符串列表，已仅保留核心插件（不再回退全量扫描）",
                    selection_file,
                )
                return {CORE_PLUGIN_NAME}
            return {
                CORE_PLUGIN_NAME,
                *(item.strip() for item in raw_list if item.strip()),
            }
    return None


def _declared_plugin_id(project_dir: Path) -> str | None:
    pyproject = project_dir / "pyproject.toml"
    if not pyproject.is_file():
        return None
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    project = data.get("project")
    if not isinstance(project, dict):
        return None
    keywords = project.get("keywords")
    if not isinstance(keywords, list):
        return None
    ids = [
        k.removeprefix(PLUGIN_ID_TAG_PREFIX)
        for k in keywords
        if isinstance(k, str) and k.startswith(PLUGIN_ID_TAG_PREFIX)
    ]
    return ids[0] if len(ids) == 1 else None


def is_local_source_selected(
    project_dir: Path,
    selected: set[str] | None,
) -> bool:
    """判断单个本地源码目录是否属于当前开发白名单（支持 monorepo 仓库名整组匹配）。"""
    if selected is None or project_dir.name == CORE_PLUGIN_NAME:
        return True
    if project_dir.name in selected:
        return True
    parent = project_dir.parent
    if parent.name == "packages" and parent.parent.name in selected:
        return True
    declared_id = _declared_plugin_id(project_dir)
    return declared_id is not None and declared_id in selected
