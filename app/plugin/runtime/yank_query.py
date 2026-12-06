"""按注册表核对发行包的撤回状态，供业务后端未启动时调用。"""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import yaml
from packaging.utils import canonicalize_name
from packaging.version import Version

from app.plugin.types import CORE_DISTRIBUTION_NAME, CORE_PLUGIN_NAME

from .market_index import RELEASE_INDEXES, release_yanked


def _installed(registry: Path) -> set[tuple[str, Version]]:
    """只查询活动注册条目，停用的发行插件仍属于当前环境。"""
    document = yaml.safe_load(registry.read_text(encoding="utf-8-sig"))
    if not isinstance(document, dict) or not isinstance(document.get("order"), list):
        raise ValueError("无效的插件注册表索引")
    data = document["data"]
    if not isinstance(data, dict):
        raise ValueError("无效的插件注册表数据")
    releases: set[tuple[str, Version]] = set()
    indexed = set()
    for item in document["order"]:
        uid = item["uid"]
        if item["type"] != "PluginRecord" or uid in indexed:
            raise ValueError("无效的插件注册表索引项")
        indexed.add(uid)
        info = data[uid]["info"]
        if info["source"] == "local":
            continue
        if info["source"] != "installed":
            raise ValueError("未知的插件注册来源")
        package = canonicalize_name(info["package_name"], validate=True)
        core = package == canonicalize_name(CORE_DISTRIBUTION_NAME)
        if core != (info["plugin_name"] == CORE_PLUGIN_NAME):
            raise ValueError("核心插件与发行包身份不一致")
        if not core:
            releases.add((package, Version(info["version"])))
    if indexed != data.keys():
        raise ValueError("插件注册表正文与索引不一致")
    return releases


async def _query_release(
    client: httpx.AsyncClient, package: str, version: Version
) -> dict:
    """某源缺版本或未能查询时换源，首个能识别该发行版本的源提供结论。"""
    attempts = []
    for index in RELEASE_INDEXES:
        try:
            async with asyncio.timeout(10):
                response = await client.get(
                    f"{index}{package}/",
                    headers={"Accept": "application/vnd.pypi.simple.v1+html"},
                    timeout=10,
                    follow_redirects=False,
                )
            response.raise_for_status()
            if response.status_code != 200:
                attempts.append({"source": index, "reason": str(response.status_code)})
                continue
            yanked = release_yanked(response.text, package, version)
            if yanked is not None:
                return {"status": "yanked" if yanked else "ok", "source": index}
            reason = "version_missing"
        except (TimeoutError, httpx.TimeoutException):
            reason = "timeout"
        except httpx.HTTPStatusError as error:
            reason = str(error.response.status_code)
        except (httpx.HTTPError, ValueError):
            reason = "query_failed"
        attempts.append({"source": index, "reason": reason})
    return {"status": "incomplete", "attempts": attempts}


async def query_yanks(
    client: httpx.AsyncClient,
    registry: Path,
    excluded_versions: dict[str, list[str]],
) -> dict:
    """返回当次查询事实及同一操作须保留的排除项；重试、重启均从操作记录传入。"""
    excluded: dict[str, set[Version]] = {}
    for name, values in excluded_versions.items():
        key = canonicalize_name(name, validate=True)
        if not isinstance(values, list):
            raise ValueError("无效的已撤回版本列表")
        excluded.setdefault(key, set()).update(Version(v) for v in values)

    results: list[dict] = []
    status = "ok"
    reason = None
    try:
        packages = sorted(_installed(registry))
    except (OSError, UnicodeError, yaml.YAMLError, KeyError, TypeError, ValueError):
        status, reason = "incomplete", "invalid_registry"
    else:
        slots = asyncio.Semaphore(8)

        async def check(package: str, version: Version, row: dict) -> None:
            async with slots:
                row.update(await _query_release(client, package, version))
                if row["status"] == "yanked":
                    excluded.setdefault(package, set()).add(version)

        try:
            async with asyncio.timeout(60), asyncio.TaskGroup() as group:
                for package, version in packages:
                    row = {
                        "packageName": package,
                        "version": str(version),
                        "status": "incomplete",
                    }
                    results.append(row)
                    group.create_task(check(package, version, row))
        except TimeoutError:
            reason = "deadline"
        if any(row["status"] == "incomplete" for row in results):
            status = "incomplete"
        elif any(version in excluded.get(package, ()) for package, version in packages):
            status = "yanked"

    return {
        "status": status,
        "reason": reason,
        "packages": results,
        "excludedVersions": {
            name: [str(v) for v in sorted(versions)]
            for name, versions in sorted(excluded.items())
        },
    }
