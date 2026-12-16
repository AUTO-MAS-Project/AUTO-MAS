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

CORE_PROJECT = Path("plugins/auto_mas_core/pyproject.toml")


class CoreMetadataError(ValueError):
    """目标 Core 的元数据损坏或无法读取。"""


class CoreVersionConflict(ValueError):
    """目标环境存在多份 Core，无法确定实际版本。"""


def source_core_version(repo_root: Path, *, commit: str | None = None) -> Version:
    """只读目标源码的静态版本；历史动态声明仅解析原版本文件，不执行代码。"""

    def read(relative: Path) -> bytes:
        if commit is None:
            return (repo_root / relative).read_bytes()
        return subprocess.check_output(
            ["git", "-C", str(repo_root), "show", f"{commit}:{relative.as_posix()}"],
            stderr=subprocess.DEVNULL,
        )

    try:
        document = tomllib.loads(read(CORE_PROJECT).decode("utf-8"))
        project = document["project"]
        version = project.get("version")
        fields = project.get("dynamic", [])
        if not isinstance(fields, list) or not all(isinstance(f, str) for f in fields):
            raise ValueError("无效的 project.dynamic 声明")
        if isinstance(version, str) and "version" not in fields:
            return Version(version)
        # 兼容即将移除：仅供仍受支持的旧发行源码核验身份，不从主程序版本补猜。
        dynamic = document.get("tool", {}).get("setuptools", {}).get("dynamic", {})
        if (
            version is None
            and "version" in fields
            and dynamic.get("version", {}).get("attr")
            == "auto_mas_core._version.__version__"
        ):
            relative = CORE_PROJECT.parent / "src/auto_mas_core/_version.py"
            versions = []
            for statement in ast.parse(read(relative), filename=str(relative)).body:
                if isinstance(statement, ast.AnnAssign):
                    target = statement.target
                elif isinstance(statement, ast.Assign) and len(statement.targets) == 1:
                    target = statement.targets[0]
                else:
                    continue
                if (
                    isinstance(target, ast.Name)
                    and target.id == "__version__"
                    and isinstance(statement.value, ast.Constant)
                    and isinstance(statement.value.value, str)
                ):
                    versions.append(statement.value.value)
            if len(versions) == 1:
                return Version(versions[0])
        raise ValueError("缺少有效的 SDK 版本声明")
    except (
        OSError,
        subprocess.CalledProcessError,
        SyntaxError,
        ValueError,
        KeyError,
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
