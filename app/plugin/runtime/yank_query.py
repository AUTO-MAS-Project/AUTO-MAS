"""按注册表核对发行包的撤回状态，供业务后端未启动时调用。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from zipfile import BadZipFile

import httpx
import yaml
from packaging.utils import canonicalize_name
from packaging.version import Version

from app.core.operation_restore import read_hot_update_rollback_registry

from .market_index import release_yanked
from .registry_read import installed_release, registry_document_infos, registry_infos

_PYPI_INDEX = "https://pypi.org/simple/"


def _installed(registry: Path) -> set[tuple[str, Version]]:
    """只查询活动注册条目，停用的发行插件仍属于当前环境。"""
    return {
        release
        for info in registry_infos(registry)
        if (release := installed_release(info)) is not None
    }


async def _query_release(
    client: httpx.AsyncClient, package: str, version: Version
) -> dict:
    """从 PyPI 核对现装版本，避免下载镜像滞后的撤回标记放行启动。"""
    failure: dict = {"source": _PYPI_INDEX}
    try:
        async with asyncio.timeout(10):
            for attempt in range(2):
                if attempt:
                    await asyncio.sleep(0.1)
                try:
                    response = await client.get(
                        f"{_PYPI_INDEX}{package}/",
                        headers={"Accept": "application/vnd.pypi.simple.v1+html"},
                        timeout=5,
                        follow_redirects=False,
                    )
                except (
                    httpx.TimeoutException,
                    httpx.ConnectError,
                    httpx.ReadError,
                    httpx.RemoteProtocolError,
                ):
                    if attempt:
                        raise
                    continue
                if response.status_code not in (502, 503, 504) or attempt:
                    break
        if response.status_code == 200:
            yanked = release_yanked(response.text, package, version)
            if yanked is not None:
                return {"status": "yanked" if yanked else "ok", "source": _PYPI_INDEX}
            reason = "version_missing"
        else:
            reason = "not_found" if response.status_code == 404 else "http_error"
            failure["httpStatus"] = response.status_code
    except (TimeoutError, httpx.TimeoutException):
        reason = "timeout"
    except (httpx.HTTPError, ValueError):
        reason = "query_failed"
    return {
        "status": "incomplete",
        "attempts": [dict(failure, reason=reason)],
    }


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


async def query_rollback_yanks(
    client: httpx.AsyncClient,
    app_root: Path,
    data_root: Path,
    operation_id: str,
    excluded_versions: dict[str, list[str]],
) -> dict:
    try:
        registry = read_hot_update_rollback_registry(app_root, data_root, operation_id)
        entries = () if registry is None else registry_document_infos(registry)
        releases = {
            release
            for info in entries
            if (release := installed_release(info)) is not None
        }
    except (
        OSError,
        BadZipFile,
        UnicodeError,
        yaml.YAMLError,
        KeyError,
        TypeError,
        ValueError,
        RuntimeError,
    ):
        result = await query_package_yanks(client, set(), excluded_versions)
        return dict(result, status="incomplete", reason="invalid_rollback_registry")
    return await query_package_yanks(client, releases, excluded_versions)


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

    async def check(package: str, version: Version, row: dict) -> None:
        async with slots:
            row.update(await _query_release(client, package, version))
            if row["status"] == "yanked":
                excluded.setdefault(package, set()).add(version)

    try:
        async with asyncio.timeout(60), asyncio.TaskGroup() as group:
            for package, version in sorted(packages):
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
