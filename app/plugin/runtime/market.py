"""插件市场：索引元数据刷新并写入 ``Config.plugin_catalog``。

优先读取数据站预生成目录，PyPI JSON 与镜像标准元数据作为兜底（不先装包）。
兜底枚举用包名启发缩小扫描面，不以包名前缀作门禁。
"""

from __future__ import annotations

import asyncio
import html
import os
import re
import time
from typing import Any
from zipfile import BadZipFile

import httpx

from app.config import config_manager
from app.core.config import Config
from app.models.config import PluginMeta
from app.plugin.runtime.metadata import license_expression, parse_to_plugin_meta
from app.plugin.uv.ops import candidates, mark_ok
from app.utils import get_logger

from . import catalog, market_index
from .catalog_protocol import (
    ENTRY_FIELDS,
    PRESENTATION_FIELDS,
    package_key,
    validate_entries,
)

logger = get_logger("插件市场")

_SIMPLE_ANCHOR = re.compile(r">(?P<name>[^<]+)</a>", re.IGNORECASE)
_NAME_HINTS = ("automas", "auto-mas", "auto_mas")
_FETCH_CONCURRENCY = 8
_SIMPLE_TIMEOUT = 45.0
_PYPI = "https://pypi.org"
_PYPISTATS = "https://pypistats.org"
_CATALOG_URL = "https://data.auto-mas.top/api/v1/files/auto-mas/Client/plugins/download"
_TRUSTED_CATALOG_HOSTS = frozenset({"data.auto-mas.top", "data2.auto-mas.top"})
_ATTEMPTS = 3
_STATS_FIELDS = frozenset({"size_bytes", "total_downloads"})
_STATS_TIMEOUT = 8.0
_STATS_TTL_SECONDS = 6 * 60 * 60
_STATS_RETRY_TTL_SECONDS = 15 * 60
# 进程内缓存：同一发行版 6 小时内不重复请求 PyPI，失败结果 15 分钟后重试。
_stats_cache: dict[tuple[str, str], tuple[float, int | None, int | None]] = {}
# 开发用：刚发到 PyPI 的插件，数据站目录和 PyPI 总索引都可能还没收录。默认不设（不补）；
# 设为逗号分隔的发行包名时，刷新目录逐个读 PyPI 单包元数据补进目录，插件中心才能看到并安装。
_EXTRA_PACKAGES_ENV = "AUTO_MAS_PLUGIN_EXTRA_PACKAGES"


def _extra_packages() -> list[str]:
    """读取需要按包名补进目录的发行包，规范化后去重。"""
    text = os.environ.get(_EXTRA_PACKAGES_ENV, "")
    return list(
        dict.fromkeys(package_key(item) for item in text.split(",") if item.strip())
    )


def _pypi_payload(response: httpx.Response, package: str) -> dict[str, Any]:
    """读取并核对单包元数据的来源身份。"""
    data = response.json()
    if not isinstance(data, dict) or not isinstance(info := data.get("info"), dict):
        raise ValueError(f"{package}: PyPI 响应缺少 info 元数据")
    name = info.get("name")
    if not isinstance(name, str) or package_key(name) != package:
        raise ValueError(f"{package}: PyPI 返回的发行包身份不一致")
    return data


async def _extra_drafts(present: set[str]) -> list[PluginMeta]:
    """按包名从 PyPI 补充插件，从首个可用源获取元数据。"""
    names = [name for name in _extra_packages() if name not in present]
    if not names:
        return []
    drafts: list[PluginMeta] = []
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(15.0), follow_redirects=True, proxy=Config.proxy
    ) as client:
        for name in names:
            for source in candidates():
                try:
                    if source == f"{_PYPI}/simple/":
                        response = await client.get(
                            f"{_PYPI}/pypi/{name}/json",
                            headers={"User-Agent": "AUTO-MAS-PluginMarket/2.0"},
                        )
                        response.raise_for_status()
                        payload = _pypi_payload(response, name)
                    else:
                        payload = await market_index.fetch_metadata(
                            client, source, name, proxy=Config.proxy
                        )
                        if payload is None:
                            continue
                    draft = parse_to_plugin_meta(payload)
                except (httpx.HTTPError, ValueError, BadZipFile, EOFError, OSError):
                    continue
                await mark_ok(source)
                if draft is not None:
                    drafts.append(draft)
                break
            else:
                logger.warning(f"按包名补充插件目录失败：{name}")
    if drafts:
        logger.info(
            f"按包名从 PyPI 补充插件目录：{', '.join(d.info.package_name for d in drafts)}"
        )
    return drafts


