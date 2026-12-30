"""只读预检使用的 uv 可执行文件及发行源选择。"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from packaging.version import InvalidVersion, Version

from ..errors import PluginError
from ..package_indexes import remember_source, source_candidates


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


def candidates() -> list[str]:
    """返回本轮去重后的发行源顺序。"""
    from app.core.config import Config

    return source_candidates(Config.cache_path)


async def mark_ok(mirror_url: str) -> None:
    """记录已成功的内置发行源。"""
    from app.core.config import Config

    remember_source(mirror_url, Config.cache_path)
