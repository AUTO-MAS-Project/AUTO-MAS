"""整批配套 wheel 在目标宿主约束下的联合依赖求解。"""

from __future__ import annotations

import os
import platform
import re
import sys
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from typing import Any
from zipfile import ZIP_DEFLATED, ZipFile

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from app.plugin.errors import PluginError
from app.plugin.types import CORE_DISTRIBUTION_NAME
from app.plugin.uv import precheck
from plugin_acceptance.common import ToolError
from plugin_acceptance.inputs import Context
from plugin_acceptance.upgrade import run_uv


def write_core_metadata(
    directory: Path, version: str, dependencies: Sequence[str]
) -> Path:
    """生成仅携带目标 SDK 版本与依赖声明的临时 core wheel。"""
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


def _write_raw_metadata_wheel(
    directory: Path, name: str, version: str, raw_meta: str
) -> Path:
    """将纯元数据写成 wheel，供 uv 按目标版本参与求解。"""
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


def write_host_metadata(
    directory: Path,
    host_metadata: Mapping[str, tuple[str, str]],
    *,
    reserved: Collection[str] = (),
) -> tuple[tuple[str, str], ...]:
    """写入宿主锁定依赖元数据 wheel，返回未能写入的（包名，原因）。

    已写入目录的 wheel 与 ``reserved`` 中的包名受保护，不会被同名宿主依赖覆盖。
    """
    protected = {canonicalize_name(name) for name in reserved}
    for existing in directory.glob("*.whl"):
        protected.add(canonicalize_name(existing.name.split("-", 1)[0]))
    failures: list[tuple[str, str]] = []
    for name, (version, raw_meta) in sorted(host_metadata.items()):
        canon = canonicalize_name(name)
        if canon in protected:
            continue
        try:
            _write_raw_metadata_wheel(directory, canon, version, raw_meta)
        except (OSError, InvalidVersion) as error:
            failures.append((name, f"{type(error).__name__}: {error}"))
    return tuple(failures)


async def resolve_batch(
    ctx: Context, wheels: list[tuple[str, Path]], work: Path
) -> dict[str, Any]:
    """用宿主锁定依赖元数据与合成 SDK wheel 求解；区分无解与工具故障。"""
    try:
        project = (ctx.host_root / "pyproject.toml").read_text(encoding="utf-8")
        lockfile = (ctx.host_root / "uv.lock").read_text(encoding="utf-8")
        python_version = platform.python_version()
        dependencies = await precheck.locked_dependencies(
            project=project, lockfile=lockfile, python_version=python_version
        )
        host_metadata = precheck.locked_host_metadata(
            lockfile, dependencies=dependencies
        )
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        PluginError,
        TimeoutError,
    ) as error:
        return {
            "status": "tool_error",
            "reason": f"无法读取宿主锁定依赖：{error}"[:500],
        }
    solve = work / "solve"
    links = solve / "links"
    try:
        links.mkdir(parents=True, exist_ok=True)
        write_core_metadata(links, str(ctx.sdk), dependencies)
        failures = write_host_metadata(
            links, host_metadata, reserved={CORE_DISTRIBUTION_NAME}
        )
        if failures:
            detail = "；".join(f"{name}（{reason}）" for name, reason in failures)
            return {
                "status": "tool_error",
                "reason": f"无法写入宿主锁定依赖元数据：{detail}"[:500],
            }
        constraints = solve / "constraints.txt"
        constraints.write_text("\n".join(dependencies) + "\n", encoding="utf-8")
        requirements = solve / "requirements.in"
        requirements.write_text(
            "\n".join(f"{package} @ {path.as_uri()}" for package, path in wheels)
            + "\n",
            encoding="utf-8",
        )
    except (OSError, ValueError) as error:
        return {"status": "tool_error", "reason": f"无法生成求解输入：{error}"[:500]}
    output = solve / "resolved.txt"
    args = [
        "pip",
        "compile",
        str(requirements),
        "--python",
        sys.executable,
        "--python-version",
        ".".join(python_version.split(".")[:2]),
        "--only-binary",
        ":all:",
        "--find-links",
        str(links),
        "--index-url",
        ctx.source,
        "--constraint",
        str(constraints),
        "--prerelease",
        "allow",
        "--no-header",
        "--no-annotate",
        "--output-file",
        str(output),
    ]
    env = {**os.environ, "UV_CACHE_DIR": str(work / "uv-cache")}
    try:
        result = await run_uv(args, timeout=300, env=env)
    except ToolError as error:
        return {"status": "tool_error", "reason": str(error)[:500]}
    if result.returncode == 0:
        return {"status": "passed"}
    detail = f"{result.stderr}\n{result.stdout}".strip()
    if result.returncode == 1 and "No solution found" in detail:
        return {"status": "dependency_unresolved"}
    return {"status": "tool_error", "reason": detail[-500:]}