async def _fetch_wheel_size(
    client: httpx.AsyncClient, package: str, version: str
) -> int | None:
    """读取指定版本的发行文件大小；优先取 wheel，缺 wheel 时退回源码包。"""
    try:
        response = await client.get(f"{_PYPI}/pypi/{package}/{version}/json")
        if response.status_code == 404:
            return None
        response.raise_for_status()
        data = response.json()
    except (httpx.HTTPError, ValueError):
        return None
    urls = data.get("urls") if isinstance(data, dict) else None
    if not isinstance(urls, list):
        return None
    wheels: list[int] = []
    archives: list[int] = []
    for item in urls:
        if not isinstance(item, dict):
            continue
        size = item.get("size")
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
            continue
        archives.append(size)
        if item.get("packagetype") == "bdist_wheel":
            wheels.append(size)
    candidates = wheels or archives
    return max(candidates) if candidates else None


async def _fetch_total_downloads(client: httpx.AsyncClient, package: str) -> int | None:
    """读取 PyPI 累计下载次数（不含镜像）；pypistats 未收录时返回 None。"""
    try:
        response = await client.get(
            f"{_PYPISTATS}/api/packages/{package}/overall?mirrors=false"
        )
        if response.status_code == 404:
            return None
        response.raise_for_status()
        data = response.json()
    except (httpx.HTTPError, ValueError):
        return None
    payload = data.get("data") if isinstance(data, dict) else None
    if not isinstance(payload, list):
        return None
    total = 0
    found = False
    for item in payload:
        if not isinstance(item, dict):
            continue
        # 请求已排除镜像，这里再限定分类，避免接口忽略参数时把镜像流量算进去。
        if item.get("category") not in (None, "without_mirrors"):
            continue
        value = item.get("downloads")
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            total += value
            found = True
    return total if found else None


async def _enrich_stats(drafts: list[PluginMeta]) -> list[PluginMeta]:
    """补充市场卡片展示用的发行包大小与累计下载量。

    统计来自外部公开接口，任何失败都只让对应字段缺失，不阻断目录刷新。
    """
    now = time.monotonic()
    pending: list[tuple[PluginMeta, str, str]] = []
    for draft in drafts:
        package = package_key(draft.info.package_name or "")
        version = str(draft.info.version or "").strip()
        if not package or not version:
            continue
        cached = _stats_cache.get((package, version))
        if cached is not None:
            fetched_at, size, downloads = cached
            ttl = (
                _STATS_TTL_SECONDS
                if (size is not None or downloads is not None)
                else _STATS_RETRY_TTL_SECONDS
            )
            if now - fetched_at < ttl:
                draft.info.size_bytes = size
                draft.info.total_downloads = downloads
                continue
        pending.append((draft, package, version))
    if not pending:
        return drafts

    sem = asyncio.Semaphore(_FETCH_CONCURRENCY)
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(_STATS_TIMEOUT),
        follow_redirects=True,
        proxy=Config.proxy,
        headers={"User-Agent": "AUTO-MAS-PluginMarket/2.0"},
    ) as client:

        async def one(draft: PluginMeta, package: str, version: str) -> None:
            async with sem:
                results = await asyncio.gather(
                    _fetch_wheel_size(client, package, version),
                    _fetch_total_downloads(client, package),
                    return_exceptions=True,
                )
            size = results[0] if isinstance(results[0], int) else None
            downloads = results[1] if isinstance(results[1], int) else None
            _stats_cache[(package, version)] = (time.monotonic(), size, downloads)
            draft.info.size_bytes = size
            draft.info.total_downloads = downloads

        await asyncio.gather(
            *(one(draft, package, version) for draft, package, version in pending)
        )
    return drafts


