"""插件市场：索引元数据刷新并写入 ``Config.plugin_catalog``。

优先读取数据站预生成目录，PyPI JSON 与镜像标准元数据作为兜底（不先装包）。
兜底枚举用包名启发缩小扫描面，不以包名前缀作门禁。
"""

from __future__ import annotations

import asyncio
import html
import os
import re
from time import monotonic
from typing import Any
from zipfile import BadZipFile

import httpx

from app.config import config_manager
from app.core.config import Config
from app.models.config import PluginMeta
from app.plugin.package_indexes import OFFICIAL_MIRROR, index_candidates
from app.plugin.runtime.metadata import license_expression, parse_to_plugin_meta
from app.utils import get_logger
from app.utils.common.proxy_env import proxy_fingerprint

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
_SIMPLE_TIMEOUT = httpx.Timeout(15.0, connect=5.0)
_PYPI = "https://pypi.org"
_CATALOG_URL = "https://data.auto-mas.top/api/v1/files/auto-mas/Client/plugins/download"
_TRUSTED_CATALOG_HOSTS = frozenset({"data.auto-mas.top", "data2.auto-mas.top"})
_ATTEMPTS = 2
# supervise 注入的顺序在本进程内固定。只为市场刷新短暂推迟连接失败的源，不落盘。
_BACKOFF_ERRORS = (httpx.ConnectError, httpx.TimeoutException)
_BACKOFF_SECONDS = 60
_unreachable_until: dict[tuple[str, str], float] = {}
# 开发用：刚发到 PyPI 的插件，数据站目录和 PyPI 总索引都可能还没收录。默认不设（不补）；
# 设为逗号分隔的发行包名时，刷新目录逐个读 PyPI 单包元数据补进目录，插件中心才能看到并安装。
_EXTRA_PACKAGES_ENV = "AUTO_MAS_PLUGIN_EXTRA_PACKAGES"


def _ordered_sources(network: str) -> list[str]:
    """按当前代理的短期失败记录稳定后移来源，不改动 Runtime 下发的候选集合。"""
    now = monotonic()
    for key, until in list(_unreachable_until.items()):
        if until <= now:
            del _unreachable_until[key]
    return sorted(
        index_candidates(), key=lambda url: (network, url) in _unreachable_until
    )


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
    proxy = Config.proxy
    network = proxy_fingerprint(proxy)
    async with httpx.AsyncClient(
        timeout=_SIMPLE_TIMEOUT, follow_redirects=True, proxy=proxy
    ) as client:
        for name in names:
            for source in _ordered_sources(network):
                try:
                    if source == OFFICIAL_MIRROR:
                        response = await client.get(
                            f"{_PYPI}/pypi/{name}/json",
                            headers={"User-Agent": "AUTO-MAS-PluginMarket/2.0"},
                        )
                        response.raise_for_status()
                        payload = _pypi_payload(response, name)
                    else:
                        payload = await market_index.fetch_metadata(
                            client, source, name, proxy=proxy
                        )
                        if payload is None:
                            continue
                    draft = parse_to_plugin_meta(payload)
                except _BACKOFF_ERRORS:
                    _unreachable_until[network, source] = monotonic() + _BACKOFF_SECONDS
                    continue
                except (httpx.HTTPError, ValueError, BadZipFile, EOFError, OSError):
                    continue
                _unreachable_until.pop((network, source), None)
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


async def refresh() -> None:
    """先读数据站，失败时按元数据顺序查询发行源，首个完整结果作为本次目录的唯一依据。"""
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
        for draft in sorted(drafts, key=_install_target):
            target = _install_target(draft)
            entry = current.get(target)
            info = draft.info.model_dump(
                mode="python", include=ENTRY_FIELDS | PRESENTATION_FIELDS
            )
            if last_organizations and (
                organization := last_organizations.get((target[0], target[1]))
            ):
                info["publisher_organization"] = organization
            if entry is None:
                order.append(col.add(PluginMeta, payload={"info": info}))
                continue
            if (
                entry.info.model_dump(
                    mode="python", include=ENTRY_FIELDS | PRESENTATION_FIELDS
                )
                != info
            ):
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
    """按元数据源顺序依次读取，任一候选读取失败便放弃本级结果。

    总索引只补充新包名。连接失败或超时直接换源，索引格式等问题仍可单查已知包。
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

    proxy = Config.proxy
    network = proxy_fingerprint(proxy)
    sources = _ordered_sources(network)
    if not sources:
        raise RuntimeError("没有可用的发行源，已保留原目录")

    async with httpx.AsyncClient(
        timeout=_SIMPLE_TIMEOUT, follow_redirects=True, proxy=proxy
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
                except _BACKOFF_ERRORS:
                    raise
                except httpx.TransportError:
                    if attempt == _ATTEMPTS - 1:
                        raise
                    await asyncio.sleep(0.5 * (attempt + 1))
            return names

        async def fetch_pypi(package: str) -> dict[str, Any] | None:
            """读取官方包元数据，短暂传输失败重试一次，真实下架返回 None。"""
            for attempt in range(_ATTEMPTS):
                try:
                    response = await client.get(
                        f"{_PYPI}/pypi/{package}/json",
                        headers={"User-Agent": "AUTO-MAS-PluginMarket/2.0"},
                    )
                except _BACKOFF_ERRORS:
                    raise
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
        for source in sources:
            try:
                try:
                    hinted = await list_simple(source)
                except _BACKOFF_ERRORS:
                    # 连接失败或读流超时后，不对同一慢源并发补查已知包。
                    raise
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
                            if source == OFFICIAL_MIRROR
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
                if isinstance(error, _BACKOFF_ERRORS):
                    _unreachable_until[network, source] = monotonic() + _BACKOFF_SECONDS
                last_error = error
                logger.warning(
                    f"市场来源读取未完成，尝试下一来源：{source}: {type(error).__name__}"
                )
                continue

            _unreachable_until.pop((network, source), None)
            # 来源读取与提交分开：提交失败直接上抛，不能伪装成来源不可用再覆盖一次。
            await _replace_catalog(drafts, last_organizations=last_organizations)
            logger.info(f"插件市场刷新完成：{len(drafts)} 个插件，来源：{source}")
            return

    raise RuntimeError(
        f"插件市场全部来源读取失败，已保留原目录：{last_error}"
    ) from last_error
