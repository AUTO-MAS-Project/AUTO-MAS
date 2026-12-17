"""标准 Simple 发行源读取与 wheel 下载。"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from email.message import Message
from email.parser import Parser
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urldefrag, urljoin, urlsplit, urlunsplit

import httpx
from packaging.tags import Tag
from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version

from .common import InputError, filename_safe

MAX_WHEEL_BYTES = 512 * 1024 * 1024
MAX_PAGE_BYTES = 16 * 1024 * 1024
MAX_METADATA_BYTES = 8 * 1024 * 1024


@dataclass(frozen=True)
class SimpleWheelLink:
    """标准 Simple 页面中的一条 wheel 链接及其声明属性。"""

    url: str
    filename: str
    version: Version
    tags: frozenset[Tag]
    yanked: bool
    sha256: str | None
    metadata_hash: tuple[str, str] | None = None


class _Links(HTMLParser):
    """读取 Simple 页面中每个分发文件的链接及标准元数据属性。"""

    def __init__(self) -> None:
        super().__init__()
        self.files: list[dict[str, str | None]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "a" and attributes.get("href"):
            self.files.append(attributes)


def _metadata_declaration(attributes: dict[str, str | None]) -> tuple[str, str] | None:
    """读取 PEP 658 元数据 sidecar 声明；未声明返回 None，声明 true 时算法为空。"""
    raw = attributes.get("data-core-metadata") or attributes.get(
        "data-dist-info-metadata"
    )
    if not raw or raw == "false":
        return None
    if raw == "true":
        return ("", "")
    algorithm, _, digest = raw.partition("=")
    return (algorithm, digest) if algorithm and digest else None


def validate_workflow_inputs(
    *, host_sha: str, wheel_source: str, stage: str, wheel_artifact_name: str
) -> None:
    """校验工作流阶段/发行源参数组合，供 workflow 与本地回归共用。"""
    if not re.fullmatch(r"[0-9a-f]{40}", host_sha):
        raise InputError("host_sha 必须是已完成 SDK 分号的完整提交 SHA")
    if wheel_source not in {"artifact", "release"}:
        raise InputError("wheel_source 必须是 artifact 或 release")
    if stage not in {"candidate", "release"}:
        raise InputError("stage 必须是 candidate 或 release")
    if stage == "release" and wheel_source != "release":
        raise InputError("stage=release 必须搭配 wheel_source=release")
    if wheel_source == "artifact" and not wheel_artifact_name:
        raise InputError("wheel_source=artifact 时 wheel_artifact_name 必填")


def parse_wheel_links(page: str, page_url: str, package: str) -> list[SimpleWheelLink]:
    """解析 Simple 页面中指定发行包的 wheel 链接、撤回标记与 SHA-256 声明。"""
    parser = _Links()
    parser.feed(page)
    parser.close()
    canonical = canonicalize_name(package)
    links: list[SimpleWheelLink] = []
    for attributes in parser.files:
        url, fragment = urldefrag(urljoin(page_url, attributes["href"] or ""))
        filename = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
        if not filename.endswith(".whl"):
            continue
        try:
            name, version, _, tags = parse_wheel_filename(filename)
        except ValueError:
            continue
        if name != canonical:
            continue
        sha256 = None
        if fragment.startswith("sha256="):
            candidate = fragment.removeprefix("sha256=")
            if re.fullmatch(r"[0-9a-f]{64}", candidate):
                sha256 = candidate
        links.append(
            SimpleWheelLink(
                url=url,
                filename=filename,
                version=version,
                tags=frozenset(tags),
                yanked="data-yanked" in attributes,
                sha256=sha256,
                metadata_hash=_metadata_declaration(attributes),
            )
        )
    return links


async def _get_capped(
    client: httpx.AsyncClient,
    url: str,
    limit: int,
    headers: dict[str, str] | None = None,
) -> tuple[int, str | None] | None:
    """流式读取响应体到上限；超限、网络错误返回 None，成功返回状态码与文本。"""
    try:
        async with client.stream("GET", url, headers=headers) as response:
            if response.status_code != 200:
                return response.status_code, None
            chunks: list[bytes] = []
            size = 0
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > limit:
                    return None
                chunks.append(chunk)
            return response.status_code, b"".join(chunks).decode("utf-8", "replace")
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
    status, text = fetched
    if status == 404:
        return [], "not_published"
    if status != 200 or text is None:
        return [], "query_failed"
    try:
        return parse_wheel_links(text, url, package), None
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
    url = metadata_url(link.url)
    fetched = await _get_capped(client, url, MAX_METADATA_BYTES)
    if fetched is None:
        return None
    status, content = fetched
    if status != 200 or content is None:
        return None
    if algorithm:
        try:
            if hashlib.new(algorithm, content.encode("utf-8")).hexdigest() != expected:
                return None
        except (ValueError, TypeError):
            return None
    try:
        return Parser().parsestr(content)
    except ValueError:
        return None
