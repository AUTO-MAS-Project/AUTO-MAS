"""在线后端与启动修复共用的等价联合求解输入构造器。

本模块严格保持零宿主运行时导入与零磁盘写入，不导入 ``app.core`` 或任何业务插件，
也不修改 ``sys.path``、配置或任务数据。在线 HTTP 入口与业务后端停机后的本地只读入口
共用同一构造内核，确保在相同平台、源、目标 SDK 和插件集合下产出等价求解输入与展示条目。
"""

from __future__ import annotations

import hashlib
import importlib.metadata as importlib_metadata
import json
import os
import platform as std_platform
import re
import site
import subprocess
import sys
import time
import tomllib
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import yaml
from packaging.markers import InvalidMarker, Marker
from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    model_serializer,
)

from app.plugin.compliance.service_declarations import scan_static_plugin_services
from app.plugin.requirements import without_yanked_pin_exemption
from app.plugin.runtime.core_version import (
    CoreMetadataError,
    CoreVersionConflict,
    actual_core_version,
    source_core_version,
)
from app.plugin.runtime.legacy_game_config import (
    PLUGINS as GAME_PLUGINS,
)
from app.plugin.runtime.legacy_game_config import (
    RECORD as GAME_MIGRATION_RECORD,
)
from app.plugin.runtime.legacy_game_config import (
    collection_entries,
    legacy_client_path,
    legacy_emulator_kinds,
    legacy_users,
)
from app.plugin.runtime.metadata import distribution_import_name, read_plugin_metadata
from app.plugin.runtime.registry_read import installed_release, registry_infos
from app.plugin.runtime.version_plugins import (
    VersionPlugins,
    release_version,
)
from app.plugin.types import (
    CORE_DISTRIBUTION_NAME,
    CORE_PLUGIN_NAME,
)

OperationKind = Literal[
    "first_run",
    "existing_install_repair",
    "full_upgrade",
    "same_sdk_hot_update",
    "online_plugin_batch",
]

SdkKind = Literal["release", "dev_revision"]
SdkSource = Literal["installed_package", "source_tree", "source_commit", "explicit"]
PluginAction = Literal["keep", "install", "upgrade", "uninstall", "uninstall_blocked"]

_QUERY_INCOMPLETE_CODES = frozenset(
    {
        "QUERY_INCOMPLETE",
        "RELEASE_MANIFEST_MISSING",
        "TARGET_APP_VERSION_MISSING",
        "TARGET_HOST_METADATA_MISSING",
    }
)

_CORE_CANON = canonicalize_name(CORE_DISTRIBUTION_NAME)
_SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
_ULID_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_ULID_RE = re.compile(r"^[0-7][0-9A-HJKMNP-TV-Z]{25}$")


def new_operation_id() -> str:
    """生成符合 T01 契约的 26 位大写 Crockford Base32 ULID（首字符 <= '7'）。"""
    timestamp_ms = int(time.time() * 1000) & ((1 << 48) - 1)
    rand_bits = int.from_bytes(os.urandom(10), "big")
    value = (timestamp_ms << 80) | rand_bits
    chars = ["0"] * 26
    for idx in range(25, -1, -1):
        chars[idx] = _ULID_ALPHABET[value & 0x1F]
        value >>= 5
    return "".join(chars)


# 与 app/plugin/uv/ops.py 保持同一镜像优先级顺序。
DEFAULT_MIRRORS = {
    "https://mirrors.aliyun.com/pypi/simple/": "aliyun",
    "https://pypi.tuna.tsinghua.edu.cn/simple/": "tsinghua",
    "https://pypi.mirrors.ustc.edu.cn/simple/": "ustc",
    "https://pypi.org/simple/": "pypi",
}


# 平台归一化及确定性 PEP 508 marker 环境映射（与 T01 平台标识对齐）。
_PLATFORM_SPECS: dict[str, dict[str, str]] = {
    "win32-x64": {
        "os_name": "nt",
        "sys_platform": "win32",
        "platform_system": "Windows",
        "platform_machine": "AMD64",
    },
    "linux-x64": {
        "os_name": "posix",
        "sys_platform": "linux",
        "platform_system": "Linux",
        "platform_machine": "x86_64",
    },
    "linux-arm64": {
        "os_name": "posix",
        "sys_platform": "linux",
        "platform_system": "Linux",
        "platform_machine": "aarch64",
    },
}

_PLATFORM_ALIASES: dict[str, str] = {
    "win32": "win32-x64",
    "win_amd64": "win32-x64",
    "windows-x64": "win32-x64",
    "windows-amd64": "win32-x64",
    "linux": "linux-x64",
    "linux-amd64": "linux-x64",
    "linux-aarch64": "linux-arm64",
}

_LOCALE_FALLBACKS: dict[str, tuple[str, ...]] = {
    "zh-CN": ("zh-CN", "zh_CN", "en-US", "en"),
    "zh-TW": ("zh-TW", "zh_TW", "zh-CN", "zh_CN", "en-US", "en"),
    "en-US": ("en-US", "en"),
    "ja-JP": ("ja-JP", "ja", "en-US", "en"),
    "de-DE": ("de-DE", "de_DE", "de", "en-US", "en"),
    "sv-SE": ("sv-SE", "sv_SE", "sv", "en-US", "en"),
}


