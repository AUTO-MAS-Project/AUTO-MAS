"""读取源码或发行元数据中的实际 SDK 版本，不推算主程序版本。"""

from __future__ import annotations

import ast
import importlib.metadata as metadata
import re
import subprocess
import tomllib
from email.parser import Parser
from pathlib import Path

from packaging.utils import canonicalize_name
from packaging.version import Version

from app.plugin.git_snapshot import read_commit_file

CORE_PROJECT = Path("plugins/auto_mas_core/pyproject.toml")


class CoreMetadataError(ValueError):
    """目标 Core 的元数据损坏或无法读取。"""


class CoreVersionConflict(ValueError):
    """目标环境存在多份 Core，无法确定实际版本。"""


def source_core_version(
    repo_root: Path, *, commit: str | None = None, require_project: bool = False
) -> Version:
    """只读目标源码的静态版本；历史动态声明仅解析原版本文件，不执行代码。"""

    def read(relative: Path) -> bytes:
        if commit is None:
            return (repo_root / relative).read_bytes()
        return read_commit_file(repo_root, relative, commit)

    try:
        try:
            project_source = read(CORE_PROJECT)
        except FileNotFoundError:
            if require_project:
                raise
            project_source = None
        if project_source is not None:
            document = tomllib.loads(project_source.decode("utf-8"))
            project = document["project"]
            version = project.get("version")
            dynamic_version = "version" in project.get("dynamic", [])
            if isinstance(version, str) and not dynamic_version:
                return Version(version)
            dynamic = document.get("tool", {}).get("setuptools", {}).get("dynamic", {})
            if (
                version is not None
                or not dynamic_version
                or dynamic.get("version", {}).get("attr")
                != "auto_mas_core._version.__version__"
            ):
                raise ValueError("缺少有效的 SDK 版本声明")
        # 兼容即将移除：仅供仍受支持的旧发行源码核验身份，不从主程序版本补猜。
        relative = CORE_PROJECT.parent / "src/auto_mas_core/_version.py"
        for statement in ast.parse(read(relative), filename=str(relative)).body:
            if (
                isinstance(statement, ast.Assign)
                and any(
                    isinstance(target, ast.Name) and target.id == "__version__"
                    for target in statement.targets
                )
                and isinstance(statement.value, ast.Constant)
                and isinstance(statement.value.value, str)
            ):
                return Version(statement.value.value)
        raise ValueError("缺少有效的 SDK 版本声明")
    except (
        OSError,
        subprocess.CalledProcessError,
        SyntaxError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
    ) as error:
        raise CoreMetadataError(
            f"无法读取源码 SDK 版本 {commit or repo_root / CORE_PROJECT}：{error}"
        ) from error


def current_core_version() -> str:
    """源码宿主读取同树声明，发行安装读取 Core 的 METADATA。"""
    repo_root = Path(__file__).resolve().parents[3]
    if (repo_root / CORE_PROJECT).is_file():
        return str(source_core_version(repo_root))
    return str(Version(metadata.version("auto-mas-core")))


def actual_core_version(site: Path) -> Version | None:
    """读取候选环境 Core，缺件返回 None，损坏或多件时拒绝不确定身份。"""
    try:
        candidates = [
            path
            for path in site.iterdir()
            if re.fullmatch(
                r"auto[-_.]+mas[-_.]+core(?:-.*)?\.dist-info", path.name, re.I
            )
        ]
    except FileNotFoundError:
        return None
    if len(candidates) > 1:
        raise CoreVersionConflict(f"{site} 中存在多份 auto-mas-core")
    if not candidates:
        return None
    path = candidates[0] / "METADATA"
    try:
        message = Parser().parsestr(path.read_text(encoding="utf-8"), headersonly=True)
        names, versions = message.get_all("Name", []), message.get_all("Version", [])
        if message.defects or len(names) != 1 or len(versions) != 1:
            raise ValueError("必须各声明一次 Name 和 Version")
        if canonicalize_name(names[0].strip()) != "auto-mas-core":
            raise ValueError("Name 必须为 auto-mas-core")
        return Version(versions[0].strip())
    except (FileNotFoundError, ValueError) as error:
        raise CoreMetadataError(
            f"目标 Core 的 METADATA 无效（{path}）：{error}"
        ) from error
