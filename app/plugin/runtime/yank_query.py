"""按注册表核对发行包的撤回状态，供业务后端未启动时调用。"""

from __future__ import annotations

import asyncio
from collections.abc import Collection
from itertools import groupby
from pathlib import Path

import httpx
import yaml
from packaging.utils import canonicalize_name
from packaging.version import Version

from ..package_indexes import remember_source, source_candidates
from .market_index import release_yanked
from .registry_read import installed_release, registry_infos


def _installed(registry: Path) -> set[tuple[str, Version]]:
    """只查询活动注册条目，停用的发行插件仍属于当前环境。"""
    return {
        release
        for info in registry_infos(registry)
        if (release := installed_release(info)) is not None
    }


async def _query_package(
    client: httpx.AsyncClient, source: str, package: str, versions: Collection[Version]
) -> dict[Version, dict]:
    """同一轮只取一次包索引，按版本核对现装及候选的撤回状态。"""
    failure: dict = {"source": source}

    def incomplete(reason: str) -> dict:
        return {
            "status": "incomplete",
            "attempts": [dict(failure, reason=reason)],
        }

    try:
        async with asyncio.timeout(6):
            response = await client.get(
                f"{source}{package}/",
                headers={"Accept": "application/vnd.pypi.simple.v1+html"},
                timeout=5,
                follow_redirects=False,
            )
        if response.status_code == 200:
            page = response.text
            return {
                version: (
                    incomplete("version_missing")
                    if (yanked := release_yanked(page, package, version)) is None
                    else {"status": "yanked" if yanked else "ok", "source": source}
                )
                for version in versions
            }
        reason = "not_found" if response.status_code == 404 else "http_error"
        failure["httpStatus"] = response.status_code
    except (TimeoutError, httpx.TimeoutException):
        reason = "timeout"
    except (httpx.HTTPError, ValueError):
        reason = "query_failed"
    return {version: incomplete(reason) for version in versions}


async def query_yanks(
    client: httpx.AsyncClient,
    registry: Path,
    excluded_versions: dict[str, list[str]],
    additional_packages: set[tuple[str, Version]] | None = None,
) -> dict:
    """返回当次查询事实及同一操作须保留的排除项；重试、重启均从操作记录传入。"""
    try:
        packages = _installed(registry) | (additional_packages or set())
    except (OSError, UnicodeError, yaml.YAMLError, KeyError, TypeError, ValueError):
        result = await query_package_yanks(client, set(), excluded_versions)
        return dict(result, status="incomplete", reason="invalid_registry")
    return await query_package_yanks(client, packages, excluded_versions)


async def query_package_yanks(
    client: httpx.AsyncClient,
    packages: set[tuple[str, Version]],
    excluded_versions: dict[str, list[str]],
) -> dict:
    """候选锁、回退环境及现装注册表共用同一发行源核验。"""
    excluded: dict[str, set[Version]] = {}
    for name, values in excluded_versions.items():
        key = canonicalize_name(name, validate=True)
        if not isinstance(values, list):
            raise ValueError("无效的已撤回版本列表")
        excluded.setdefault(key, set()).update(Version(v) for v in values)

    packages = {
        (canonicalize_name(name, validate=True), version) for name, version in packages
    }
    results: list[dict] = []
    status = "ok"
    reason = None
    slots = asyncio.Semaphore(8)

    pending: dict[str, dict[Version, dict]] = {}
    for package, pins in groupby(sorted(packages), key=lambda pin: pin[0]):
        rows = {
            version: {
                "packageName": package,
                "version": str(version),
                "status": "incomplete",
            }
            for _, version in pins
        }
        pending[package] = rows
        results.extend(rows.values())

    async def check(source: str, package: str, rows: dict[Version, dict]) -> None:
        async with slots:
            found = await _query_package(client, source, package, rows)
            for version, result in found.items():
                if result["status"] == "incomplete":
                    rows[version].setdefault("attempts", []).extend(result["attempts"])
                    continue
                row = rows.pop(version)
                row.pop("attempts", None)
                row.update(result)
                if result["status"] == "yanked":
                    excluded.setdefault(package, set()).add(version)

    try:
        async with asyncio.timeout(60):
            for source in source_candidates():
                if not pending:
                    break
                async with asyncio.TaskGroup() as group:
                    for package, rows in pending.items():
                        group.create_task(check(source, package, rows))
                pending = {name: rows for name, rows in pending.items() if rows}
                if not pending:
                    remember_source(source)
                    break
    except TimeoutError:
        reason = "deadline"
    if any(row["status"] == "incomplete" for row in results):
        status = "incomplete"
        reason = reason or next(
            row["attempts"][-1]["reason"]
            for row in results
            if row["status"] == "incomplete"
        )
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
