"""与旧 uv 求解器解耦的共享只读工具：uv 查找、宿主依赖、锁定元数据与环境模式判定。"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import tomllib
from collections.abc import Sequence
from pathlib import Path
from typing import Literal, cast
from zipfile import ZIP_DEFLATED, ZipFile

from packaging.markers import default_environment
from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from app.utils import ProcessRunner, get_logger

from ..errors import PluginError
from ..types import CORE_DISTRIBUTION_NAME

logger = get_logger("插件依赖预检")


def ensure() -> str:
    """返回可用的 uv 路径；找不到则报错（不下载、不安装）。

    查找顺序：``AUTO_MAS_UV_EXE`` → ``runtime/tools/uv/<ver>/uv[.exe]`` → PATH。
    """
    env = (os.environ.get("AUTO_MAS_UV_EXE") or "").strip()
    if env and Path(env).is_file():
        return env

    tools = Path.cwd() / "runtime" / "tools" / "uv"
    if tools.is_dir():
        name = "uv.exe" if sys.platform == "win32" else "uv"
        found: list[tuple[Version, Path]] = []
        for child in tools.iterdir():
            if not child.is_dir():
                continue
            exe = child / name
            if exe.is_file():
                try:
                    version = Version(child.name)
                except InvalidVersion:
                    continue
                found.append((version, exe))
        if found:
            path = str(max(found, key=lambda item: item[0])[1])
            os.environ["AUTO_MAS_UV_EXE"] = path
            return path

    uv_path = shutil.which("uv")
    if not uv_path:
        raise PluginError(
            "未找到 uv：请通过 AUTO-MAS-Runtime 安装，或在系统 PATH 中提供 uv"
        )
    os.environ["AUTO_MAS_UV_EXE"] = uv_path
    return uv_path


def host_dependencies() -> list[str]:
    """从宿主项目元数据读取运行依赖，作为当前 core 兼容性预检的依赖基线。"""
    from app.core import Config

    with (Config.source_path / "pyproject.toml").open("rb") as file:
        return tomllib.load(file)["project"]["dependencies"]


async def locked_dependencies(
    *, project: str, lockfile: str, python_version: str
) -> list[str]:
    """导出目标主程序的锁定运行依赖，并按目标 Python 和当前平台筛选条件。"""
    declaration = tomllib.loads(project)["project"]
    lock = tomllib.loads(lockfile)
    if not SpecifierSet(lock["requires-python"]).contains(python_version):
        raise ValueError("目标 Python 版本不满足锁文件声明")
    root_package = next(
        (
            item
            for item in lock["package"]
            if canonicalize_name(item["name"]) == canonicalize_name(declaration["name"])
        ),
        None,
    )
    if root_package is None or root_package["version"] != declaration["version"]:
        raise ValueError("目标锁文件与主程序版本不一致")
    declared = [Requirement(raw) for raw in declaration["dependencies"]]
    locked = []
    for item in root_package["metadata"]["requires-dist"]:
        extras = f"[{','.join(item['extras'])}]" if item.get("extras") else ""
        requirement = f"{item['name']}{extras}{item.get('specifier', '')}"
        if item.get("marker"):
            requirement += f"; {item['marker']}"
        locked.append(Requirement(requirement))
    for requirements in (declared, locked):
        for requirement in requirements:
            requirement.name = canonicalize_name(requirement.name)
    if {str(item) for item in declared} != {str(item) for item in locked}:
        raise ValueError("目标锁文件与主程序依赖声明不一致")
    with tempfile.TemporaryDirectory(prefix="auto-mas-host-lock-") as temporary:
        root = Path(temporary)
        (root / "pyproject.toml").write_text(project, encoding="utf-8")
        (root / "uv.lock").write_text(lockfile, encoding="utf-8")
        result = await ProcessRunner.run_process(
            ensure(),
            "export",
            "--project",
            str(root),
            "--frozen",
            "--no-default-groups",
            "--no-emit-workspace",
            "--no-hashes",
            "--no-header",
            "--no-annotate",
            "--offline",
            timeout=60,
            kill_tree_on_cancel=True,
        )
        if result.returncode != 0:
            logger.warning("目标锁定依赖导出失败：{}", str(result.stderr)[-2000:])
            raise PluginError(
                "无法读取目标主程序锁定依赖", payload={"detail": result.stderr}
            )
        environment = cast(dict[str, str], default_environment())
        environment.update(
            python_full_version=python_version,
            python_version=".".join(python_version.split(".")[:2]),
            implementation_version=python_version,
        )
        dependencies = []
        for line in str(result.stdout).splitlines():
            if not line.strip() or line.startswith("#"):
                continue
            requirement = Requirement(line)
            if requirement.marker and not requirement.marker.evaluate(environment):
                continue
            requirement.marker = None
            dependencies.append(str(requirement))
        return dependencies


def write_core_metadata(
    directory: Path, version: str, dependencies: Sequence[str]
) -> Path:
    """生成仅携带目标 core 版本和依赖声明的临时 wheel，供解析器联合求解而不安装实际程序。"""
    safe = CORE_DISTRIBUTION_NAME.replace("-", "_")
    info = f"{safe}-{version}.dist-info"
    path = directory / f"{safe}-{version}-py3-none-any.whl"
    with ZipFile(path, "w", ZIP_DEFLATED) as wheel:
        wheel.writestr(
            f"{info}/METADATA",
            "\n".join(
                [
                    "Metadata-Version: 2.1",
                    f"Name: {CORE_DISTRIBUTION_NAME}",
                    f"Version: {version}",
                    "Summary: Bundled AUTO-MAS SDK dependency contract",
                    *(f"Requires-Dist: {Requirement(dep)}" for dep in dependencies),
                    "",
                    "",
                ]
            ),
        )
        wheel.writestr(
            f"{info}/WHEEL",
            "Wheel-Version: 1.0\nGenerator: auto-mas\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        wheel.writestr(f"{info}/RECORD", "")
    return path


def write_raw_metadata_wheel(
    directory: Path, name: str, version: str, raw_meta: str
) -> Path:
    """将已验证的包元数据写成纯元数据 wheel，供 uv 按目标版本参与求解。"""
    safe = re.sub(r"[-_.]+", "_", canonicalize_name(name))
    ver = str(Version(version))
    info = f"{safe}-{ver}.dist-info"
    path = directory / f"{safe}-{ver}-py3-none-any.whl"
    with ZipFile(path, "w", ZIP_DEFLATED) as wheel:
        wheel.writestr(f"{info}/METADATA", raw_meta)
        wheel.writestr(
            f"{info}/WHEEL",
            "Wheel-Version: 1.0\nGenerator: auto-mas\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        wheel.writestr(f"{info}/RECORD", "")
    return path


def locked_host_metadata(
    lockfile: str, *, dependencies: Sequence[str]
) -> dict[str, tuple[str, str]]:
    """从目标发行版已校验的 uv.lock 提取锁定宿主依赖元数据，与当前 Runtime 解耦。"""
    lock = tomllib.loads(lockfile)
    pinned: dict[str, Version] = {}
    for raw in dependencies:
        try:
            req = Requirement(raw)
        except InvalidRequirement:
            continue
        for spec in req.specifier:
            if spec.operator == "==":
                try:
                    pinned[canonicalize_name(req.name)] = Version(spec.version)
                except InvalidVersion:
                    continue
                break
    metadata_map: dict[str, tuple[str, str]] = {}
    for pkg in lock.get("package", []):
        raw_name = pkg.get("name")
        raw_ver = pkg.get("version")
        if not isinstance(raw_name, str) or not isinstance(raw_ver, str):
            continue
        canon = canonicalize_name(raw_name)
        target_ver = pinned.get(canon)
        if target_ver is None:
            continue
        try:
            if Version(raw_ver) != target_ver:
                continue
        except InvalidVersion:
            continue
        lines = [
            "Metadata-Version: 2.1",
            f"Name: {raw_name}",
            f"Version: {raw_ver}",
        ]
        for dep in pkg.get("dependencies", ()):
            dep_name = dep.get("name")
            if not isinstance(dep_name, str):
                continue
            extras = dep.get("extra")
            extra_part = f"[{','.join(extras)}]" if extras else ""
            spec_part = dep.get("specifier", "")
            marker_part = f"; {dep['marker']}" if dep.get("marker") else ""
            lines.append(
                f"Requires-Dist: {dep_name}{extra_part}{spec_part}{marker_part}"
            )
        for opt_name, opt_deps in (pkg.get("optional-dependencies") or {}).items():
            lines.append(f"Provides-Extra: {opt_name}")
            for dep in opt_deps:
                dep_name = dep.get("name")
                if not isinstance(dep_name, str):
                    continue
                spec_part = dep.get("specifier", "")
                base_marker = dep.get("marker")
                extra_marker = f'extra == "{opt_name}"'
                marker_part = (
                    f"; ({base_marker}) and {extra_marker}"
                    if base_marker
                    else f"; {extra_marker}"
                )
                lines.append(f"Requires-Dist: {dep_name}{spec_part}{marker_part}")
        metadata_map[canon] = (raw_ver, "\n".join(lines) + "\n\n")
    return metadata_map


def in_managed_operation() -> bool:
    """判断当前启动是否由 T08 操作接管，包括回退恢复。"""
    return bool(os.getenv("AUTO_MAS_OPERATION_ID"))


def active_plugin_discovery_mode() -> Literal["managed_venv", "legacy_site"]:
    """按操作阶段和随 venv 原子移动的插件环境标记选择发现范围。"""
    if in_managed_operation():
        from app.core.operation_restore import rolling_back

        if not rolling_back(Path.cwd()):
            return "managed_venv"
    prefix = Path(sys.prefix).resolve()
    app_root_override = os.getenv("AUTO_MAS_APP_ROOT")
    app_root = (
        Path(app_root_override).resolve()
        if app_root_override
        else prefix.parent.parent.parent
    )
    if prefix != app_root / "runtime" / "environment" / "venv":
        return "legacy_site"
    if not (prefix / "auto-mas-managed-plugins.marker").is_file():
        return "legacy_site"
    try:
        state = json.loads(
            (app_root / "runtime-state" / "environment.json").read_text(
                encoding="utf-8"
            )
        )
    except (OSError, ValueError):
        return "legacy_site"
    if isinstance(state, dict) and state.get("status") == "ready_to_start":
        return "managed_venv"
    return "legacy_site"
