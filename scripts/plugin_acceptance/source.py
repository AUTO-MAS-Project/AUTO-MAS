"""标准 Simple 发行源读取与 wheel 下载。"""

from __future__ import annotations

import hashlib
from email.parser import Parser
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

from app.plugin.runtime.market_index import (
    SimpleWheelLink,
    parse_simple_wheel_links,
)

from .inputs import ToolError, filename_safe

MAX_WHEEL_BYTES = 512 * 1024 * 1024
MAX_PAGE_BYTES = 16 * 1024 * 1024
MAX_METADATA_BYTES = 8 * 1024 * 1024


async def _get_capped(
    client: httpx.AsyncClient,
    url: str,
    limit: int,
    headers: dict[str, str] | None = None,
) -> tuple[int, bytes | None, str] | None:
    """流式读取响应体到上限；超限或网络错误返回 None，成功返回状态码、原始字节与最终 URL。"""
    try:
        async with client.stream("GET", url, headers=headers) as response:
            if response.status_code != 200:
                return response.status_code, None, str(response.url)
            chunks: list[bytes] = []
            size = 0
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > limit:
                    return None
                chunks.append(chunk)
            return response.status_code, b"".join(chunks), str(response.url)
    except httpx.HTTPError:
        return None


async def fetch_links(
    client: httpx.AsyncClient, source: str, package: str
) -> tuple[list[SimpleWheelLink], str | None]:
    """读取单包 Simple 页面，返回 wheel 链接或失败原因。"""
    url = urljoin(source.rstrip("/") + "/", package + "/")
    fetched = await _get_capped(
        client, url, MAX_PAGE_BYTES, {"Accept": "application/vnd.pypi.simple.v1+html"}
    )
    if fetched is None:
        return [], "query_failed"
    status, content, final_url = fetched
    if status == 404:
        return [], "not_published"
    if status != 200 or content is None:
        return [], "query_failed"
    try:
        return (
            parse_simple_wheel_links(
                content.decode("utf-8", "replace"), final_url, package
            ),
            None,
        )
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
    except httpx.HTTPStatusError:
        # 状态检查发生在创建文件前，交给验收报告保留 HTTP 状态码。
        raise
    except OSError as error:
        raise ToolError(f"无法写入暂存制品 {link.filename}") from error
    except (httpx.HTTPError, ValueError):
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
) -> Any | None:
    """读取 PEP 658 元数据 sidecar；未声明、失败或摘要不符时返回 None。"""
    declaration = link.metadata_hash
    if declaration is None:
        return None
    algorithm, expected = declaration
    url = metadata_url(link.url)
    fetched = await _get_capped(client, url, MAX_METADATA_BYTES)
    if fetched is None:
        return None
    status, content, _ = fetched
    if status != 200 or content is None:
        return None
    if algorithm:
        try:
            if hashlib.new(algorithm, content).hexdigest().lower() != expected.lower():
                return None
        except (ValueError, TypeError):
            return None
    try:
        return Parser().parsestr(content.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
