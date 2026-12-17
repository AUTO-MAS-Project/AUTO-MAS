"""整批配套 wheel 在目标宿主约束下的联合依赖求解。"""

from __future__ import annotations

import os
import platform
import sys
from pathlib import Path
from typing import Any

from app.plugin.errors import PluginError
from app.plugin.types import CORE_DISTRIBUTION_NAME
from app.plugin.uv import precheck
from plugin_acceptance.common import ToolError
from plugin_acceptance.inputs import Context
from plugin_acceptance.upgrade import run_uv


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
        precheck.write_core_metadata(links, str(ctx.sdk), dependencies)
        failures = precheck.write_host_metadata(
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
