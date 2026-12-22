"""开发态本地插件辅助：合规检查、重载编译检查与目录枚举。"""

from __future__ import annotations

import ast
import hashlib
import os
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from functools import cached_property, lru_cache
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING

from app.utils.common.environment import is_development_environment

if TYPE_CHECKING:
    from app.plugin.compliance.models import Finding
    from app.plugin.compliance.sdk_manifest import SdkManifest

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


@dataclass
class _LocalScan:
    lock: Lock = field(default_factory=Lock)
    inputs: object | None = None
    violations: tuple[Finding, ...] = ()


@lru_cache(maxsize=128)
def _local_scan(project_root: Path) -> _LocalScan:
    # 每个工程只保留最后一次的摘要和诊断，不常驻源文件、UI 产物或 AST。
    return _LocalScan()


def local_sdk_manifest() -> SdkManifest:
    from app.plugin.compliance.sdk_manifest import load_sdk_manifest
    from app.plugin.runtime.core_version import current_core_version

    return load_sdk_manifest(core_version=current_core_version())


class LocalComplianceBatch:
    """同一批串行加载或求解共用 SDK 快照；下一个批次重新读取，不跨批次沿用宿主契约。"""

    @cached_property
    def _manifest(self) -> SdkManifest:
        return local_sdk_manifest()

    def check(self, root: Path) -> list[Finding]:
        return check_local_source_compliance(root, manifest=self._manifest)


def check_local_source_compliance(
    project_root: Path,
    *,
    manifest: SdkManifest | None = None,
) -> list[Finding]:
    """求解、加载与重载共用开发态进程内缓存；变更任一检查输入即重新判定。"""
    from app.plugin.compliance import inspect_extracted
    from app.plugin.compliance.static_packaging import extract_artifact

    project_root = project_root.resolve()
    slot = _local_scan(project_root)
    with slot.lock:
        sdk = manifest or local_sdk_manifest()
        artifact = extract_artifact(project_root)
        # 使用提取器的真实输入而不是另维护一份扩展名清单。布局/链接及 README
        # 的诊断在 findings 里；摘要和分析消费同一份字节，保留时间戳的编辑也会失效。
        inputs = (
            sdk.root_exports,
            frozenset(sdk.submodule_exports.items()),
            sdk.known_submodules,
            {k: str(v) for k, v in sdk.host_pins.items()},
            sdk.host_core_version,
            replace(artifact, readme_text=None, files={}),
            {
                name: hashlib.sha256(content).digest()
                for name, content in artifact.files.items()
            },
        )
        if inputs == slot.inputs:
            return list(slot.violations)
        violations = [
            finding
            for finding in inspect_extracted(artifact, sdk)
            if finding.severity in {"BLOCKER", "ERROR"}
        ]
        if not any(finding.tool_error for finding in violations):
            slot.inputs, slot.violations = inputs, tuple(violations)
        return violations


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
