"""开发态本地插件辅助：合规检查、重载编译检查与目录枚举。"""

from __future__ import annotations

import ast
import os
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING

from app.utils.common.environment import is_development_environment

if TYPE_CHECKING:
    from app.plugin.compliance.models import Finding

_IGNORED_PLUGIN_DIRS = frozenset(
    {
        ".git",
        "__pycache__",
        "build",
        "dist",
        "node_modules",
        "pypi",
        "site-packages",
    }
)


def is_ignored_plugin_dir(name: str) -> bool:
    """插件扫描黑名单：隐藏目录与依赖/构建产物目录不参与发现和监视。"""
    return name.startswith(".") or name.lower() in _IGNORED_PLUGIN_DIRS


def dev_compliance_enabled() -> bool:
    """是否启用开发态本地插件单候选合规隔离门禁（开发态默认开启，可设 0/false/off/no 临时关闭）。"""
    value = os.environ.get("AUTO_MAS_PLUGIN_DEV_COMPLIANCE", "").strip().lower()
    return is_development_environment() and value not in {"0", "false", "off", "no"}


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


def check_local_source_compliance(project_root: Path) -> list[Finding]:
    """零执行静态校验单个本地开发插件工程，返回阻断级（BLOCKER/ERROR）诊断列表。"""
    from app.plugin.compliance import inspect_artifact
    from app.plugin.compliance.sdk_manifest import load_sdk_manifest
    from app.plugin.runtime.core_version import current_core_version

    manifest = load_sdk_manifest(core_version=current_core_version())
    return [
        finding
        for finding in inspect_artifact(project_root, manifest=manifest)
        if finding.severity in {"BLOCKER", "ERROR"}
    ]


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
            if not child.is_dir() or is_ignored_plugin_dir(child.name):
                continue
            members = [
                meta.parent
                for meta in sorted((child / "packages").glob("*/pyproject.toml"))
                if not is_ignored_plugin_dir(meta.parent.name) and meta.is_file()
            ]
            # 有子包的仓库允许顶层 pyproject.toml 仅声明 workspace。
            if (child / "pyproject.toml").is_file() and (
                not members or (child / "src").is_dir()
            ):
                members.insert(0, child)
            for project in members:
                projects.setdefault(project.resolve(), project)
    return list(projects.values())