async def refresh() -> None:
    """先读数据站，失败时按后端成功记录排序查询发行源，首个完整结果作为本次目录的唯一依据。"""
    official = "AUTO_MAS_PLUGIN_INDEX_URL" not in os.environ
    url = os.environ.get("AUTO_MAS_PLUGIN_INDEX_URL", _CATALOG_URL).strip()
    last_organizations: dict[tuple[str, str], str] = {}
    if url:
        # 自定义地址可与内置地址相同，只有经过可信跳转校验的缓存能提供官方标识。
        cache = Config.cache_path / (
            "plugin-market-official-v2-cache.json"
            if official
            else "plugin-market-cache.json"
        )
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(5.0), proxy=Config.proxy
            ) as client:
                snapshot = await catalog.fetch_catalog(
                    client,
                    url,
                    cache,
                    trusted_hosts=_TRUSTED_CATALOG_HOSTS if official else frozenset(),
                )
        except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError) as error:
            logger.warning(
                f"数据站插件目录不可用，改用发行源检索：{type(error).__name__}"
            )
            if official and (previous := catalog.read_cache(cache, url)) is not None:
                last_organizations = {
                    (
                        package_key(entry["package_name"]),
                        entry["plugin_name"],
                    ): organization
                    for entry in previous.document["plugins"]
                    if (organization := entry.get("publisher_organization")) is not None
                }
        else:
            # 缓存保留完整条目用于校验摘要，配置只接收宿主识别的目录字段。
            drafts = [
                PluginMeta.build(
                    info={
                        **{key: entry[key] for key in ENTRY_FIELDS},
                        "license": license_expression(entry["license"]),
                        "icon_png": entry.get("icon_png"),
                        "publisher_organization": entry.get("publisher_organization")
                        if official
                        else None,
                    }
                )
                for entry in snapshot.document["plugins"]
            ]
            drafts += await _extra_drafts(
                {package_key(item.info.package_name) for item in drafts}
            )
            await _enrich_stats(drafts)
            await _replace_catalog(drafts)
            catalog.store_cache(cache, snapshot)
            logger.info(f"数据站插件目录刷新完成：{len(drafts)} 个插件")
            return
    await _refresh_pypi(last_organizations=last_organizations)


def _install_target(meta: PluginMeta) -> tuple[str, str, str]:
    """以发行包、插件和版本绑定安装入口，展示元数据变更不影响安装交接。"""
    info = meta.info
    return package_key(info.package_name), info.plugin_name, info.version


async def _replace_catalog(
    drafts: list[PluginMeta],
    *,
    last_organizations: dict[tuple[str, str], str] | None = None,
) -> None:
    """原子同步完整目录，保留相同安装目标的 UID。"""
    col = Config.plugin_catalog
    async with config_manager.transaction():
        current = {_install_target(item): item for item in col.values()}
        order = []
        synced_fields = ENTRY_FIELDS | PRESENTATION_FIELDS | _STATS_FIELDS
        for draft in sorted(drafts, key=_install_target):
            target = _install_target(draft)
            entry = current.get(target)
            info = draft.info.model_dump(mode="python", include=synced_fields)
            if last_organizations and (
                organization := last_organizations.get((target[0], target[1]))
            ):
                info["publisher_organization"] = organization
            if entry is not None:
                # 统计接口临时失败时沿用同一版本的旧值，避免卡片信息闪烁消失。
                if (
                    info.get("size_bytes") is None
                    and entry.info.version == draft.info.version
                ):
                    info["size_bytes"] = entry.info.size_bytes
                if info.get("total_downloads") is None:
                    info["total_downloads"] = entry.info.total_downloads
            if entry is None:
                order.append(col.add(PluginMeta, payload={"info": info}))
                continue
            if entry.info.model_dump(mode="python", include=synced_fields) != info:
                await entry.update(PluginMeta.build(info=info), check_visibility=False)
            order.append(entry.uid)

        previous_order = list(col.keys())
        if order != previous_order:
            retained = set(order)
            for uid in previous_order:
                if uid not in retained:
                    col.remove(uid)
            col.set_order(order)
            await col.commit()


