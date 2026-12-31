"""只读预检使用的 uv 可执行文件及发行源选择。"""

from __future__ import annotations

import os
import shutil
import sys
from ipaddress import IPv6Address, ip_address
from pathlib import Path
from urllib.parse import urlsplit

from packaging.version import InvalidVersion, Version

from ..package_indexes import source_candidates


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
        from ..errors import PluginError

        raise PluginError(
            "未找到 uv：请通过 AUTO-MAS-Runtime 安装，或在系统 PATH 中提供 uv"
        )
    os.environ["AUTO_MAS_UV_EXE"] = uv_path
    return uv_path


def _loopback(host: str) -> bool:
    host = host.rstrip(".")
    try:
        address = ip_address(host)
    except ValueError:
        return host == "localhost" or host.endswith(".localhost")
    if isinstance(address, IPv6Address) and address.ipv4_mapped:
        return address.ipv4_mapped.is_loopback
    return address.is_loopback


def _sources(*, allow_relay: bool) -> list[str]:
    # Runtime 用分号连接有序列表。显式空串表示离线，不能回填默认源。
    policy = os.environ.get("AUTO_MAS_MIRROR_PACKAGE_INDEX")
    if policy is None:
        return source_candidates()
    sources: list[str] = []
    for position, value in enumerate(policy.split(";")):
        url = value.strip().rstrip("/") + "/"
        try:
            parsed = urlsplit(url)
            host, port = parsed.hostname, parsed.port
        except ValueError:
            continue
        if (
            not host
            or parsed.username is not None
            or parsed.query
            or parsed.fragment
            or "\\" in url
            or any(c.isspace() for c in url)
        ):
            continue
        if _loopback(host):
            if not (
                allow_relay
                and position == 0
                and parsed.scheme == "http"
                and port
                and parsed.path == "/simple/"
            ):
                continue
        elif parsed.scheme != "https":
            continue
        if url not in sources:
            sources.append(url)
    return sources


def index_candidates() -> list[str]:
    """逐源求解和元数据查询只访问 HTTPS 上游，避免中继内部换源。"""
    return _sources(allow_relay=False)


def install_candidates() -> list[str]:
    """下载制品保留 Runtime 首项回环中继和后续直连源。"""
    return _sources(allow_relay=True)


def candidates() -> list[str]:
    """旧的只读预检入口，默认禁用回环中继。"""
    return index_candidates()


async def mark_ok(mirror_url: str) -> None:
    """兼容旧调用方。只有 Runtime 可以记录制品下载结果。"""
