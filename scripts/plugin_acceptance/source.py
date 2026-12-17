"""标准 Simple 发行源读取与 wheel 下载。"""

from __future__ import annotations

import hashlib
from email.message import Message
from email.parser import Parser
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

from app.plugin.runtime.market_index import SimpleWheelLink, parse_wheel_links

from .common import filename_safe

MAX_WHEEL_BYTES = 512 * 1024 * 1024


async def fetch_links(
    client: httpx.AsyncClient, source: str, package: str
) -> tuple[list[SimpleWheelLink], str | None]:
    """读取单包 Simple 页面，返回 wheel 链接或失败原因。"""
    url = urljoin(source.rstrip("/") + "/", package + "/")
    try:
        response = await client.get(
            url, headers={"Accept": "application/vnd.pypi.simple.v1+html"}
        )
    except httpx.HTTPError:
        return [], "query_failed"
    if response.status_code == 404:
        return [], "not_published"
    if response.status_code != 200:
        return [], "query_failed"
    try:
        return parse_wheel_links(response.text, str(response.url), package), None
    except ValueError:
        return [], "query_failed"


async def download(
    client: httpx.AsyncClient, link: SimpleWheelLink, directory: Path
) -> tuple[Path, str] | None:
    """流式下载单个 wheel 到暂存目录（超过体积上限放弃），返回路径与 SHA-256。"""
    if not filename_safe(link.filename):
        return None
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / link.filename
    digest = hashlib.sha256()
    size = 0
    try:
        async with client.stream("GET", link.url) as response:
            response.raise_for_status()
            with target.open("wb") as stream:
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > MAX_WHEEL_BYTES:
                        raise ValueError("wheel 超过下载体积上限")
                    digest.update(chunk)
                    stream.write(chunk)
    except (httpx.HTTPError, OSError, ValueError):
        target.unlink(missing_ok=True)
        return None
    return target, digest.hexdigest()


def metadata_url(url: str) -> str:
    """按 PEP 658 在路径末尾追加 .metadata，保留查询串、去掉片段。"""
    parts = urlsplit(url)
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path + ".metadata", parts.query, "")
    )


async def fetch_metadata(
    client: httpx.AsyncClient, link: SimpleWheelLink
) -> Message[Any, Any] | None:
    """读取 PEP 658 元数据 sidecar；未声明、失败或摘要不符时返回 None。"""
    declaration = link.metadata_hash
    if declaration is None:
        return None
    algorithm, expected = declaration
    try:
        response = await client.get(metadata_url(link.url))
    except httpx.HTTPError:
        return None
    if response.status_code != 200:
        return None
    content = response.content
    if algorithm:
        try:
            if hashlib.new(algorithm, content).hexdigest() != expected:
                return None
        except (ValueError, TypeError):
            return None
    try:
        return Parser().parsestr(content.decode("utf-8"))
    except UnicodeDecodeError:
        return None