class SolverInputError(ValueError):
    """求解输入构造失败（配置损坏、目标 SDK 失配或非法请求）。"""

    def __init__(
        self, code: str, message: str, *, query_incomplete: bool = False
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        # 所有查询未完成 / 缺少目标元数据错误一律统一标记为可重试，避免各分支漏传。
        self.query_incomplete = query_incomplete or code in _QUERY_INCOMPLETE_CODES

    @classmethod
    def incomplete(cls, code: str, message: str) -> SolverInputError:
        """构造统一的可重试查询未完成错误。"""
        return cls(code, message, query_incomplete=True)

    def detail(self) -> dict[str, Any]:
        detail: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.query_incomplete:
            detail.update(queryIncomplete=True, retryable=True)
        return detail


class CatalogPluginInput(BaseModel):
    """T02 catalog 提供的单个发行插件条目。"""

    model_config = ConfigDict(extra="ignore")

    pluginName: str
    packageName: str
    minVersion: str | None = None
    configTypes: list[str] = Field(default_factory=list)


class CatalogInput(BaseModel):
    """T02 catalog 查询产出或本地 version-plugins 切片。"""

    model_config = ConfigDict(extra="ignore")

    status: Literal["ok", "missing", "incomplete"] | None = None
    originVersion: str | None = None
    targetVersion: str | None = None
    presets: list[CatalogPluginInput] = Field(default_factory=list)
    adapters: list[CatalogPluginInput] = Field(default_factory=list)
    companions: list[CatalogPluginInput] = Field(default_factory=list)
    migrations: dict[str, list[str]] = Field(default_factory=dict)


class RequestedPluginChange(BaseModel):
    """用户在批量安装/升级中请求的插件变更条目。"""

    model_config = ConfigDict(extra="forbid")

    pluginName: str | None = None
    packageName: str
    specifier: str = ""
    version: str | None = None
    requiresDist: list[str] = Field(default_factory=list)
    requires: list[str] = Field(default_factory=list)
    displayNameI18n: dict[str, str] = Field(default_factory=dict)
    descriptionI18n: dict[str, str] = Field(default_factory=dict)
    tagsI18n: dict[str, list[str]] = Field(default_factory=dict)


class SolverTargetInput(BaseModel):
    """目标运行环境与 SDK 指定参数。"""

    model_config = ConfigDict(extra="forbid")

    appVersion: str | None = None
    originAppVersion: str | None = None
    targetSourceCommit: str | None = None
    sdkVersion: str | None = None
    pythonVersion: str | None = None
    platform: str | None = None
    sourceChannel: str | None = None


class SolverSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    simpleUrl: str


class SolverInputRequest(BaseModel):
    """在线与离线构造入口共享的请求模型。"""

    model_config = ConfigDict(extra="forbid")

    operationKind: OperationKind = "online_plugin_batch"
    operationId: str | None = None
    target: SolverTargetInput = Field(default_factory=SolverTargetInput)
    sources: list[str | SolverSource] | None = None
    catalog: CatalogInput | None = None
    includePresets: bool | None = None
    migrationSelection: Literal["referenced", "all"] = "referenced"
    excludedVersions: dict[str, list[str]] = Field(default_factory=dict)
    requestedInstalls: list[RequestedPluginChange] = Field(default_factory=list)
    confirmedUninstalls: list[str] = Field(default_factory=list)
    hostDependencies: list[str] | None = None
    hostConstraints: list[str] | None = None
    pyprojectToml: str | None = None
    uvLock: str | None = None
    locale: str = "zh-CN"


class SolverTargetOut(BaseModel):
    """T07 Runtime 可直接消费的目标运行环境与 SDK 信息。"""

    model_config = ConfigDict(extra="forbid")

    appVersion: str
    sdkVersion: str
    pythonVersion: str
    platform: str
    targetSourceCommit: str | None = None
    sourceChannel: str | None = None

    @model_serializer(mode="wrap")
    def _serialize(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data = handler(self)
        if data.get("targetSourceCommit") is None:
            data.pop("targetSourceCommit", None)
        if data.get("sourceChannel") is None:
            data.pop("sourceChannel", None)
        return data


class RuntimeSolverInputOut(BaseModel):
    """在线与离线构造产出的 T07 联合求解输入结构。"""

    model_config = ConfigDict(extra="forbid")

    schemaVersion: Literal[1]
    operationId: str
    target: SolverTargetOut
    sources: list[SolverSource]
    hostDependencies: list[str]
    hostConstraints: list[str]
    requirements: list[str]
    sdkPinnedPackages: list[str]
    excludedVersions: dict[str, list[str]]


class SdkIdentityOut(BaseModel):
    """外层展示与诊断用的目标 SDK 身份详情。"""

    model_config = ConfigDict(extra="forbid")

    packageName: str
    version: str
    kind: SdkKind
    isDevRevision: bool
    isPrerelease: bool
    devNumber: int | None
    baseRelease: str
    releaseTarget: str
    exactSpecifier: str
    source: SdkSource


class AffectedDataOut(BaseModel):
    """只读配置扫描统计的受影响托管、计划与游戏数量。"""

    model_config = ConfigDict(extra="forbid")

    scripts: int
    plans: int
    games: int
    configTypes: list[str]


class SdkRequirementMatchOut(BaseModel):
    """插件对目标 SDK 的 PEP 440 匹配诊断结果。"""

    model_config = ConfigDict(extra="forbid")

    declared: bool
    raw: list[str]
    specifier: str
    matchesTarget: bool
    exactMatch: bool
    declaredSdkKind: Literal["dev_revision", "release", "mixed", "unspecified"]
    targetSdkVersion: str
    targetSdkKind: SdkKind


class SolverPluginItemOut(BaseModel):
    """供预览与修复页展示的单个插件条目。"""

    model_config = ConfigDict(extra="forbid")

    pluginName: str
    packageName: str
    displayName: str
    displayNameI18n: dict[str, str]
    descriptionI18n: dict[str, str]
    tagsI18n: dict[str, list[str]]
    installed: bool
    enabled: bool
    installedVersion: str | None
    minVersion: str | None
    requestedVersion: str | None
    effectiveSpecifier: str | None
    action: PluginAction
    origins: list[str]
    configTypes: list[str]
    affectedData: AffectedDataOut
    requiresDist: list[str]
    sdkRequirement: SdkRequirementMatchOut
    dependsOn: list[str]
    dependents: list[str]
    excludedVersions: list[str]


class UninstallDependentOut(BaseModel):
    """阻止卸载的单个保留插件依赖者及关系路径。"""

    model_config = ConfigDict(extra="forbid")

    pluginName: str
    packageName: str
    enabled: bool
    relation: Literal["package_dependency", "service_dependency"]
    requirement: str
    direct: bool
    path: list[str]


class UninstallConflictOut(BaseModel):
    """单个被保留插件引用的卸载冲突项。"""

    model_config = ConfigDict(extra="forbid")

    pluginName: str
    packageName: str
    reason: Literal["uninstall_still_referenced"]
    dependents: list[UninstallDependentOut]


class SolverInputOut(BaseModel):
    """在线 HTTP 与离线 CLI 共用的求解输入响应契约。"""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"]
    readyToSolve: bool
    solverInput: RuntimeSolverInputOut
    inputDigest: str
    sdk: SdkIdentityOut
    operationKind: OperationKind
    originAppVersion: str | None
    confirmedUninstalls: list[str]
    plugins: list[SolverPluginItemOut]
    uninstallConflicts: list[UninstallConflictOut]
    baselineSdkVersion: str | None = None


@dataclass(frozen=True)
class InstalledPluginRecord:
    """从 plugin_registry.yaml 或在线 Config.plugin_registry 归一化得到的已装记录。"""

    plugin_name: str
    package_name: str
    version: str
    source: str
    enabled: bool
    code_drift: str = "normal"
    import_name: str = ""
    requires_dist: tuple[str, ...] = ()
    requires: tuple[str, ...] = ()
    display_name_i18n: Mapping[str, str] = ()  # type: ignore[assignment]
    description_i18n: Mapping[str, str] = ()  # type: ignore[assignment]
    tags_i18n: Mapping[str, tuple[str, ...]] = ()  # type: ignore[assignment]
    config_types: tuple[str, ...] = ()


@dataclass(frozen=True)
class CatalogDisplayRecord:
    """来自 plugin_catalog（内存或只读 YAML）的展示元信息补充。"""

    plugin_name: str
    package_name: str
    version: str = ""
    requires_dist: tuple[str, ...] = ()
    display_name_i18n: Mapping[str, str] = ()  # type: ignore[assignment]
    description_i18n: Mapping[str, str] = ()  # type: ignore[assignment]
    tags_i18n: Mapping[str, tuple[str, ...]] = ()  # type: ignore[assignment]


@dataclass(frozen=True)
class SdkIdentity:
    """目标 auto-mas-core 的实际 PEP 440 身份，明确区分开发修订与发行 SDK。"""

    version: Version
    source: SdkSource

    @property
    def kind(self) -> SdkKind:
        return "dev_revision" if self.version.is_devrelease else "release"

    @property
    def release_target(self) -> str:
        """去掉 .devN 后的目标版本（发行版即为自身）。"""
        if self.version.dev is None:
            return str(self.version)
        return self.version.public.rsplit(".dev", 1)[0]

    def to_dict(self) -> dict[str, Any]:
        version_str = str(self.version)
        return {
            "packageName": _CORE_CANON,
            "version": version_str,
            "kind": self.kind,
            "isDevRevision": self.version.is_devrelease,
            "isPrerelease": self.version.is_prerelease,
            "devNumber": self.version.dev,
            "baseRelease": self.version.base_version,
            "releaseTarget": self.release_target,
            "exactSpecifier": f"{_CORE_CANON}=={version_str}",
            "source": self.source,
        }


def default_platform_id() -> str:
    """返回当前宿主的 T01 平台标识，使用前须经 normalize_platform 校验 T07 支持。"""
    machine = std_platform.machine().lower()
    if machine in ("amd64", "x86_64", "x64"):
        arch = "x64"
    elif machine in ("arm64", "aarch64"):
        arch = "arm64"
    elif machine in ("x86", "i386", "i686"):
        arch = "x86"
    else:
        arch = "x64"
    return f"{sys.platform}-{arch}"


def normalize_platform(raw: str | None) -> str:
    """只接受 T07 Runtime 可消费的平台。"""
    raw = raw.strip() if raw else default_platform_id()
    if not raw:
        raw = default_platform_id()
    cleaned = raw.strip().lower()
    if cleaned in _PLATFORM_SPECS:
        return cleaned
    if cleaned in _PLATFORM_ALIASES:
        return _PLATFORM_ALIASES[cleaned]
    raise SolverInputError("INVALID_PLATFORM", f"不支持的目标平台：{raw}")


def normalize_python_version(raw: str | None) -> str:
    """校验并归一化目标 Python 版本（X.Y.Z）。"""
    value = (raw or std_platform.python_version()).strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+", value):
        raise SolverInputError(
            "INVALID_PYTHON_VERSION", f"无效的目标 Python 版本：{value}"
        )
    return value


def build_marker_environment(python_version: str, platform_id: str) -> dict[str, str]:
    """按目标 Python 与平台构造确定性 PEP 508 marker 环境，不读取本机 OS 差异。"""
    spec = _PLATFORM_SPECS[platform_id]
    major_minor = ".".join(python_version.split(".")[:2])
    return {
        "os_name": spec["os_name"],
        "sys_platform": spec["sys_platform"],
        "platform_system": spec["platform_system"],
        "platform_machine": spec["platform_machine"],
        "platform_release": "",
        "platform_version": "",
        "platform_python_implementation": "CPython",
        "implementation_name": "cpython",
        "implementation_version": python_version,
        "python_version": major_minor,
        "python_full_version": python_version,
        "extra": "",
    }


def _parse_pep440_version(raw: str, *, field_name: str) -> Version:
    text = raw.strip()
    if not text:
        raise SolverInputError("INVALID_VERSION", f"{field_name} 不能为空")
    try:
        return Version(text)
    except InvalidVersion as exc:
        raise SolverInputError(
            "INVALID_VERSION", f"{field_name} 不是合法的 PEP 440 版本：{raw}"
        ) from exc


def _git_commit_exists(repo_root: Path, commit: str) -> bool:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "cat-file", "-e", f"{commit}^{{commit}}"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return proc.returncode == 0
    except OSError:
        return False


def _verify_staged_commit(root: Path, commit: str) -> None:
    try:
        checkout, head = subprocess.check_output(
            ["git", "-C", str(root), "rev-parse", "--show-toplevel", "HEAD"],
            stderr=subprocess.DEVNULL,
            encoding="utf-8",
        ).splitlines()
        if Path(checkout).resolve() == root.resolve() and head == commit:
            return
    except (OSError, ValueError, subprocess.CalledProcessError):
        pass
    raise SolverInputError(
        "STAGED_SOURCE_MISMATCH", "暂存源码的实际 Git 提交与目标提交不一致"
    )


def resolve_target_sdk(
    *,
    explicit_sdk_version: str | None = None,
    target_core_site: Path | None = None,
    staged_source_root: Path | None = None,
    target_source_commit: str | None = None,
    repo_root: Path | None = None,
    host_site_dirs: Sequence[Path] = (),
) -> SdkIdentity:
    """解析实际 auto-mas-core 包版本（不采用开发态 +1 猜测或环境变量覆写）。

    优先级与一致性校验：
    1. 若显式传入目标载体（``target_core_site`` / ``staged_source_root`` / 本仓存在的 ``target_source_commit``），
       从对应载体静态读取实际 ``auto-mas-core`` 版本；若同时给出 ``explicit_sdk_version``，
       按 PEP 440 校验必须一致。
    2. 在线热更预检等场景下，若 ``target_source_commit`` 仅存在于 Runtime 暂存目录而不在当前
       ``repo_root`` 中，且调用方已传入 ``explicit_sdk_version``，按该显式实际版本继续；
       否则缺少载体版本时失败关闭。
    3. 均未显式指定目标时，源码宿主读取同树 Core 声明；发行宿主读取实际 dist-info。
    """
    explicit_ver = (
        _parse_pep440_version(explicit_sdk_version, field_name="target.sdkVersion")
        if explicit_sdk_version is not None
        else None
    )

    if target_source_commit is not None and not _SHA40_RE.fullmatch(
        target_source_commit
    ):
        raise SolverInputError(
            "INVALID_SOURCE_COMMIT",
            f"targetSourceCommit 必须为 40 位小写十六进制 Git SHA：{target_source_commit}",
        )

    artifact_identity: SdkIdentity | None = None
    if target_core_site is not None:
        try:
            installed_ver = actual_core_version(target_core_site)
        except (CoreMetadataError, CoreVersionConflict) as exc:
            raise SolverInputError("CORE_METADATA_ERROR", str(exc)) from exc
        if installed_ver is None:
            raise SolverInputError(
                "CORE_MISSING",
                f"目标环境缺少 auto-mas-core 发行元数据：{target_core_site}",
            )
        artifact_identity = SdkIdentity(
            version=installed_ver, source="installed_package"
        )

    source_root_for_target: Path | None = None
    commit_for_source: str | None = None
    if staged_source_root is not None:
        source_root_for_target = staged_source_root
        if target_source_commit is not None:
            _verify_staged_commit(staged_source_root, target_source_commit)
            commit_for_source = target_source_commit
    elif target_source_commit is not None:
        if repo_root is not None and _git_commit_exists(
            repo_root, target_source_commit
        ):
            source_root_for_target = repo_root
            commit_for_source = target_source_commit
        # 另一份源码的目标提交不可读时，当前宿主不能充当目标 SDK 载体。
        repo_root = None
        host_site_dirs = ()

    if source_root_for_target is not None:
        try:
            src_ver = source_core_version(
                source_root_for_target, commit=commit_for_source
            )
        except CoreMetadataError as exc:
            raise SolverInputError("CORE_METADATA_ERROR", str(exc)) from exc
        src_identity = SdkIdentity(
            version=src_ver,
            source="source_commit" if commit_for_source else "source_tree",
        )
        if (
            artifact_identity is not None
            and artifact_identity.version != src_identity.version
        ):
            raise SolverInputError(
                "SDK_VERSION_MISMATCH",
                f"目标环境 auto-mas-core ({artifact_identity.version}) 与源码 SDK ({src_identity.version}) 不一致",
            )
        artifact_identity = artifact_identity or src_identity

    if (
        artifact_identity is None
        and repo_root is not None
        and (repo_root / "plugins/auto_mas_core/pyproject.toml").is_file()
    ):
        try:
            artifact_identity = SdkIdentity(
                source_core_version(repo_root), "source_tree"
            )
        except CoreMetadataError as exc:
            raise SolverInputError("CORE_METADATA_ERROR", str(exc)) from exc

    if artifact_identity is None:
        found_site_versions: set[Version] = set()
        for directory in host_site_dirs:
            if not directory.is_dir():
                continue
            try:
                ver = actual_core_version(directory)
            except (CoreMetadataError, CoreVersionConflict) as exc:
                raise SolverInputError("CORE_METADATA_ERROR", str(exc)) from exc
            if ver is not None:
                found_site_versions.add(ver)
        if len(found_site_versions) > 1:
            versions = ", ".join(map(str, sorted(found_site_versions)))
            raise SolverInputError(
                "CORE_VERSION_CONFLICT",
                f"宿主环境存在多个不同版本的 auto-mas-core：{versions}",
            )
        if found_site_versions:
            artifact_identity = SdkIdentity(
                found_site_versions.pop(), "installed_package"
            )

    if artifact_identity is not None:
        if explicit_ver is not None and explicit_ver != artifact_identity.version:
            raise SolverInputError(
                "SDK_VERSION_MISMATCH",
                f"显式 target.sdkVersion ({explicit_ver}) 与实际 auto-mas-core ({artifact_identity.version}) 不一致",
            )
        return artifact_identity
    if explicit_ver is not None:
        return SdkIdentity(version=explicit_ver, source="explicit")
    raise SolverInputError("CORE_MISSING", "无法确定目标 auto-mas-core 版本")


def _active_requirements(
    requirements: Iterable[str], marker_env: Mapping[str, str]
) -> Iterable[Requirement]:
    for raw in requirements:
        try:
            req = Requirement(raw)
        except InvalidRequirement:
            continue
        if req.marker is None or req.marker.evaluate(dict(marker_env)):
            yield req


def match_sdk_requirement(
    requires_dist: Sequence[str],
    target_sdk: SdkIdentity,
    *,
    marker_env: Mapping[str, str],
) -> dict[str, Any]:
    """按 PEP 440 将插件的 auto-mas-core 依赖与目标 SDK 匹配，区分开发修订与发行 SDK。"""
    matched_raw: list[str] = []
    combined = SpecifierSet()
    has_dev_clause = False
    has_release_clause = False
    exact_versions: list[Version] = []

    for req in _active_requirements(requires_dist, marker_env):
        if canonicalize_name(req.name) != _CORE_CANON:
            continue
        matched_raw.append(str(req))
        combined &= req.specifier
        for spec in req.specifier:
            try:
                ver = Version(spec.version.removesuffix(".*"))
            except InvalidVersion:
                continue
            if ver.is_devrelease:
                has_dev_clause = True
            else:
                has_release_clause = True
            if spec.operator == "==" and not spec.version.endswith(".*"):
                exact_versions.append(ver)

    # 按 PEP 440 标准匹配（不强行开启 prereleases，保留 dev/pre-release 与发行版边界）。
    pep440_matches = bool(matched_raw) and combined.contains(target_sdk.version)
    exact_match = (
        bool(exact_versions)
        and all(v == target_sdk.version for v in exact_versions)
        and pep440_matches
    )
    if has_dev_clause and not has_release_clause:
        declared_kind = "dev_revision"
    elif has_release_clause and not has_dev_clause:
        declared_kind = "release"
    elif has_dev_clause and has_release_clause:
        declared_kind = "mixed"
    else:
        declared_kind = "unspecified"

    return {
        "declared": bool(matched_raw),
        "raw": matched_raw,
        "specifier": str(combined),
        "matchesTarget": pep440_matches,
        "exactMatch": exact_match,
        "declaredSdkKind": declared_kind,
        "targetSdkVersion": str(target_sdk.version),
        "targetSdkKind": target_sdk.kind,
    }


def _normalize_source_url(url: str) -> str:
    cleaned = url.strip()
    if not cleaned:
        raise SolverInputError("INVALID_SOURCE", "发行源地址不能为空")
    try:
        parsed = urlsplit(cleaned)
    except ValueError as exc:
        raise SolverInputError("INVALID_SOURCE", "无效的发行源地址") from exc
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise SolverInputError("INVALID_SOURCE", f"无效的发行源地址：{url}")
    if not parsed.query and not parsed.fragment and not cleaned.endswith("/"):
        return cleaned + "/"
    return cleaned


def resolve_sources(
    explicit_sources: Sequence[str | SolverSource] | None,
    *,
    preferred_mirror: str | None = None,
) -> list[dict[str, str]]:
    """保留尝试顺序，旧 URL 使用 Runtime 的镜像键或按地址生成稳定键。"""
    if explicit_sources is None:
        explicit_sources = (
            [preferred_mirror, *DEFAULT_MIRRORS]
            if preferred_mirror and preferred_mirror.strip()
            else list(DEFAULT_MIRRORS)
        )
    if not explicit_sources:
        raise SolverInputError("INVALID_SOURCE", "发行源列表不能为空")

    by_url: dict[str, str] = {}
    by_key: dict[str, str] = {}
    for source in explicit_sources:
        url = _normalize_source_url(
            source if isinstance(source, str) else source.simpleUrl
        )
        if isinstance(source, SolverSource):
            key = source.key.strip()
        else:
            key = DEFAULT_MIRRORS.get(url) or (
                "custom-" + hashlib.sha256(url.encode()).hexdigest()[:16]
            )
        if not key or (key in by_key and by_key[key] != url):
            raise SolverInputError(
                "INVALID_SOURCE", "发行源 key 不能为空或指向多个地址"
            )
        by_key[key] = url
        by_url.setdefault(url, key)
    return [{"key": key, "simpleUrl": url} for url, key in by_url.items()]


def read_preferred_mirror_from_setting(config_dir: Path) -> str:
    """只读读取 setting.yaml 中的 uv.preferred_mirror；文件损坏时失败关闭。"""
    path = config_dir / "setting.yaml"
    if not path.is_file():
        return ""
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise SolverInputError(
            "CORRUPT_SETTING", f"无法读取 setting.yaml：{exc}"
        ) from exc
    if not raw.strip():
        return ""
    try:
        doc = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise SolverInputError("CORRUPT_SETTING", f"setting.yaml 损坏：{exc}") from exc
    if not isinstance(doc, dict):
        raise SolverInputError("CORRUPT_SETTING", "setting.yaml 格式无效")
    uv_cfg = doc.get("uv")
    if uv_cfg is None:
        return ""
    if not isinstance(uv_cfg, dict):
        raise SolverInputError("CORRUPT_SETTING", "setting.yaml 的 uv 配置段无效")
    mirror = uv_cfg.get("preferred_mirror")
    return mirror.strip() if isinstance(mirror, str) else ""


def _read_repo_file(
    repo_root: Path, relative: Path, *, commit: str | None = None
) -> str | None:
    if commit is not None:
        try:
            raw = subprocess.check_output(
                [
                    "git",
                    "-C",
                    str(repo_root),
                    "show",
                    f"{commit}:{relative.as_posix()}",
                ],
                stderr=subprocess.DEVNULL,
            )
            return raw.decode("utf-8")
        except (OSError, subprocess.CalledProcessError, UnicodeError):
            return None
    path = repo_root / relative
    if not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise SolverInputError("READ_ERROR", f"无法读取 {path}：{exc}") from exc


def _normalize_requirement(raw: str, *, marker_env: Mapping[str, str]) -> str | None:
    try:
        req = Requirement(raw)
    except InvalidRequirement as exc:
        raise SolverInputError("INVALID_REQUIREMENT", f"无效的依赖声明：{raw}") from exc
    if req.marker is not None and not req.marker.evaluate(dict(marker_env)):
        return None
    req.name = canonicalize_name(req.name)
    req.marker = None
    return str(req)


def _extract_host_deps_from_lock(
    *,
    pyproject_text: str,
    lock_text: str,
    python_version: str,
    marker_env: Mapping[str, str],
) -> tuple[list[str], list[str]]:
    """纯 Python 离线解析目标 pyproject.toml 与 uv.lock，产出直接依赖与传递锁定约束。"""
    try:
        project = tomllib.loads(pyproject_text)["project"]
        lock = tomllib.loads(lock_text)
    except (tomllib.TOMLDecodeError, KeyError, TypeError) as exc:
        raise SolverInputError(
            "INVALID_HOST_LOCK", f"目标 pyproject.toml 或 uv.lock 无法解析：{exc}"
        ) from exc

    req_py = lock.get("requires-python")
    if isinstance(req_py, str) and not SpecifierSet(req_py).contains(python_version):
        raise SolverInputError(
            "PYTHON_VERSION_MISMATCH",
            f"目标 Python {python_version} 不满足锁文件 requires-python ({req_py})",
        )

    proj_name = canonicalize_name(str(project["name"]))
    proj_ver = _parse_pep440_version(
        str(project["version"]), field_name="project.version"
    )

    packages = lock.get("package")
    if not isinstance(packages, list):
        raise SolverInputError("INVALID_HOST_LOCK", "uv.lock 缺少 package 列表")

    by_name: dict[str, list[dict[str, Any]]] = {}
    root_pkg: dict[str, Any] | None = None
    for pkg in packages:
        if not isinstance(pkg, dict) or not isinstance(pkg.get("name"), str):
            continue
        canon = canonicalize_name(pkg["name"])
        by_name.setdefault(canon, []).append(pkg)
        if canon == proj_name:
            root_pkg = pkg

    if (
        root_pkg is None
        or _parse_pep440_version(
            str(root_pkg.get("version", "")), field_name="uv.lock root version"
        )
        != proj_ver
    ):
        raise SolverInputError(
            "INVALID_HOST_LOCK", "uv.lock 与 pyproject.toml 主程序版本不一致"
        )

    declared_reqs: list[Requirement] = []
    for raw in project.get("dependencies", []):
        req = Requirement(raw)
        req.name = canonicalize_name(req.name)
        declared_reqs.append(req)

    meta_requires = (root_pkg.get("metadata") or {}).get("requires-dist")
    if isinstance(meta_requires, list):
        locked_reqs: list[Requirement] = []
        for item in meta_requires:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                continue
            extras = f"[{','.join(item['extras'])}]" if item.get("extras") else ""
            spec = item.get("specifier", "")
            marker_part = f"; {item['marker']}" if item.get("marker") else ""
            req = Requirement(f"{item['name']}{extras}{spec}{marker_part}")
            req.name = canonicalize_name(req.name)
            locked_reqs.append(req)
        if {str(r) for r in declared_reqs} != {str(r) for r in locked_reqs}:
            raise SolverInputError(
                "INVALID_HOST_LOCK", "uv.lock 与 pyproject.toml 依赖声明不一致"
            )

    direct_deps = sorted(
        {
            normalized
            for raw in project.get("dependencies", [])
            if (normalized := _normalize_requirement(raw, marker_env=marker_env))
            is not None
        }
    )

    def _edge_active(edge: Mapping[str, Any]) -> bool:
        raw_marker = edge.get("marker")
        if not isinstance(raw_marker, str) or not raw_marker.strip():
            return True
        return Marker(raw_marker).evaluate(dict(marker_env))

    def _pick_package(
        canon: str, *, version_hint: str | None = None
    ) -> dict[str, Any] | None:
        candidates = by_name.get(canon, [])
        if not candidates:
            return None
        if version_hint:
            try:
                target_v = Version(version_hint)
            except InvalidVersion:
                target_v = None
            for cand in candidates:
                raw_v = cand.get("version")
                if isinstance(raw_v, str) and (
                    raw_v == version_hint
                    or (target_v is not None and Version(raw_v) == target_v)
                ):
                    return cand
        if len(candidates) == 1:
            return candidates[0]
        # 多平台分叉包：优先选择包含匹配目标平台或通用 wheel 的条目，再按最高版本稳定回退。
        target_sys = marker_env.get("sys_platform", "")
        target_arch = marker_env.get("platform_machine", "").lower()

        def _wheel_matches_platform(pkg_entry: Mapping[str, Any]) -> bool:
            for wheel in pkg_entry.get("wheels", ()) or ():
                url = (
                    str(wheel.get("url", "")).lower() if isinstance(wheel, dict) else ""
                )
                if "none-any.whl" in url:
                    return True
                if target_sys == "win32":
                    if target_arch == "arm64" and "win_arm64" in url:
                        return True
                    if target_arch == "amd64" and "win_amd64" in url:
                        return True
                    if target_arch == "x86" and "win32.whl" in url:
                        return True
                elif target_sys == "darwin" and "macosx" in url:
                    if target_arch in ("arm64", "aarch64") and (
                        "arm64" in url or "universal2" in url
                    ):
                        return True
                    if target_arch == "x86_64" and (
                        "x86_64" in url or "universal2" in url
                    ):
                        return True
                elif target_sys == "linux" and "linux" in url:
                    if target_arch in url:
                        return True
            return False

        return max(
            candidates,
            key=lambda p: (
                _wheel_matches_platform(p),
                Version(str(p.get("version", "0"))),
            ),
        )

    pinned: dict[str, str] = {}
    pending: list[tuple[str, str, str | None]] = []
    visited: set[tuple[str, str, str | None]] = set()

    def enqueue_dependencies(edges: Iterable[dict[str, Any]]) -> None:
        for edge in edges:
            if not isinstance(edge, dict) or not _edge_active(edge):
                continue
            dep_name = canonicalize_name(str(edge["name"]))
            ver_hint = (
                edge.get("version") if isinstance(edge.get("version"), str) else None
            )
            pending.append((dep_name, "", ver_hint))
            for ext in edge.get("extra", ()) or ():
                if isinstance(ext, str):
                    pending.append((dep_name, canonicalize_name(ext), ver_hint))

    enqueue_dependencies(root_pkg.get("dependencies", ()))
    while pending:
        cur_canon, extra, ver_hint = pending.pop()
        state = (cur_canon, extra, ver_hint)
        if state in visited:
            continue
        visited.add(state)
        pkg = _pick_package(cur_canon, version_hint=ver_hint)
        if pkg is None:
            continue
        raw_ver = pkg.get("version")
        if isinstance(raw_ver, str) and cur_canon != _CORE_CANON:
            pinned[cur_canon] = str(Version(raw_ver))
        edges = (
            (pkg.get("optional-dependencies") or {}).get(extra, ())
            if extra
            else pkg.get("dependencies", ())
        )
        enqueue_dependencies(edges or ())

    constraints = [f"{name}=={version}" for name, version in sorted(pinned.items())]
    return direct_deps, constraints


def _ordered_distributions(
    paths: list[str],
) -> list[tuple[str, Version, str, importlib_metadata.Distribution]]:
    """按包名、PEP 440 版本及元数据路径稳定排列，重复包由后读到的记录覆盖。"""
    ordered = []
    for dist in importlib_metadata.distributions(path=paths):
        try:
            name, version = dist.name, dist.version
            if name and version:
                ordered.append(
                    (
                        canonicalize_name(name),
                        Version(version),
                        str(getattr(dist, "_path", "")),
                        dist,
                    )
                )
        except (OSError, ValueError):
            continue
    return sorted(ordered, key=lambda item: item[:3])


def _collect_host_constraints_from_site(
    direct_deps: Sequence[str],
    *,
    site_dirs: Sequence[Path],
    marker_env: Mapping[str, str],
) -> list[str]:
    """从宿主 site-packages 只读采集运行依赖的精确安装版本（无 uv.lock 时的离线/在线共用路径）。"""
    paths = [str(p) for p in site_dirs if p.is_dir()]
    if not paths:
        return []
    installed = {name: dist for name, _, _, dist in _ordered_distributions(paths)}

    pending = [Requirement(dep) for dep in direct_deps]
    visited: set[tuple[str, str]] = set()
    versions: dict[str, str] = {}
    while pending:
        req = pending.pop()
        if req.marker is not None and not req.marker.evaluate(dict(marker_env)):
            continue
        canon = canonicalize_name(req.name)
        found_dist = installed.get(canon)
        if found_dist is None:
            continue
        if req.specifier and not req.specifier.contains(
            found_dist.version, prereleases=True
        ):
            continue
        if canon != _CORE_CANON:
            versions[canon] = str(Version(found_dist.version))
        for extra in {"", *(canonicalize_name(e) for e in req.extras)}:
            if (canon, extra) in visited:
                continue
            visited.add((canon, extra))
            env = {**marker_env, "extra": extra}
            for child in _active_requirements(found_dist.requires or (), env):
                child.marker = None
                pending.append(child)
    return [f"{name}=={ver}" for name, ver in sorted(versions.items())]


def _lock_app_version(
    *, proj_text: str | None, lock_text: str | None
) -> Version | None:
    """核对远端宿主文件与目标主程序版本；两文件主程序版本必须一致。"""
    project_name: str | None = None
    project_version: Version | None = None
    if proj_text is not None:
        try:
            project = tomllib.loads(proj_text)["project"]
            project_name = canonicalize_name(str(project["name"]))
            project_version = _parse_pep440_version(
                str(project["version"]), field_name="project.version"
            )
        except (tomllib.TOMLDecodeError, KeyError, TypeError) as exc:
            raise SolverInputError(
                "INVALID_PYPROJECT", f"无法解析 pyproject.toml：{exc}"
            ) from exc
    if lock_text is None:
        return project_version
    try:
        lock = tomllib.loads(lock_text)
        packages = lock["package"]
        if not isinstance(packages, list):
            raise TypeError("uv.lock 缺少 package 列表")
    except (tomllib.TOMLDecodeError, KeyError, TypeError) as exc:
        raise SolverInputError(
            "INVALID_HOST_LOCK", f"目标宿主 uv.lock 无法解析：{exc}"
        ) from exc
    roots: list[Mapping[str, Any]] = []
    for pkg in packages:
        if not isinstance(pkg, dict) or not isinstance(pkg.get("name"), str):
            continue
        if project_name is not None:
            if canonicalize_name(pkg["name"]) == project_name:
                roots.append(pkg)
        elif (
            isinstance(pkg.get("source"), dict) and pkg["source"].get("virtual") == "."
        ):
            roots.append(pkg)
    if project_name is not None and not roots:
        raise SolverInputError("INVALID_HOST_LOCK", "uv.lock 缺少主程序条目")
    if len(roots) > 1:
        raise SolverInputError("INVALID_HOST_LOCK", "uv.lock 主程序条目不唯一")
    if not roots:
        return project_version
    try:
        lock_version = _parse_pep440_version(
            str(roots[0].get("version", "")), field_name="uv.lock root version"
        )
    except SolverInputError as exc:
        raise SolverInputError("INVALID_HOST_LOCK", exc.message) from exc
    if project_version is not None and lock_version != project_version:
        raise SolverInputError(
            "INVALID_HOST_LOCK", "uv.lock 与 pyproject.toml 主程序版本不一致"
        )
    return lock_version


def resolve_host_dependencies_and_constraints(
    *,
    explicit_dependencies: Sequence[str] | None,
    explicit_constraints: Sequence[str] | None,
    pyproject_toml: str | None,
    uv_lock: str | None,
    source_root: Path | None,
    source_commit: str | None,
    python_version: str,
    marker_env: Mapping[str, str],
    host_site_dirs: Sequence[Path],
    require_lock: bool = False,
    expected_app_version: Version | None = None,
    bound_target: bool = False,
) -> tuple[list[str], list[str]]:
    """统一构造目标宿主直接依赖与宿主版本约束，在线与离线产出一致。"""

    def normalized(
        raw_requirements: Sequence[str], *, exclude_core: bool = False
    ) -> list[str]:
        result = set()
        for raw in raw_requirements:
            item = _normalize_requirement(raw, marker_env=marker_env)
            if item is not None and (
                not exclude_core
                or canonicalize_name(Requirement(item).name) != _CORE_CANON
            ):
                result.add(item)
        return sorted(result)

    target_project = (
        _read_repo_file(source_root, Path("pyproject.toml"), commit=source_commit)
        if source_root is not None
        else None
    )
    target_lock = (
        _read_repo_file(source_root, Path("uv.lock"), commit=source_commit)
        if source_root is not None
        else None
    )
    if bound_target:
        if pyproject_toml is not None and uv_lock is not None:
            # 先核对请求自带的宿主文件本身是否可解析，再比对是否与目标载体一致。
            try:
                _extract_host_deps_from_lock(
                    pyproject_text=pyproject_toml,
                    lock_text=uv_lock,
                    python_version=python_version,
                    marker_env=marker_env,
                )
            except SolverInputError as exc:
                if exc.code != "INVALID_VERSION":
                    raise
                raise SolverInputError("INVALID_HOST_LOCK", exc.message) from exc
            except (
                InvalidSpecifier,
                InvalidRequirement,
                InvalidMarker,
                InvalidVersion,
                KeyError,
                TypeError,
                AttributeError,
            ) as exc:
                raise SolverInputError(
                    "INVALID_HOST_LOCK", f"目标宿主锁文件含无效依赖或版本：{exc}"
                ) from exc
        if (
            pyproject_toml is not None
            and target_project is not None
            and pyproject_toml != target_project
        ):
            raise SolverInputError(
                "TARGET_HOST_METADATA_MISMATCH",
                "请求中的 pyproject.toml 与已验证的目标源码不一致",
            )
        if uv_lock is not None and target_lock is not None and uv_lock != target_lock:
            raise SolverInputError(
                "TARGET_HOST_METADATA_MISMATCH",
                "请求中的 uv.lock 与已验证的目标源码不一致",
            )
        proj_text = target_project
        lock_text = target_lock
    else:
        proj_text = pyproject_toml if pyproject_toml is not None else target_project
        lock_text = (
            uv_lock
            if uv_lock is not None
            else (target_lock if proj_text is not None else None)
        )

    if not bound_target and expected_app_version is not None:
        lock_version = _lock_app_version(proj_text=proj_text, lock_text=lock_text)
        if lock_version is not None and lock_version != expected_app_version:
            raise SolverInputError(
                "TARGET_HOST_METADATA_MISMATCH",
                f"宿主锁对应的主程序版本 {lock_version} 与目标版本 {expected_app_version} 不一致",
            )

    if not bound_target and (
        explicit_dependencies is not None and explicit_constraints is not None
    ):
        # 远端目标尚未下载时，保留调用方提供宿主约束的旧入口。
        return normalized(explicit_dependencies), normalized(
            explicit_constraints, exclude_core=True
        )

    if require_lock and (proj_text is None or lock_text is None):
        raise SolverInputError.incomplete(
            "TARGET_HOST_METADATA_MISSING",
            "缺少目标源码的宿主依赖及锁定约束",
        )

    if proj_text is not None and lock_text is not None:
        try:
            deps, pins = _extract_host_deps_from_lock(
                pyproject_text=proj_text,
                lock_text=lock_text,
                python_version=python_version,
                marker_env=marker_env,
            )
        except SolverInputError as exc:
            if exc.code != "INVALID_VERSION":
                raise
            raise SolverInputError("INVALID_HOST_LOCK", exc.message) from exc
        except (
            InvalidSpecifier,
            InvalidRequirement,
            InvalidMarker,
            InvalidVersion,
            KeyError,
            TypeError,
            AttributeError,
        ) as exc:
            raise SolverInputError(
                "INVALID_HOST_LOCK", f"目标宿主锁文件含无效依赖或版本：{exc}"
            ) from exc
    else:
        raw_deps: list[str] = []
        if explicit_dependencies is not None:
            raw_deps = list(explicit_dependencies)
        elif proj_text is not None:
            try:
                raw_deps = list(tomllib.loads(proj_text)["project"]["dependencies"])
            except (tomllib.TOMLDecodeError, KeyError, TypeError) as exc:
                raise SolverInputError(
                    "INVALID_PYPROJECT", f"无法解析 pyproject.toml：{exc}"
                ) from exc
        elif source_root is not None:
            host_deps_txt = _read_repo_file(
                source_root,
                Path("plugins/auto_mas_core/host-dependencies.txt"),
                commit=source_commit,
            )
            if host_deps_txt is not None:
                raw_deps = [
                    line.split("#", 1)[0].strip()
                    for line in host_deps_txt.splitlines()
                    if line.split("#", 1)[0].strip()
                ]
        deps = normalized(raw_deps)
        pins = _collect_host_constraints_from_site(
            deps, site_dirs=host_site_dirs, marker_env=marker_env
        )
        if not pins:
            pins = [
                item
                for item in deps
                if canonicalize_name(Requirement(item).name) != _CORE_CANON
            ]

    if bound_target:
        # 本地目标载体为准；请求里额外给出的依赖或约束必须与之相符，不能混算。
        # 空列表沿用旧客户端的「未提供」语义，不参与比对，也不覆盖目标解析结果。
        if explicit_dependencies:
            explicit_deps = normalized(explicit_dependencies)
            if explicit_deps != deps:
                raise SolverInputError(
                    "TARGET_HOST_METADATA_MISMATCH",
                    "请求中的宿主依赖与已验证的目标源码不一致",
                )
        if explicit_constraints:
            explicit_pins = normalized(explicit_constraints, exclude_core=True)
            if explicit_pins != pins:
                raise SolverInputError(
                    "TARGET_HOST_METADATA_MISMATCH",
                    "请求中的宿主约束与已验证的目标源码不一致",
                )
    else:
        if explicit_dependencies is not None:
            deps = normalized(explicit_dependencies)
        if explicit_constraints is not None:
            pins = normalized(explicit_constraints, exclude_core=True)
    return deps, pins


def _pick_i18n_text(mapping: Mapping[str, str], locale: str, fallback: str) -> str:
    order = _LOCALE_FALLBACKS.get(locale, _LOCALE_FALLBACKS["en-US"])
    for key in order:
        value = mapping.get(key)
        if isinstance(value, str) and value:
            return value
    return fallback


def _scan_site_distributions(
    site_dirs: Sequence[Path],
) -> tuple[dict[str, importlib_metadata.Distribution], dict[str, dict[str, Any]]]:
    """按目录优先级读取现装插件及共享库，保持同一包的元数据与源码来自同一位置。"""
    dists: dict[str, importlib_metadata.Distribution] = {}
    plugin_dists: dict[str, dict[str, Any]] = {}
    for directory in site_dirs:
        if not directory.is_dir():
            continue
        for package, version, _, dist in reversed(
            _ordered_distributions([str(directory)])
        ):
            if package == _CORE_CANON or package in dists:
                continue
            dists[package] = dist
            view = read_plugin_metadata(dist.metadata, allow_partial_display=True)
            if view is None or view["plugin_name"] == CORE_PLUGIN_NAME:
                continue
            try:
                import_name = distribution_import_name(dist)
            except ValueError:
                # 注册表可能已登记其导入名；这里只略过静态兜底。
                import_name = ""
            plugin_dists[package] = {
                "plugin_name": view["plugin_name"],
                "version": str(version),
                "import_name": import_name,
                "requires_dist": tuple(view["requires_dist"]),
                **(
                    view["display_metadata"]
                    or {
                        "display_name_i18n": {},
                        "description_i18n": {},
                        "tags_i18n": {},
                    }
                ),
            }
    return dists, plugin_dists


def _config_text_map(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {k: v for k, v in value.items() if isinstance(k, str) and isinstance(v, str)}


def _config_tags(value: Any) -> dict[str, tuple[str, ...]]:
    if not isinstance(value, dict):
        return {}
    return {
        locale: tuple(v for v in tags if isinstance(v, str))
        for locale, tags in value.items()
        if isinstance(locale, str) and isinstance(tags, list)
    }


def _config_strings(value: Any) -> tuple[str, ...]:
    return tuple(item for item in (value or ()) if isinstance(item, str) and item)


def read_registry_records_from_file(registry_path: Path) -> list[InstalledPluginRecord]:
    """只读解析 plugin_registry.yaml；缺失返回空列表，损坏失败关闭。"""
    try:
        infos = list(registry_infos(registry_path))
        for info in infos:
            installed_release(info)
    except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
        raise SolverInputError(
            "CORRUPT_REGISTRY", f"无法读取插件注册表 {registry_path}：{exc}"
        ) from exc

    records: list[InstalledPluginRecord] = []
    for info in infos:
        raw_package = info.get("package_name") or ""
        raw_cfg_types = info.get("config_types")
        if isinstance(raw_cfg_types, dict):
            raw_cfg_types = list(raw_cfg_types.values())
        cfg_types = (
            tuple(sorted(_config_strings(raw_cfg_types)))
            if isinstance(raw_cfg_types, list)
            else ()
        )

        records.append(
            InstalledPluginRecord(
                plugin_name=str(info.get("plugin_name") or ""),
                package_name=canonicalize_name(raw_package) if raw_package else "",
                version=str(info.get("version") or ""),
                source=info.get("source", ""),
                enabled=bool(info.get("enabled", False)),
                code_drift=str(info.get("code_drift") or "normal"),
                import_name=str(info.get("import_name") or ""),
                requires_dist=_config_strings(info.get("requires_dist")),
                requires=_config_strings(info.get("requires")),
                display_name_i18n=_config_text_map(info.get("display_name_i18n")),
                description_i18n=_config_text_map(info.get("description_i18n")),
                tags_i18n=_config_tags(info.get("tags_i18n")),
                config_types=cfg_types,
            )
        )
    return records


def read_catalog_display_from_file(catalog_path: Path) -> list[CatalogDisplayRecord]:
    """只读读取 plugin_catalog.yaml 作为未装插件的展示元信息补充（缺失或损坏不阻断核心求解）。"""
    if not catalog_path.is_file():
        return []
    try:
        document = yaml.safe_load(catalog_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, yaml.YAMLError):
        return []
    if not isinstance(document, dict) or not isinstance(document.get("data"), dict):
        return []
    out: list[CatalogDisplayRecord] = []
    for entry in document["data"].values():
        if not isinstance(entry, dict) or not isinstance(entry.get("info"), dict):
            continue
        info = entry["info"]
        plugin_name = str(info.get("plugin_name") or "")
        raw_pkg = str(info.get("package_name") or "")
        if not plugin_name or not raw_pkg:
            continue
        canon_pkg = canonicalize_name(raw_pkg)
        out.append(
            CatalogDisplayRecord(
                plugin_name=plugin_name,
                package_name=canon_pkg,
                version=str(info.get("version") or ""),
                requires_dist=_config_strings(info.get("requires_dist")),
                display_name_i18n=_config_text_map(info.get("display_name_i18n")),
                description_i18n=_config_text_map(info.get("description_i18n")),
                tags_i18n=_config_tags(info.get("tags_i18n")),
            )
        )
    return out


def _read_dict_doc(config_dir: Path, *filenames: str) -> dict[str, Any]:
    for filename in filenames:
        path = config_dir / filename
        try:
            raw = path.read_text(encoding="utf-8-sig")
            data = json.loads(raw) if path.suffix == ".json" else yaml.safe_load(raw)
            if not isinstance(data, dict):
                raise ValueError("配置文件必须为对象")
            return data
        except FileNotFoundError:
            continue
        except (OSError, ValueError, yaml.YAMLError) as exc:
            raise SolverInputError(
                "CORRUPT_CONFIG", f"无法读取配置 {filename}"
            ) from exc
    return {}


def _iter_collection_items(doc: dict[str, Any]) -> Iterable[tuple[str, dict[str, Any]]]:
    try:
        for _, kind, body in collection_entries(doc):
            yield kind, body
    except ValueError as exc:
        raise SolverInputError("CORRUPT_CONFIG", str(exc)) from exc


def _scan_config_references(
    config_dir: Path | None,
    *,
    type_to_plugin: Mapping[str, str],
) -> dict[str, dict[str, Any]]:
    """只读扫描存量配置文件中的托管/计划/游戏引用（不迁移、不写盘、不导入 Config）。"""
    counts: dict[str, dict[str, Any]] = {}

    def _bump(
        plugin_name: str, bucket: Literal["scripts", "plans", "games"], cfg_type: str
    ) -> None:
        slot = counts.setdefault(
            plugin_name,
            {"scripts": 0, "plans": 0, "games": 0, "configTypes": set()},
        )
        slot[bucket] += 1
        slot["configTypes"].add(cfg_type)

    if config_dir is None or not config_dir.is_dir():
        return {}

    # 1) 托管与计划索引
    scripts = list(
        _iter_collection_items(
            _read_dict_doc(config_dir, "scripts.yaml", "ScriptConfig.json")
        )
    )
    plans = _iter_collection_items(
        _read_dict_doc(config_dir, "plans.yaml", "PlanConfig.json")
    )
    for kind, _ in plans:
        if owner := type_to_plugin.get(kind):
            _bump(owner, "plans", kind)
    for kind, body in scripts:
        if owner := type_to_plugin.get(kind):
            _bump(owner, "scripts", kind)
        info = body.get("Info")
        if kind == "HSRConfig" and isinstance(info, Mapping):
            for engine in ("M7A", "SRA"):
                engine_path = info.get(f"{engine}Path")
                if isinstance(engine_path, str) and engine_path.strip():
                    _bump(f"hsr_{engine.lower()}", "scripts", f"HSRConfig:{engine}")

    # v1.8 之前的分目录旧配置
    legacy_dirs: tuple[tuple[str, str, Literal["scripts", "plans"], str], ...] = (
        ("MaaConfig/*/config.json", "maa_adapter", "scripts", "MaaConfig"),
        ("MaaPlanConfig/*/config.json", "maa_adapter", "plans", "MaaPlanConfig"),
        ("WhimboxConfig/*/config.json", "whimbox_adapter", "scripts", "WhimboxConfig"),
        (
            "BetterGIConfig/*/config.json",
            "bettergi_adapter",
            "scripts",
            "BetterGIConfig",
        ),
    )
    for pattern, plugin_name, bucket, label in legacy_dirs:
        for _ in config_dir.glob(pattern):
            _bump(plugin_name, bucket, label)

    # 2) 游戏与旧模拟器
    game_type_to_plugin = {tag: pname for pname, _, tag, _ in GAME_PLUGINS.values()}
    for kind, _ in _iter_collection_items(_read_dict_doc(config_dir, "games.yaml")):
        if owner := game_type_to_plugin.get(kind):
            _bump(owner, "games", kind)

    if not _read_dict_doc(config_dir, GAME_MIGRATION_RECORD).get("complete"):
        emulators = _read_dict_doc(config_dir, "emulators.yaml", "EmulatorConfig.json")
        for _, raw in _iter_collection_items(emulators):
            try:
                kinds = legacy_emulator_kinds(raw)
            except (ValueError, KeyError, TypeError) as exc:
                raise SolverInputError("CORRUPT_CONFIG", "旧模拟器配置无效") from exc
            for emulator_type in kinds:
                if isinstance(emulator_type, str) and emulator_type in GAME_PLUGINS:
                    plugin, _, game_type, _ = GAME_PLUGINS[emulator_type]
                    _bump(plugin, "games", game_type)

        for kind, body in scripts:
            if legacy_client_path(kind, body) or any(
                legacy_client_path(kind, body, user)
                for _, user in _iter_collection_items(legacy_users(body))
            ):
                _bump("win_process_adapter", "games", "WinProcessGame")

    return {
        pname: {
            "scripts": val["scripts"],
            "plans": val["plans"],
            "games": val["games"],
            "configTypes": sorted(val["configTypes"]),
        }
        for pname, val in counts.items()
    }


def _normalize_excluded_versions(
    raw: Mapping[str, Sequence[str]],
) -> dict[str, list[str]]:
    normalized: dict[str, set[Version]] = {}
    for pkg, versions in raw.items():
        try:
            canon = canonicalize_name(pkg, validate=True)
        except Exception as exc:  # noqa: BLE001
            raise SolverInputError(
                "INVALID_EXCLUDED_VERSIONS", f"撤包排除项包名无效：{pkg}"
            ) from exc
        if not isinstance(versions, (list, tuple, set)):
            raise SolverInputError(
                "INVALID_EXCLUDED_VERSIONS", f"撤包排除项 {pkg} 必须为版本列表"
            )
        bucket = normalized.setdefault(canon, set())
        for v in versions:
            if not isinstance(v, str):
                raise SolverInputError(
                    "INVALID_EXCLUDED_VERSIONS", f"撤包排除项 {pkg} 包含非字符串版本"
                )
            bucket.add(_parse_pep440_version(v, field_name=f"excludedVersions[{pkg}]"))
    return {
        pkg: [str(v) for v in sorted(vers)]
        for pkg, vers in sorted(normalized.items())
        if vers
    }


def _canonical_specifier(
    *,
    package_name: str,
    lower_bound: Version | None,
    requested_spec: SpecifierSet,
) -> str:
    """合并安装下限和显式请求约束，撤包排除由 Runtime 统一应用。"""
    combined = SpecifierSet()
    if lower_bound is not None:
        # 若显式请求了精确版本 ==X 且 X >= lower_bound，保留 >=lower_bound 以便可读并防意外降级。
        # PEP 440 范围比较只接受公开版本，本地构建号仍保留在展示与撤包排除中。
        combined &= SpecifierSet(f">={lower_bound.public}")
    try:
        combined &= without_yanked_pin_exemption(requested_spec)
    except InvalidSpecifier as exc:
        # PEP 440 不允许在范围约束里写本地版本，不能放宽成公开版本。
        raise SolverInputError(
            "INVALID_SPECIFIER", f"{package_name} 的精确版本无法表示为安全范围"
        ) from exc
    return f"{package_name}{combined}"


def _canonical_digest(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(
        payload,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def _source_app_version(
    source_root: Path | None, source_commit: str | None = None
) -> str | None:
    if source_root is None:
        return None
    raw = _read_repo_file(source_root, Path("res/version.json"), commit=source_commit)
    if raw is None:
        return None
    try:
        tag = json.loads(raw)["version"]
        release_version(tag)
    except (ValueError, KeyError, TypeError) as exc:
        raise SolverInputError("INVALID_APP_VERSION", "源码的版本清单无效") from exc
    return tag


def _bundled_table(
    source_root: Path | None, source_commit: str | None
) -> VersionPlugins | None:
    if source_root is None:
        return None
    raw = _read_repo_file(
        source_root, Path("res/version-plugins.json"), commit=source_commit
    )
    if raw is None:
        return None
    try:
        return VersionPlugins.model_validate_json(raw)
    except ValueError as exc:
        raise SolverInputError.incomplete(
            "QUERY_INCOMPLETE", "随附的发行插件清单损坏"
        ) from exc


@dataclass(frozen=True)
class _ResolvedTarget:
    target: SolverTargetInput
    sdk: SdkIdentity
    platform_id: str
    python_version: str
    marker_env: dict[str, str]
    sources: list[dict[str, str]]
    host_deps: list[str]
    host_constraints: list[str]
    bundled_table: VersionPlugins | None
    catalog: CatalogInput | None
    include_presets: bool


def _resolve_solver_target(
    request: SolverInputRequest,
    *,
    repo_root: Path | None,
    staged_source_root: Path | None,
    target_core_site: Path | None,
    host_site_dirs: Sequence[Path],
    preferred_mirror: str | None,
) -> _ResolvedTarget:
    """确定目标载体、宿主锁和适用发行清单。"""
    target = request.target
    catalog = request.catalog
    if catalog is not None and catalog.status == "ok":
        target = target.model_copy(
            update={
                key: value
                for key, value in (
                    ("appVersion", catalog.targetVersion),
                    ("originAppVersion", catalog.originVersion),
                )
                if key not in target.model_fields_set
            }
        )
    source_sha = target.targetSourceCommit
    if source_sha is not None and not _SHA40_RE.fullmatch(source_sha):
        raise SolverInputError(
            "INVALID_SOURCE_COMMIT",
            "targetSourceCommit 必须为 40 位小写十六进制 Git SHA",
        )

    source_root_for_host = staged_source_root or repo_root
    effective_host_commit = None
    if source_sha is not None:
        if staged_source_root is not None:
            _verify_staged_commit(staged_source_root, source_sha)
            effective_host_commit = source_sha
        elif repo_root is not None and _git_commit_exists(repo_root, source_sha):
            effective_host_commit = source_sha
        else:
            source_root_for_host = None

    source_tag = _source_app_version(source_root_for_host, effective_host_commit)
    if target.appVersion is None and source_tag is not None:
        target = target.model_copy(update={"appVersion": source_tag})

    target_tag, origin_tag = target.appVersion, target.originAppVersion
    try:
        target_app_ver = release_version(target_tag) if target_tag is not None else None
        origin_app_ver = release_version(origin_tag) if origin_tag is not None else None
        source_app_ver = release_version(source_tag) if source_tag is not None else None
    except ValueError as exc:
        raise SolverInputError("INVALID_APP_VERSION", str(exc)) from exc

    if staged_source_root is not None or effective_host_commit is not None:
        if source_app_ver is None:
            raise SolverInputError.incomplete(
                "TARGET_APP_VERSION_MISSING",
                "目标源码载体缺少 res/version.json，无法核对目标发行版本",
            )
        elif target_app_ver != source_app_ver:
            raise SolverInputError(
                "TARGET_APP_VERSION_MISMATCH",
                f"目标发行版本 {target_tag} 与源码版本 {source_tag} 不一致",
            )
    elif source_app_ver != target_app_ver:
        source_root_for_host = None

    if (
        origin_app_ver is not None
        and target_app_ver is not None
        and origin_app_ver > target_app_ver
    ):
        raise SolverInputError(
            "DOWNGRADE_NOT_ALLOWED",
            f"目标主程序版本 {target.appVersion} 低于起点版本 {target.originAppVersion}",
        )
    if catalog is not None:
        if catalog.status in {"missing", "incomplete"} or (
            catalog.status == "ok" and catalog.targetVersion is None
        ):
            raise SolverInputError.incomplete(
                "RELEASE_MANIFEST_MISSING"
                if catalog.status == "missing"
                else "QUERY_INCOMPLETE",
                "目标发行插件清单尚未取得",
            )
        if target.appVersion is not None and (
            (catalog.status == "ok" or catalog.targetVersion is not None)
            and catalog.targetVersion != target.appVersion
        ):
            raise SolverInputError(
                "CATALOG_TARGET_MISMATCH",
                f"catalog.targetVersion ({catalog.targetVersion}) 与 target.appVersion ({target.appVersion}) 不一致",
            )
        if (
            target.originAppVersion is not None or catalog.status == "ok"
        ) and catalog.originVersion != target.originAppVersion:
            raise SolverInputError(
                "CATALOG_ORIGIN_MISMATCH",
                f"catalog.originVersion ({catalog.originVersion}) 与 target.originAppVersion ({target.originAppVersion}) 不一致",
            )

        if catalog.status == "ok" and (
            not catalog.presets
            or not {
                "originVersion",
                "targetVersion",
                "presets",
                "adapters",
                "companions",
                "migrations",
            }.issubset(catalog.model_fields_set)
        ):
            raise SolverInputError.incomplete(
                "QUERY_INCOMPLETE", "目标发行插件清单内容不完整"
            )

    if target.appVersion is None:
        raise SolverInputError.incomplete(
            "TARGET_APP_VERSION_MISSING",
            "缺少目标主程序发行版本",
        )

    platform_id = normalize_platform(target.platform)
    python_version = normalize_python_version(target.pythonVersion)
    marker_env = build_marker_environment(python_version, platform_id)

    external_target = (
        source_sha is not None or target_tag is not None
    ) and source_root_for_host is None
    if external_target and target.sdkVersion is None and target_core_site is None:
        raise SolverInputError.incomplete(
            "TARGET_HOST_METADATA_MISSING",
            "缺少目标 auto-mas-core 版本",
        )
    sdk = resolve_target_sdk(
        explicit_sdk_version=target.sdkVersion,
        target_core_site=target_core_site,
        staged_source_root=staged_source_root,
        target_source_commit=source_sha,
        repo_root=source_root_for_host,
        host_site_dirs=() if external_target else host_site_dirs,
    )

    sources = resolve_sources(request.sources, preferred_mirror=preferred_mirror)
    host_deps, host_constraints = resolve_host_dependencies_and_constraints(
        explicit_dependencies=request.hostDependencies,
        explicit_constraints=request.hostConstraints,
        pyproject_toml=request.pyprojectToml,
        uv_lock=request.uvLock,
        source_root=source_root_for_host,
        source_commit=effective_host_commit,
        python_version=python_version,
        marker_env=marker_env,
        host_site_dirs=host_site_dirs,
        require_lock=source_sha is not None
        or staged_source_root is not None
        or external_target,
        expected_app_version=target_app_ver,
        bound_target=source_root_for_host is not None,
    )

    # 当前工作树的适配器归属只补充显示；求解的发行清单必须来自目标。
    bundled_table = _bundled_table(source_root_for_host, effective_host_commit)
    if source_root_for_host is None and catalog is None:
        bundled_table = _bundled_table(repo_root, None)
    include_presets = (
        request.includePresets
        if request.includePresets is not None
        else request.operationKind == "first_run"
    )
    needs_release_catalog = (
        include_presets
        or request.operationKind == "full_upgrade"
        or (
            request.operationKind == "existing_install_repair"
            and target.originAppVersion is not None
        )
    )
    if (
        catalog is None
        and source_root_for_host is not None
        and bundled_table is not None
        and target.appVersion == bundled_table.targetVersion
    ):
        try:
            plan = bundled_table.upgrade_plan(
                target.appVersion, target.originAppVersion
            )
        except ValueError as exc:
            raise SolverInputError.incomplete("QUERY_INCOMPLETE", str(exc)) from exc
        catalog = CatalogInput(**plan)
    if needs_release_catalog and (
        catalog is None or (include_presets and not catalog.presets)
    ):
        raise SolverInputError.incomplete(
            "RELEASE_MANIFEST_MISSING",
            "目标发行版本缺少适用的插件清单",
        )
    return _ResolvedTarget(
        target,
        sdk,
        platform_id,
        python_version,
        marker_env,
        sources,
        host_deps,
        host_constraints,
        bundled_table,
        catalog,
        include_presets,
    )


def _index_catalog(
    catalog: CatalogInput | None,
    bundled_table: VersionPlugins | None,
    installed_records: Sequence[InstalledPluginRecord],
    config_dir: Path | None,
) -> tuple[
    dict[str, CatalogPluginInput],
    dict[str, CatalogPluginInput],
    dict[str, dict[str, Any]],
]:
    catalog_by_id: dict[str, CatalogPluginInput] = {}
    catalog_by_pkg: dict[str, CatalogPluginInput] = {}
    type_to_plugin: dict[str, str] = {}
    if catalog is not None:
        for entry in (*catalog.presets, *catalog.adapters, *catalog.companions):
            canon_pkg = canonicalize_name(entry.packageName, validate=True)
            normalized_entry = CatalogPluginInput(
                pluginName=entry.pluginName,
                packageName=canon_pkg,
                minVersion=str(
                    _parse_pep440_version(
                        entry.minVersion, field_name=f"{entry.pluginName}.minVersion"
                    )
                )
                if entry.minVersion is not None
                else None,
                configTypes=list(entry.configTypes),
            )
            catalog_by_id[entry.pluginName] = normalized_entry
            catalog_by_pkg[canon_pkg] = normalized_entry
            for cfg_type in entry.configTypes:
                type_to_plugin[cfg_type] = entry.pluginName

    # 也把注册表中已记录的 config_types 及随仓 version-plugins.json 的适配器类型归属纳入只读配置引用统计
    for rec in installed_records:
        for cfg_type in rec.config_types:
            type_to_plugin.setdefault(cfg_type, rec.plugin_name)
    if bundled_table is not None:
        for adapter_entry in bundled_table.adapters:
            for cfg_type in adapter_entry.configTypes:
                type_to_plugin.setdefault(cfg_type, adapter_entry.pluginName)

    affected_by_plugin = _scan_config_references(
        config_dir, type_to_plugin=type_to_plugin
    )
    return catalog_by_id, catalog_by_pkg, affected_by_plugin


def _merge_plugin_nodes(
    request: SolverInputRequest,
    *,
    catalog: CatalogInput | None,
    include_presets: bool,
    catalog_by_id: dict[str, CatalogPluginInput],
    catalog_by_pkg: dict[str, CatalogPluginInput],
    affected_by_plugin: dict[str, dict[str, Any]],
    installed_records: Sequence[InstalledPluginRecord],
    catalog_display: Sequence[CatalogDisplayRecord],
    all_site_dists: dict[str, importlib_metadata.Distribution],
    site_plugin_dists: dict[str, dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], dict[str, str], set[str]]:
    """合并已装包、清单及用户选项，保留每个包的版本要求。"""
    # 展示元信息索引（来自 plugin_catalog 内存或只读 YAML）
    display_by_pkg: dict[str, CatalogDisplayRecord] = {}
    display_by_id: dict[str, CatalogDisplayRecord] = {}
    for item in catalog_display:
        canon_pkg = canonicalize_name(item.package_name)
        display_by_pkg[canon_pkg] = item
        display_by_id[item.plugin_name] = item

    # 3) 构建统一的插件节点表（按规范化发行包名索引）
    # 每个条目汇总：已安装状态（含停用项）、预置、跨版本补装、用户显式安装/升级、用户显式卸载。
    nodes: dict[str, dict[str, Any]] = {}
    id_to_pkg: dict[str, str] = {}

    def _ensure_node(
        *,
        plugin_name: str,
        package_name: str,
    ) -> dict[str, Any]:
        canon_pkg = canonicalize_name(package_name, validate=True)
        if canon_pkg == _CORE_CANON or plugin_name == CORE_PLUGIN_NAME:
            raise SolverInputError(
                "CORE_NOT_A_PLUGIN",
                "auto-mas-core 由目标 SDK 单独约束，不可作为普通插件条目",
            )
        node = nodes.get(canon_pkg)
        if node is None:
            cat_entry = catalog_by_pkg.get(canon_pkg) or catalog_by_id.get(plugin_name)
            disp_entry = display_by_pkg.get(canon_pkg) or display_by_id.get(plugin_name)
            resolved_id = (
                plugin_name
                or (cat_entry.pluginName if cat_entry else "")
                or (disp_entry.plugin_name if disp_entry else "")
                or canon_pkg
            )
            node = {
                "pluginName": resolved_id,
                "packageName": canon_pkg,
                "installed": False,
                "enabled": False,
                "installedVersion": None,
                "minVersion": None,
                "requestedSpecifier": SpecifierSet(),
                "requestedVersion": None,
                "origins": set(),
                "requiresDist": [],
                "requiresServices": set(),
                "providesServices": set(),
                "configTypes": set(cat_entry.configTypes if cat_entry else ()),
                "displayNameI18n": dict(disp_entry.display_name_i18n)
                if disp_entry
                else {},
                "descriptionI18n": dict(disp_entry.description_i18n)
                if disp_entry
                else {},
                "tagsI18n": {
                    k: list(v)
                    for k, v in (disp_entry.tags_i18n.items() if disp_entry else ())
                },
            }
            if disp_entry and disp_entry.requires_dist:
                node["requiresDist"] = list(disp_entry.requires_dist)
            nodes[canon_pkg] = node
        elif plugin_name and node["pluginName"] == canon_pkg:
            node["pluginName"] = plugin_name
        if node["pluginName"]:
            id_to_pkg[node["pluginName"]] = canon_pkg
        id_to_pkg[canon_pkg] = canon_pkg
        return node

    # 3a) 已装发行插件（含停用项；跳过 core、本地源码与已确认删除项）
    for rec in installed_records:
        if rec.source == "installed" and rec.code_drift != "package_removed":
            rec_canon = canonicalize_name(rec.package_name) if rec.package_name else ""
            if (rec_canon == _CORE_CANON) != (rec.plugin_name == CORE_PLUGIN_NAME):
                raise SolverInputError("CORRUPT_REGISTRY", "核心插件与发行包身份不一致")
        if (
            rec.plugin_name == CORE_PLUGIN_NAME
            or rec.package_name == _CORE_CANON
            or rec.source == "local"
            or rec.code_drift == "package_removed"
        ):
            continue
        if rec.source != "installed" or not rec.package_name:
            continue
        canon_pkg = canonicalize_name(rec.package_name, validate=True)
        node = _ensure_node(plugin_name=rec.plugin_name, package_name=canon_pkg)
        site_info = site_plugin_dists.get(canon_pkg)
        site_dist = all_site_dists.get(canon_pkg)

        # 优先使用 site-packages 上实际 dist-info 的 PEP 440 版本，缺失时回退注册表记录版本
        if site_dist is not None:
            actual_ver = _parse_pep440_version(
                site_dist.version, field_name=f"{canon_pkg}.installedVersion"
            )
        else:
            actual_ver = _parse_pep440_version(
                rec.version, field_name=f"{rec.plugin_name}.version"
            )
        node["installed"] = True
        node["enabled"] = rec.enabled
        node["installedVersion"] = actual_ver
        node["origins"].add("installed")
        node["configTypes"].update(rec.config_types)

        # 依赖声明：site-packages METADATA 优先，回退注册表持久化记录
        if site_info is not None and site_info["requires_dist"]:
            node["requiresDist"] = list(site_info["requires_dist"])
        elif site_dist is not None and site_dist.requires:
            node["requiresDist"] = [str(r) for r in site_dist.requires if r]
        elif rec.requires_dist:
            node["requiresDist"] = list(rec.requires_dist)

        node["requiresServices"].update(rec.requires)
        node["importName"] = (site_info or {}).get("import_name") or rec.import_name

        # 展示元信息：注册表优先，缺失时从 dist-info README 注解补充
        if rec.display_name_i18n:
            node["displayNameI18n"].update(rec.display_name_i18n)
        elif site_info and site_info["display_name_i18n"]:
            node["displayNameI18n"].update(site_info["display_name_i18n"])
        if rec.description_i18n:
            node["descriptionI18n"].update(rec.description_i18n)
        elif site_info and site_info["description_i18n"]:
            node["descriptionI18n"].update(site_info["description_i18n"])
        if rec.tags_i18n:
            node["tagsI18n"].update({k: list(v) for k, v in rec.tags_i18n.items()})
        elif site_info and site_info["tags_i18n"]:
            node["tagsI18n"].update(
                {k: list(v) for k, v in site_info["tags_i18n"].items()}
            )

    # 3b) 磁盘 site-packages 中尚未写入注册表的已装发行插件（保证无后端修复同样可见）
    for site_pkg, site_info in sorted(site_plugin_dists.items()):
        if site_pkg in nodes:
            continue
        node = _ensure_node(plugin_name=site_info["plugin_name"], package_name=site_pkg)
        node["installed"] = True
        node["enabled"] = False
        node["installedVersion"] = _parse_pep440_version(
            site_info["version"], field_name=f"{site_pkg}.version"
        )
        node["origins"].add("installed")
        node["requiresDist"] = list(site_info["requires_dist"])
        node["importName"] = site_info["import_name"]
        if site_info["display_name_i18n"]:
            node["displayNameI18n"].update(site_info["display_name_i18n"])
        if site_info["description_i18n"]:
            node["descriptionI18n"].update(site_info["description_i18n"])
        if site_info["tags_i18n"]:
            node["tagsI18n"].update(
                {k: list(v) for k, v in site_info["tags_i18n"].items()}
            )

    def apply_catalog_floor(node: dict[str, Any], entry: CatalogPluginInput) -> None:
        if entry.minVersion is not None:
            floor = _parse_pep440_version(
                entry.minVersion, field_name=f"{entry.pluginName}.minVersion"
            )
            if node["minVersion"] is None or floor > node["minVersion"]:
                node["minVersion"] = floor

    # 3c) 预置清单
    if include_presets and catalog is not None:
        for preset in catalog.presets:
            canon_pkg = canonicalize_name(preset.packageName, validate=True)
            node = _ensure_node(plugin_name=preset.pluginName, package_name=canon_pkg)
            node["origins"].add("preset")
            apply_catalog_floor(node, preset)

    # 3d) 跨版本补装节点（catalog.migrations）
    if catalog is not None and catalog.migrations:
        try:
            tags = sorted(catalog.migrations, key=release_version)
        except ValueError as exc:
            raise SolverInputError("INVALID_CATALOG", str(exc)) from exc
        migration_ids = dict.fromkeys(
            plugin_id for tag in tags for plugin_id in catalog.migrations[tag]
        )
        for plugin_id in migration_ids:
            cat_entry = catalog_by_id.get(plugin_id)
            if cat_entry is None:
                raise SolverInputError(
                    "INVALID_CATALOG", f"补装节点引用了未知插件：{plugin_id}"
                )
            canon_pkg = canonicalize_name(cat_entry.packageName, validate=True)
            already_installed = canon_pkg in nodes and nodes[canon_pkg]["installed"]
            referenced_in_config = plugin_id in affected_by_plugin
            if (
                request.migrationSelection == "all"
                or referenced_in_config
                or already_installed
            ):
                node = _ensure_node(plugin_name=plugin_id, package_name=canon_pkg)
                node["origins"].add("migration")
                apply_catalog_floor(node, cat_entry)

    # 同时对已装且在 catalog 中声明了 minVersion 的插件继承版本下限
    if catalog is not None:
        for node_pkg, node in nodes.items():
            cat_entry = catalog_by_pkg.get(node_pkg) or catalog_by_id.get(
                node["pluginName"]
            )
            if cat_entry is not None:
                apply_catalog_floor(node, cat_entry)

    # 3e) 用户显式请求的安装 / 升级项
    requested_install_pkgs: set[str] = set()
    for change in request.requestedInstalls:
        try:
            canon_pkg = canonicalize_name(change.packageName, validate=True)
        except Exception as exc:  # noqa: BLE001
            raise SolverInputError(
                "INVALID_REQUEST", f"无效的请求包名：{change.packageName}"
            ) from exc
        if canon_pkg == _CORE_CANON or change.pluginName == CORE_PLUGIN_NAME:
            raise SolverInputError(
                "CORE_NOT_A_PLUGIN", "不能将 auto-mas-core 作为插件安装项"
            )
        node = _ensure_node(plugin_name=change.pluginName or "", package_name=canon_pkg)
        node["origins"].add("requested")
        requested_install_pkgs.add(canon_pkg)
        if change.version is not None:
            req_ver = _parse_pep440_version(
                change.version, field_name=f"{canon_pkg}.version"
            )
            node["requestedVersion"] = req_ver
            node["requestedSpecifier"] &= SpecifierSet(f"=={req_ver}")
        if change.specifier.strip():
            try:
                node["requestedSpecifier"] &= SpecifierSet(change.specifier.strip())
            except InvalidSpecifier as exc:
                raise SolverInputError(
                    "INVALID_SPECIFIER",
                    f"插件 {canon_pkg} 的版本约束无效：{change.specifier}",
                ) from exc
        if change.requiresDist:
            node["requiresDist"] = list(change.requiresDist)
        if change.requires:
            node["requiresServices"].update(change.requires)
        if change.displayNameI18n:
            node["displayNameI18n"].update(change.displayNameI18n)
        if change.descriptionI18n:
            node["descriptionI18n"].update(change.descriptionI18n)
        if change.tagsI18n:
            node["tagsI18n"].update({k: list(v) for k, v in change.tagsI18n.items()})
    return nodes, id_to_pkg, requested_install_pkgs


def _confirmed_uninstalls(
    selections: Sequence[str],
    nodes: dict[str, dict[str, Any]],
    id_to_pkg: dict[str, str],
    requested_install_pkgs: set[str],
) -> tuple[set[str], set[str]]:
    # 4) 归一化用户明确同意的卸载项（支持传 pluginName 或 packageName）
    confirmed_uninstall_pkgs: set[str] = set()
    confirmed_uninstall_ids: set[str] = set()
    for raw_item in selections:
        uninstall_token = raw_item.strip()
        if not uninstall_token:
            continue
        if (
            uninstall_token == CORE_PLUGIN_NAME
            or canonicalize_name(uninstall_token) == _CORE_CANON
        ):
            raise SolverInputError(
                "CANNOT_UNINSTALL_CORE", "不允许卸载核心 SDK auto-mas-core"
            )
        resolved_pkg = id_to_pkg.get(uninstall_token) or id_to_pkg.get(
            canonicalize_name(uninstall_token)
        )
        if resolved_pkg is None:
            # 未知或已移除的条目保持幂等记录，不误删其他插件
            confirmed_uninstall_ids.add(uninstall_token)
            continue
        if resolved_pkg in requested_install_pkgs:
            raise SolverInputError(
                "CONTRADICTORY_SELECTION",
                f"插件 {nodes[resolved_pkg]['pluginName']} 同时出现在安装和卸载列表中",
            )
        confirmed_uninstall_pkgs.add(resolved_pkg)
        confirmed_uninstall_ids.add(nodes[resolved_pkg]["pluginName"])
    return confirmed_uninstall_pkgs, confirmed_uninstall_ids


def _dependency_edges(
    nodes: dict[str, dict[str, Any]],
    site_dirs: Sequence[Path],
    all_site_dists: dict[str, importlib_metadata.Distribution],
    marker_env: Mapping[str, str],
) -> dict[str, dict[str, list[dict[str, str]]]]:
    """关联安装文件中的硬服务依赖和适用于目标平台的包依赖。"""
    for node in nodes.values():
        distribution = all_site_dists.get(node["packageName"])
        source_dirs = (
            (Path(str(distribution.locate_file(""))),)
            if distribution is not None
            else site_dirs
        )
        provides, requires, unknown_providers, unknown_requirements = (
            scan_static_plugin_services(source_dirs, node.get("importName", ""))
        )
        node["requiresServices"].update(requires)
        node["providesServices"].update(provides)
        node["unknownProviders"] = unknown_providers
        node["unknownRequirements"] = unknown_requirements

    # 5) 构造静态依赖图（同时覆盖 Requires-Dist 包依赖（含中间共享库传递）与服务 requires -> provides_services）
    service_providers: dict[str, set[str]] = {}
    for node_pkg, node in nodes.items():
        for svc in node["providesServices"]:
            service_providers.setdefault(svc, set()).add(node_pkg)

    site_requirements = {
        package: dist.requires or () for package, dist in all_site_dists.items()
    }

    # direct_edges[dependent_pkg][dependency_pkg] = list of edge descriptors
    direct_edges: dict[str, dict[str, list[dict[str, str]]]] = {
        pkg: {} for pkg in nodes
    }
    for node_pkg, node in nodes.items():
        # 5a) 包依赖（直接 + 经非插件库传递到达另一已知插件）
        for req in sorted(
            _active_requirements(node["requiresDist"], marker_env),
            key=lambda req: canonicalize_name(req.name),
        ):
            queue = deque([(req, "")])
            visited = set()
            while queue:
                dependency, via = queue.popleft()
                package = canonicalize_name(dependency.name)
                if package in (node_pkg, _CORE_CANON):
                    continue
                if package in nodes:
                    direct_edges[node_pkg].setdefault(package, []).append(
                        {
                            "relation": "package_dependency",
                            "requirement": f"{req} (via {via})" if via else str(req),
                        }
                    )
                    # 插件基础依赖已由图的独立节点覆盖，但其 extras 由本条边激活。
                    raw_requirements = nodes[package]["requiresDist"]
                    extras = dependency.extras
                else:
                    raw_requirements = site_requirements.get(package, ())
                    extras = {"", *dependency.extras}

                for extra in sorted(extras):
                    state = (package, extra)
                    if state in visited:
                        continue
                    visited.add(state)
                    active = _active_requirements(
                        raw_requirements, {**marker_env, "extra": extra}
                    )
                    queue.extend(
                        (child, package)
                        for child in sorted(
                            active, key=lambda child: canonicalize_name(child.name)
                        )
                    )

        # 5b) 服务依赖（requires -> provides_services）
        for svc in sorted(node["requiresServices"]):
            for provider_pkg in sorted(service_providers.get(svc, ())):
                if provider_pkg == node_pkg:
                    continue
                direct_edges[node_pkg].setdefault(provider_pkg, []).append(
                    {
                        "relation": "service_dependency",
                        "requirement": f"service:{svc}",
                    }
                )
    return direct_edges


def _uninstall_conflicts(
    nodes: dict[str, dict[str, Any]],
    direct_edges: dict[str, dict[str, list[dict[str, str]]]],
    confirmed_uninstall_pkgs: set[str],
) -> tuple[set[str], list[dict[str, Any]]]:
    # 6) 保留集合与卸载引用冲突不动点计算
    # 未获用户明确同意卸载的插件一律保留，其依赖闭包也一并保留；
    # 若用户选择的卸载项仍被保留插件（直接或传递）引用，则报告全部依赖者并保护该依赖不被静默移除。
    # 每个保留根按广度优先遍历。报告只需插件路径及指向卸载项的最后一条边。
    paths_from_retained: dict[str, list[tuple[list[str], dict[str, str]]]] = {}
    retained_roots = (
        nodes.keys() - confirmed_uninstall_pkgs if confirmed_uninstall_pkgs else set()
    )
    for root_pkg in sorted(retained_roots):
        bfs_queue = deque([[root_pkg]])
        seen_for_root = {root_pkg}
        while bfs_queue:
            path = bfs_queue.popleft()
            cur_pkg = path[-1]
            for dep_pkg, descriptors in sorted(direct_edges[cur_pkg].items()):
                new_path = [*path, dep_pkg]
                if dep_pkg in confirmed_uninstall_pkgs:
                    paths_from_retained.setdefault(dep_pkg, []).extend(
                        (new_path, descriptor) for descriptor in descriptors
                    )
                if dep_pkg not in seen_for_root:
                    seen_for_root.add(dep_pkg)
                    bfs_queue.append(new_path)

    blocked_uninstalls = set(paths_from_retained)
    effective_uninstalls: set[str] = confirmed_uninstall_pkgs - blocked_uninstalls

    if effective_uninstalls:
        retained = [
            node for pkg, node in nodes.items() if pkg not in effective_uninstalls
        ]
        if any(node["unknownRequirements"] for node in retained) or (
            any(node["requiresServices"] for node in retained)
            and any(nodes[pkg]["unknownProviders"] for pkg in effective_uninstalls)
        ):
            raise SolverInputError(
                "SERVICE_METADATA_INCOMPLETE",
                "无法只读确认保留插件的服务依赖，请核对卸载项",
            )

    uninstall_conflicts: list[dict[str, Any]] = []
    for target_pkg in sorted(blocked_uninstalls, key=lambda p: nodes[p]["pluginName"]):
        target_node = nodes[target_pkg]
        dep_entries: list[dict[str, Any]] = []
        seen_dependents: set[tuple[str, str]] = set()
        for path, last_edge in paths_from_retained[target_pkg]:
            root_dep_pkg = path[0]
            root_dep_node = nodes[root_dep_pkg]
            dedup_key = (root_dep_pkg, last_edge["relation"])
            if dedup_key in seen_dependents:
                continue
            seen_dependents.add(dedup_key)
            dep_entries.append(
                {
                    "pluginName": root_dep_node["pluginName"],
                    "packageName": root_dep_pkg,
                    "enabled": root_dep_node["enabled"],
                    "relation": last_edge["relation"],
                    "requirement": last_edge["requirement"],
                    "direct": len(path) == 2,
                    "path": [nodes[p]["pluginName"] for p in path],
                }
            )
        dep_entries.sort(
            key=lambda item: (not item["direct"], item["pluginName"], item["relation"])
        )
        uninstall_conflicts.append(
            {
                "pluginName": target_node["pluginName"],
                "packageName": target_pkg,
                "reason": "uninstall_still_referenced",
                "dependents": dep_entries,
            }
        )
    return effective_uninstalls, uninstall_conflicts


def _format_plugins(
    nodes: dict[str, dict[str, Any]],
    direct_edges: dict[str, dict[str, list[dict[str, str]]]],
    confirmed_uninstall_pkgs: set[str],
    effective_uninstalls: set[str],
    requested_install_pkgs: set[str],
    affected_by_plugin: dict[str, dict[str, Any]],
    excluded_versions: dict[str, list[str]],
    resolved: _ResolvedTarget,
    locale: str,
) -> tuple[list[str], list[dict[str, Any]]]:
    blocked_uninstalls = confirmed_uninstall_pkgs - effective_uninstalls
    # 7) 生成最终联合求解 requirements、exclusionConstraints 与展示条目
    requirements: list[str] = []
    plugins_out: list[dict[str, Any]] = []

    # 反向索引：每个插件的全部直接依赖者（供展示）
    reverse_dependents: dict[str, set[str]] = {pkg: set() for pkg in nodes}
    for src_pkg, edges in direct_edges.items():
        for dst_pkg in edges:
            reverse_dependents[dst_pkg].add(src_pkg)

    for out_pkg in sorted(nodes, key=lambda p: (nodes[p]["pluginName"], p)):
        node = nodes[out_pkg]
        plugin_name = node["pluginName"]
        installed_ver: Version | None = node["installedVersion"]
        min_ver: Version | None = node["minVersion"]
        req_spec: SpecifierSet = node["requestedSpecifier"]
        requested_ver: Version | None = node["requestedVersion"]
        pkg_excluded = excluded_versions.get(out_pkg, [])

        # 计算有效下限：已装发行插件始终保留已装版本下限，与补装/预置 minVersion 取较大值
        lower_bound: Version | None = installed_ver
        if min_ver is not None and (lower_bound is None or min_ver > lower_bound):
            lower_bound = min_ver

        sdk_match = match_sdk_requirement(
            node["requiresDist"], resolved.sdk, marker_env=resolved.marker_env
        )

        if out_pkg in effective_uninstalls:
            action: PluginAction = "uninstall"
            effective_spec: str | None = None
        else:
            if out_pkg in blocked_uninstalls:
                action = "uninstall_blocked"
                node["origins"].add("dependency_of_retained")
            elif not node["installed"]:
                action = "install"
            elif (
                out_pkg in requested_install_pkgs
                or (
                    min_ver is not None
                    and installed_ver is not None
                    and min_ver > installed_ver
                )
                or (installed_ver is not None and str(installed_ver) in pkg_excluded)
                or (sdk_match["declared"] and not sdk_match["matchesTarget"])
            ):
                action = "upgrade"
            else:
                action = "keep"

            effective_spec = _canonical_specifier(
                package_name=out_pkg,
                lower_bound=lower_bound,
                requested_spec=req_spec,
            )
            requirements.append(effective_spec)

        affected = affected_by_plugin.get(
            plugin_name,
            {"scripts": 0, "plans": 0, "games": 0, "configTypes": []},
        )
        display_name = _pick_i18n_text(node["displayNameI18n"], locale, plugin_name)
        plugins_out.append(
            {
                "pluginName": plugin_name,
                "packageName": out_pkg,
                "displayName": display_name,
                "displayNameI18n": dict(sorted(node["displayNameI18n"].items())),
                "descriptionI18n": dict(sorted(node["descriptionI18n"].items())),
                "tagsI18n": {k: list(v) for k, v in sorted(node["tagsI18n"].items())},
                "installed": node["installed"],
                "enabled": node["enabled"],
                "installedVersion": str(installed_ver)
                if installed_ver is not None
                else None,
                "minVersion": str(min_ver) if min_ver is not None else None,
                "requestedVersion": str(requested_ver)
                if requested_ver is not None
                else None,
                "effectiveSpecifier": effective_spec,
                "action": action,
                "origins": sorted(node["origins"]),
                "configTypes": sorted(node["configTypes"]),
                "affectedData": affected,
                "requiresDist": list(node["requiresDist"]),
                "sdkRequirement": sdk_match,
                "dependsOn": sorted(
                    nodes[dep]["pluginName"] for dep in direct_edges.get(out_pkg, {})
                ),
                "dependents": sorted(
                    nodes[dep]["pluginName"]
                    for dep in reverse_dependents.get(out_pkg, set())
                ),
                "excludedVersions": list(pkg_excluded),
            }
        )
    return requirements, plugins_out


def _default_legacy_plugin_site(
    legacy_site: Path | None, host_site_dirs: Sequence[Path]
) -> Path | None:
    """按现役解释器的 venv 标记决定是否读取 M5 旧插件目录。"""
    if legacy_site is None:
        return None
    for directory in host_site_dirs:
        path = directory.absolute()
        for root in (path, *path.parents):
            if (root / "pyvenv.cfg").is_file():
                if (root / "auto-mas-managed-plugins.marker").is_file():
                    return None
                break
    return legacy_site


def build_solver_input(
    request: SolverInputRequest,
    *,
    installed_records: Sequence[InstalledPluginRecord],
    catalog_display: Sequence[CatalogDisplayRecord] = (),
    config_dir: Path | None = None,
    plugins_site_dir: Path | None = None,
    legacy_plugins_site_dir: Path | None = None,
    repo_root: Path | None = None,
    staged_source_root: Path | None = None,
    target_core_site: Path | None = None,
    host_site_dirs: Sequence[Path] = (),
    preferred_mirror: str | None = None,
) -> dict[str, Any]:
    """统一核心构造器：在线后端与离线只读入口共用，产出等价求解输入、展示条目与卸载引用冲突。"""
    if request.operationId is not None and not _ULID_RE.fullmatch(request.operationId):
        raise SolverInputError(
            "INVALID_OPERATION_ID",
            f"operationId 必须为 26 位规范 ULID：{request.operationId}",
        )

    resolved = _resolve_solver_target(
        request,
        repo_root=repo_root,
        staged_source_root=staged_source_root,
        target_core_site=target_core_site,
        host_site_dirs=host_site_dirs,
        preferred_mirror=preferred_mirror,
    )
    excluded_versions = _normalize_excluded_versions(request.excludedVersions)
    catalog_by_id, catalog_by_pkg, affected_by_plugin = _index_catalog(
        resolved.catalog, resolved.bundled_table, installed_records, config_dir
    )
    if plugins_site_dir is None:
        plugins_site_dir = _default_legacy_plugin_site(
            legacy_plugins_site_dir, host_site_dirs
        )
    site_dirs = tuple(
        dict.fromkeys(
            (
                *((plugins_site_dir,) if plugins_site_dir is not None else ()),
                *host_site_dirs,
            )
        )
    )
    all_site_dists, site_plugin_dists = _scan_site_distributions(site_dirs)
    nodes, id_to_pkg, requested_install_pkgs = _merge_plugin_nodes(
        request,
        catalog=resolved.catalog,
        include_presets=resolved.include_presets,
        catalog_by_id=catalog_by_id,
        catalog_by_pkg=catalog_by_pkg,
        affected_by_plugin=affected_by_plugin,
        installed_records=installed_records,
        catalog_display=catalog_display,
        all_site_dists=all_site_dists,
        site_plugin_dists=site_plugin_dists,
    )
    confirmed_uninstall_pkgs, confirmed_uninstall_ids = _confirmed_uninstalls(
        request.confirmedUninstalls, nodes, id_to_pkg, requested_install_pkgs
    )
    edges = _dependency_edges(nodes, site_dirs, all_site_dists, resolved.marker_env)
    effective_uninstalls, uninstall_conflicts = _uninstall_conflicts(
        nodes, edges, confirmed_uninstall_pkgs
    )
    requirements, plugins_out = _format_plugins(
        nodes,
        edges,
        confirmed_uninstall_pkgs,
        effective_uninstalls,
        requested_install_pkgs,
        affected_by_plugin,
        excluded_versions,
        resolved,
        request.locale,
    )
    target = resolved.target
    runtime_target = {
        "appVersion": target.appVersion,
        "sdkVersion": str(resolved.sdk.version),
        "pythonVersion": resolved.python_version,
        "platform": resolved.platform_id,
    }
    if target.targetSourceCommit is not None:
        runtime_target["targetSourceCommit"] = target.targetSourceCommit
    if target.sourceChannel:
        runtime_target["sourceChannel"] = target.sourceChannel

    # 维护范围内、本轮保留或安装的发行包在正式版与预发布版中都要求 Runtime 精确核验 SDK 锁定。
    maintained_packages = set(catalog_by_pkg)
    if (bundled_table := resolved.bundled_table) is not None:
        maintained_packages.update(
            canonicalize_name(entry.packageName)
            for entry in (
                *bundled_table.presets,
                *bundled_table.adapters,
                *bundled_table.companions,
            )
        )
    solver_payload: dict[str, Any] = {
        "schemaVersion": 1,
        "target": runtime_target,
        "sources": resolved.sources,
        "hostDependencies": resolved.host_deps,
        "hostConstraints": resolved.host_constraints,
        "requirements": sorted(requirements),
        "sdkPinnedPackages": sorted(
            maintained_packages.intersection(nodes) - effective_uninstalls
        ),
        "excludedVersions": excluded_versions,
    }
    return {
        "status": "ok",
        "readyToSolve": not uninstall_conflicts,
        "solverInput": {
            **solver_payload,
            "operationId": request.operationId or new_operation_id(),
        },
        "inputDigest": _canonical_digest(solver_payload),
        "sdk": resolved.sdk.to_dict(),
        "operationKind": request.operationKind,
        "originAppVersion": target.originAppVersion,
        "confirmedUninstalls": sorted(confirmed_uninstall_ids),
        "plugins": plugins_out,
        "uninstallConflicts": uninstall_conflicts,
    }


def build_offline_solver_input(
    request: SolverInputRequest,
    *,
    data_root: Path,
    repo_root: Path | None = None,
    staged_source_root: Path | None = None,
    target_core_site: Path | None = None,
    plugins_site_dir: Path | None = None,
    host_site_dirs: Sequence[Path] | None = None,
) -> dict[str, Any]:
    """业务后端停机后的本地只读构造入口（零插件加载、零磁盘写入、零 app.core 导入）。"""
    config_dir = data_root / "config"
    effective_host_sites = (
        tuple(host_site_dirs)
        if host_site_dirs is not None
        else tuple(Path(p) for p in site.getsitepackages())
    )
    installed = read_registry_records_from_file(config_dir / "plugin_registry.yaml")
    catalog_display = read_catalog_display_from_file(config_dir / "plugin_catalog.yaml")
    preferred_mirror = (
        None
        if request.sources is not None
        else read_preferred_mirror_from_setting(config_dir)
    )
    return build_solver_input(
        request,
        installed_records=installed,
        catalog_display=catalog_display,
        config_dir=config_dir,
        plugins_site_dir=plugins_site_dir,
        legacy_plugins_site_dir=data_root / "plugins" / "pypi" / "site-packages",
        repo_root=repo_root,
        staged_source_root=staged_source_root,
        target_core_site=target_core_site,
        host_site_dirs=effective_host_sites,
        preferred_mirror=preferred_mirror,
    )


__all__ = [
    "AffectedDataOut",
    "CatalogDisplayRecord",
    "CatalogInput",
    "CatalogPluginInput",
    "DEFAULT_MIRRORS",
    "InstalledPluginRecord",
    "OperationKind",
    "PluginAction",
    "RequestedPluginChange",
    "RuntimeSolverInputOut",
    "SdkIdentity",
    "SdkIdentityOut",
    "SdkKind",
    "SdkRequirementMatchOut",
    "SdkSource",
    "SolverInputError",
    "SolverInputOut",
    "SolverInputRequest",
    "SolverPluginItemOut",
    "SolverSource",
    "SolverTargetInput",
    "SolverTargetOut",
    "UninstallConflictOut",
    "UninstallDependentOut",
    "build_marker_environment",
    "build_offline_solver_input",
    "build_solver_input",
    "default_platform_id",
    "match_sdk_requirement",
    "new_operation_id",
    "normalize_platform",
    "normalize_python_version",
    "read_catalog_display_from_file",
    "read_preferred_mirror_from_setting",
    "read_registry_records_from_file",
    "resolve_host_dependencies_and_constraints",
    "resolve_sources",
    "resolve_target_sdk",
]