async def _refresh_pypi(
    *, last_organizations: dict[tuple[str, str], str] | None = None
) -> None:
    """按上次成功源、官方源、其余镜像依次读取，任一候选读取失败便放弃本级结果。

    总索引只补充新包名；失败后仍独立查询已知包。全部来源失败才保留旧目录，
    首个查询完整的来源直接替换目录，包括空结果，不与其他来源或旧版本混合。
    """
    col = Config.plugin_catalog
    # 已有目录 + 已装包名作种子（simple 启发扫不到时仍能刷新）
    seed: set[str] = set()
    for meta in col.values():
        text = str(meta.info.package_name or "").strip()
        if text:
            seed.add(package_key(text))
    for record in Config.plugin_registry.values():
        if record.info.is_core:
            continue
        text = str(record.info.package_name or "").strip()
        if text:
            seed.add(package_key(text))
    seed.update(_extra_packages())

    timeout = httpx.Timeout(_SIMPLE_TIMEOUT)
    proxy = Config.proxy

    async with httpx.AsyncClient(
        timeout=timeout, follow_redirects=True, proxy=proxy
    ) as client:

        async def list_simple(simple_url: str) -> list[str]:
            """读取包索引的 simple 页面，提取并按规范化名称去重发行包列表。"""
            names: list[str] = []
            seen: set[str] = set()
            for attempt in range(_ATTEMPTS):
                names.clear()
                seen.clear()
                try:
                    async with client.stream(
                        "GET",
                        simple_url,
                        headers={
                            "User-Agent": "AUTO-MAS-PluginMarket/2.0",
                            "Accept": "application/vnd.pypi.simple.v1+html",
                        },
                    ) as response:
                        response.raise_for_status()
                        async for line in response.aiter_lines():
                            for match in _SIMPLE_ANCHOR.finditer(line):
                                name = html.unescape(match.group("name")).strip()
                                name = name.rstrip("/").split("/")[-1]
                                key = package_key(name)
                                if (
                                    not name
                                    or key in seen
                                    or not any(hint in key for hint in _NAME_HINTS)
                                ):
                                    continue
                                seen.add(key)
                                names.append(name)
                    if not names:
                        raise ValueError("发行源总索引未找到候选项目")
                    break
                except httpx.TransportError:
                    if attempt == _ATTEMPTS - 1:
                        raise
                    await asyncio.sleep(0.5 * (attempt + 1))
            return names

        async def fetch_pypi(package: str) -> dict[str, Any] | None:
            """读取官方包元数据，短暂传输失败最多尝试三次，真实下架返回 None。"""
            for attempt in range(_ATTEMPTS):
                try:
                    response = await client.get(
                        f"{_PYPI}/pypi/{package}/json",
                        headers={"User-Agent": "AUTO-MAS-PluginMarket/2.0"},
                    )
                except httpx.TransportError:
                    if attempt == _ATTEMPTS - 1:
                        raise
                    await asyncio.sleep(0.5 * (attempt + 1))
                else:
                    if response.status_code == 404:
                        return None
                    response.raise_for_status()
                    return _pypi_payload(response, package)
            return None

        last_error: Exception | None = None
        for source in candidates():
            try:
                try:
                    hinted = await list_simple(source)
                except (httpx.HTTPError, ValueError) as error:
                    # 发现新包失败不等于单包接口失效；无已知候选时才无法继续本级查询。
                    logger.debug(f"市场索引暂不可用：{source}: {type(error).__name__}")
                    if not seed:
                        raise
                    hinted = []
                names = sorted(seed | {package_key(name) for name in hinted})
                sem = asyncio.Semaphore(_FETCH_CONCURRENCY)

                async def one(name: str) -> PluginMeta | None:
                    """仅从本级来源读取候选元数据，明确不存在或不符合市场门禁的包不入目录。"""
                    async with sem:
                        payload = (
                            await fetch_pypi(name)
                            if source == f"{_PYPI}/simple/"
                            else await market_index.fetch_metadata(
                                client, source, name, proxy=proxy
                            )
                        )
                    if payload is None:
                        return None
                    return parse_to_plugin_meta(payload)

                # 收齐本级结果再切源，避免遗留请求或复用较高优先级来源的半份目录。
                results = await asyncio.gather(
                    *(one(name) for name in names), return_exceptions=True
                )
                drafts: list[PluginMeta] = []
                for result in results:
                    if isinstance(result, BaseException):
                        raise result
                    if result is not None:
                        drafts.append(result)
                validate_entries(
                    [
                        {key: getattr(item.info, key) for key in ENTRY_FIELDS}
                        for item in drafts
                    ]
                )
            except (
                httpx.HTTPError,
                ValueError,
                BadZipFile,
                EOFError,
                OSError,
            ) as error:
                last_error = error
                logger.warning(
                    f"市场来源读取未完成，尝试下一来源：{source}: {type(error).__name__}"
                )
                continue

            # 来源读取与提交分开：提交失败直接上抛，不能伪装成来源不可用再覆盖一次。
            await _enrich_stats(drafts)
            await _replace_catalog(drafts, last_organizations=last_organizations)
            await mark_ok(source)
            logger.info(f"插件市场刷新完成：{len(drafts)} 个插件，来源：{source}")
            return

    raise RuntimeError(
        f"插件市场全部来源读取失败，已保留原目录：{last_error}"
    ) from last_error
