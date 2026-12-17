"""随发行标签交付的插件表，供安装、升级预检与宿主配置迁移共用。"""

from __future__ import annotations

import asyncio
import re
from functools import cache
from pathlib import Path
from typing import Literal, Self

import httpx
from packaging.utils import canonicalize_name
from packaging.version import Version
from pydantic import BaseModel, Field, field_validator, model_validator

from app.plugin.types import PLUGIN_ID_PATTERN

MANIFEST = Path(__file__).resolve().parents[3] / "res/version-plugins.json"
_RELEASE = re.compile(r"v\d+\.\d+\.\d+(?:-beta\.\d+)?")
_REPOSITORIES = (
    "https://raw.githubusercontent.com/AUTO-MAS-Project/AUTO-MAS",
    "https://cnb.cool/AUTO-MAS-Project/AUTO-MAS/-/git/raw",
)


def release_version(tag: str) -> Version:
    """仅接受项目发行标签，beta 节点按版本号数值排序。"""
    if not _RELEASE.fullmatch(tag):
        raise ValueError(f"无效的发行标签：{tag}")
    return Version(tag)


class ReleasePlugin(BaseModel):
    pluginName: str
    packageName: str
    minVersion: str | None = None
    configTypes: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_identity(self) -> Self:
        if not PLUGIN_ID_PATTERN.fullmatch(self.pluginName):
            raise ValueError("无效插件 ID")
        canonicalize_name(self.packageName, validate=True)
        if self.minVersion is not None:
            Version(self.minVersion)
        return self


class VersionPlugins(BaseModel):
    schema_version: Literal[1] = Field(alias="schema")
    targetVersion: str | None
    presets: list[ReleasePlugin] = Field(min_length=1)
    adapters: list[ReleasePlugin]
    companions: list[ReleasePlugin]
    migrations: dict[str, list[str]]
    pending: list[str]

    @field_validator("migrations")
    @classmethod
    def validate_releases(cls, nodes: dict[str, list[str]]) -> dict[str, list[str]]:
        for tag in nodes:
            release_version(tag)
        return nodes

    @model_validator(mode="after")
    def check_references(self) -> Self:
        plugins = [*self.presets, *self.adapters, *self.companions]
        identities = {entry.pluginName for entry in plugins}
        packages = {canonicalize_name(entry.packageName) for entry in plugins}
        if len(plugins) != len(identities) or len(plugins) != len(packages):
            raise ValueError("发行表中的插件 ID 或包名重复")
        types = [kind for entry in self.adapters for kind in entry.configTypes]
        if len(types) != len(set(types)) or any(p.configTypes for p in self.presets):
            raise ValueError("发行表中的配置类型归属无效")
        for node in [*self.migrations.values(), self.pending]:
            if len(node) != len(set(node)) or set(node) - identities:
                raise ValueError("补装节点包含重复或未知的插件")
        return self

    def upgrade_plan(self, target: str, origin: str | None) -> dict:
        """新装只取预置清单，升级取最初已装版本之后的每个节点。"""
        end = release_version(target)
        start = release_version(origin) if origin is not None else None
        if (
            self.targetVersion != target
            or self.pending
            or any(release_version(tag) > end for tag in self.migrations)
        ):
            raise ValueError("插件表与目标发行版本不匹配")
        nodes = {
            tag: self.migrations[tag]
            for tag in sorted(self.migrations, key=release_version)
            if start is not None and start < release_version(tag) <= end
        }
        return {
            "presets": [p.model_dump() for p in self.presets],
            "adapters": [p.model_dump() for p in self.adapters],
            "companions": [p.model_dump() for p in self.companions],
            "migrations": nodes,
        }


@cache
def bundled_plugins() -> VersionPlugins:
    """从源码目录读取本版本的表；损坏时在使用它的步骤报错。"""
    return VersionPlugins.model_validate_json(MANIFEST.read_bytes())


async def query_version_plugins(
    client: httpx.AsyncClient,
    target: str,
    origin: str | None = None,
    *,
    manifest: Path | None = None,
    preferred_source: Literal["github", "cnb"] | None = None,
    fallback: bool = False,
) -> dict:
    """在目标标签读取清单，返回 (原升级起点, 目标] 的全部补装节点。"""
    end = release_version(target)
    start = release_version(origin) if origin is not None else None
    if start is not None and start > end:
        raise ValueError("升级起点高于目标版本")
    result = {"originVersion": origin, "targetVersion": target}

    def parse(content: bytes, source: str) -> dict:
        try:
            table = VersionPlugins.model_validate_json(content)
            if table.targetVersion != target:
                return {"source": source, "reason": "target_mismatch"}
            return dict(result, status="ok", **table.upgrade_plan(target, origin))
        except ValueError:
            return {"source": source, "reason": "invalid_manifest"}

    async def fetch(repository: str) -> dict:
        url = f"{repository}/{target}/res/version-plugins.json"
        try:
            async with asyncio.timeout(10):
                response = await client.get(url, timeout=10, follow_redirects=True)
            if response.status_code != 200:
                return {
                    "source": url,
                    "reason": "not_found"
                    if response.status_code == 404
                    else "http_error",
                    "httpStatus": response.status_code,
                }
            return parse(response.content, url)
        except (TimeoutError, httpx.TimeoutException):
            return {"source": url, "reason": "timeout"}
        except httpx.HTTPError:
            return {"source": url, "reason": "connection_error"}

    attempts = []
    # 指定发行源时必须重新确认，显式的纯本地检查仅供构建和校验使用。
    if manifest is not None and not fallback:
        try:
            outcome = parse(manifest.read_bytes(), "local")
        except FileNotFoundError:
            outcome = {"source": "local", "reason": "not_found"}
        except OSError:
            outcome = {"source": "local", "reason": "read_error"}
        if outcome.get("status") == "ok":
            return outcome
        attempts.append(outcome)
    if (manifest is None or fallback) and preferred_source is not None:
        repositories = (
            _REPOSITORIES if preferred_source == "github" else _REPOSITORIES[::-1]
        )
        for repository in repositories:
            outcome = await fetch(repository)
            if outcome.get("status") == "ok":
                return outcome
            attempts.append(outcome)
    elif manifest is None or fallback:
        async with asyncio.TaskGroup() as group:
            tasks = [
                group.create_task(fetch(repository)) for repository in _REPOSITORIES
            ]
            for completed in asyncio.as_completed(tasks):
                outcome = await completed
                if outcome.get("status") == "ok":
                    for task in tasks:
                        task.cancel()
                    return outcome
                attempts.append(outcome)
    reason = next(
        (a["reason"] for a in attempts if a["reason"] != "not_found"), "not_found"
    )
    return dict(
        result,
        status="missing" if reason == "not_found" else "incomplete",
        reason=reason,
        attempts=attempts,
    )
