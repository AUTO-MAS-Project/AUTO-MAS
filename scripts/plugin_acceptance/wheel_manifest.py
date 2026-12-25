"""从实际配套 wheel 读取验收清单，不导入插件代码。"""

from __future__ import annotations

import hashlib
import lzma
import re
import tomllib
import zlib
from collections.abc import Iterable
from dataclasses import dataclass, replace
from email.message import Message
from email.parser import Parser
from pathlib import Path
from typing import Any
from zipfile import BadZipFile, ZipFile

from packaging.markers import default_environment
from packaging.requirements import Requirement
from packaging.utils import (
    InvalidWheelFilename,
    canonicalize_name,
    parse_wheel_filename,
)
from packaging.version import InvalidVersion, Version

REQUIRED_PACKAGES = (
    Path(__file__).resolve().parents[2] / "tests/plugin_acceptance/packages.toml"
)
MAX_METADATA_BYTES = 8 * 1024 * 1024


class PluginMetadataError(ValueError):
    """wheel 元数据、发行名或插件标记不符合验收清单。"""


class SdkVersionMismatch(PluginMetadataError):
    """wheel 缺少有效的 SDK 依赖或不兼容目标宿主 SDK。"""


@dataclass(frozen=True)
class WheelMetadata:
    """单个 wheel 的发行元数据，不包含压缩包正文。"""

    package: str
    version: str
    plugin_id: str | None
    requires_core: tuple[str, ...]
    sha256: str
    filename: str


def _core_requirements(metadata: object) -> tuple[str, ...]:
    values = getattr(metadata, "get_all")("Requires-Dist", []) or []
    requirements: list[str] = []
    for value in values:
        try:
            requirement = Requirement(value)
        except ValueError as error:
            raise PluginMetadataError(f"无效的 Requires-Dist 声明：{value}") from error
        if canonicalize_name(requirement.name) == "auto-mas-core":
            requirements.append(str(requirement))
    return tuple(requirements)


def _checked_version(
    metadata: Any, filename: str, package: str, wheel_version: Version
) -> str:
    """核对元数据 Name/Version 与文件名一致；返回元数据中的原始版本字符串。"""
    raw_name = metadata.get("Name")
    raw_version = metadata.get("Version")
    if raw_name is None or raw_version is None:
        raise PluginMetadataError(f"wheel 元数据缺少 Name 或 Version：{filename}")
    if canonicalize_name(raw_name) != package:
        raise PluginMetadataError(f"wheel 发行名与文件名不一致：{filename}")
    try:
        parsed_version = Version(raw_version)
    except InvalidVersion as error:
        raise PluginMetadataError(f"wheel 元数据版本无效：{filename}") from error
    if parsed_version != wheel_version:
        raise PluginMetadataError(f"wheel 版本与文件名不一致：{filename}")
    return str(raw_version)


def _plugin_markers(metadata: Any) -> tuple[bool, bool, list[str]]:
    """从 Keywords 返回 (auto-mas-plugin 标记, auto-mas-library 标记, 插件 ID 列表)。"""
    keywords = re.split(r"[,\s]+", metadata.get("Keywords", ""))
    ids = [
        key.removeprefix("auto-mas-id:")
        for key in keywords
        if key.startswith("auto-mas-id:")
    ]
    return "auto-mas-plugin" in keywords, "auto-mas-library" in keywords, ids


def _check_sdk_requirement(
    filename: str, requires_core: tuple[str, ...], target: Version, expect_plugin: bool
) -> None:
    """校验对当前平台生效的 Core 约束，插件须至少声明一条有效的版本要求。"""
    requirements = [Requirement(value) for value in requires_core]
    active = [
        req
        for req in requirements
        if req.marker is None
        or ("extra" not in str(req.marker) and req.marker.evaluate())
    ]
    if expect_plugin and (
        not active or any(not req.specifier or req.url for req in active)
    ):
        raise SdkVersionMismatch(f"{filename} 缺少有效的 auto-mas-core 版本要求")
    if any(not req.specifier.contains(target, prereleases=True) for req in active):
        raise SdkVersionMismatch(f"{filename} 不兼容 auto-mas-core=={target}")


def _checked_plugin_id(
    filename: str,
    is_plugin: bool,
    ids: list[str],
    *,
    require_plugin: bool,
    expected_plugin_id: str | None,
    library: bool,
) -> str | None:
    """按插件标记、清单预期与共享库角色核对插件 ID；返回解析出的 ID。"""
    plugin_id = None
    if is_plugin:
        if len(ids) != 1 or not ids[0]:
            raise PluginMetadataError(f"插件 ID 缺失或重复：{filename}")
        plugin_id = ids[0]
    elif ids:
        raise PluginMetadataError(
            f"声明了插件 ID 但缺少 auto-mas-plugin 标识：{filename}"
        )
    if require_plugin and plugin_id is None:
        raise PluginMetadataError(f"{filename} 必须声明 auto-mas-plugin 插件标记")
    if expected_plugin_id is not None and plugin_id != expected_plugin_id:
        raise PluginMetadataError(
            f"{filename} 应声明插件 ID {expected_plugin_id}，"
            f"实际为 {plugin_id or '未声明插件'}"
        )
    if library and plugin_id is not None:
        raise PluginMetadataError(f"{filename} 应为共享库，却声明了插件 ID {plugin_id}")
    return plugin_id


def _read_metadata(archive: ZipFile, wheel_name: str) -> Message:
    """读取 wheel 唯一 METADATA 并解析；格式或数量不合规抛 PluginMetadataError。"""
    paths = [
        name for name in archive.namelist() if name.endswith(".dist-info/METADATA")
    ]
    if len(paths) != 1:
        raise PluginMetadataError(f"wheel 必须包含唯一 METADATA：{wheel_name}")
    entry = archive.getinfo(paths[0])
    if entry.file_size > MAX_METADATA_BYTES:
        raise PluginMetadataError(f"wheel 的 METADATA 超过 8 MB：{wheel_name}")
    try:
        return Parser().parsestr(archive.read(entry).decode("utf-8"))
    except UnicodeDecodeError as error:
        raise PluginMetadataError(
            f"wheel 元数据不是有效 UTF-8：{wheel_name}"
        ) from error


def read_wheel_metadata(wheel: Path) -> Message | None:
    """只读读取 wheel 的 METADATA；包体缺失、超限或损坏返回 None。"""
    try:
        with ZipFile(wheel) as archive:
            return _read_metadata(archive, wheel.name)
    except (
        PluginMetadataError,
        BadZipFile,
        OSError,
        KeyError,
        RuntimeError,
        EOFError,
        NotImplementedError,
        ValueError,
        zlib.error,
        lzma.LZMAError,
    ):
        return None


def active_requirements(
    metadata: Message, *, extras: Iterable[str] = ()
) -> tuple[Requirement, ...]:
    """返回当前环境真实生效的 Requires-Dist 依赖；未启用的 extra 依赖不计入。"""
    environment = default_environment()
    contexts = [environment, *({**environment, "extra": extra} for extra in extras)]
    requirements: list[Requirement] = []
    for raw in metadata.get_all("Requires-Dist", []) or []:
        try:
            requirement = Requirement(raw)
        except ValueError:
            continue
        if requirement.marker is not None and not any(
            requirement.marker.evaluate(context) for context in contexts
        ):
            continue
        requirements.append(requirement)
    return tuple(requirements)


def inspect_metadata(
    metadata: Any,
    filename: str,
    *,
    sdk_version: str | None = None,
    expected_plugin_id: str | None = None,
    library: bool = False,
    require_plugin: bool = False,
) -> WheelMetadata:
    """按文件名核对已解析 METADATA 的发行身份、目标 SDK 依赖与插件标记。

    目标 SDK 约束先于插件身份判断，避免历史旧版 wheel 在无证据扫描中
    被误报为元数据损坏。
    """
    try:
        wheel_name, wheel_version, _, _ = parse_wheel_filename(filename)
    except InvalidWheelFilename as error:
        raise PluginMetadataError(f"wheel 文件名无效：{filename}") from error
    package = canonicalize_name(wheel_name)
    raw_version = _checked_version(metadata, filename, package, wheel_version)
    is_plugin, declares_library, ids = _plugin_markers(metadata)
    requires_core = _core_requirements(metadata)
    # 按调用方预期角色判断依赖约束：历史旧版可能没有插件关键字，不能据此跳过 SDK 校验。
    expect_plugin = (
        (not library)
        and not declares_library
        and (is_plugin or require_plugin or expected_plugin_id is not None)
    )
    if sdk_version is not None:
        _check_sdk_requirement(
            filename, requires_core, Version(str(sdk_version)), expect_plugin
        )
    plugin_id = _checked_plugin_id(
        filename,
        is_plugin,
        ids,
        require_plugin=require_plugin,
        expected_plugin_id=expected_plugin_id,
        library=library,
    )
    return WheelMetadata(
        package=package,
        version=raw_version,
        plugin_id=plugin_id,
        requires_core=requires_core,
        sha256="",
        filename=filename,
    )


def inspect_wheel(
    wheel: Path,
    *,
    sdk_version: str | None = None,
    expected_plugin_id: str | None = None,
    library: bool = False,
    require_plugin: bool = False,
) -> WheelMetadata:
    """只读 wheel 元数据，核对发行身份、插件 ID 与目标 SDK 依赖。"""
    try:
        with ZipFile(wheel) as archive:
            metadata = _read_metadata(archive, wheel.name)
    except PluginMetadataError:
        raise
    except (
        BadZipFile,
        OSError,
        KeyError,
        RuntimeError,
        EOFError,
        NotImplementedError,
        ValueError,
        zlib.error,
        lzma.LZMAError,
    ) as error:
        raise PluginMetadataError(f"无法读取 wheel：{wheel.name}") from error
    info = inspect_metadata(
        metadata,
        wheel.name,
        sdk_version=sdk_version,
        expected_plugin_id=expected_plugin_id,
        library=library,
        require_plugin=require_plugin,
    )
    try:
        with wheel.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError as error:
        raise PluginMetadataError(f"无法读取 wheel：{wheel.name}") from error
    return replace(info, sha256=digest)


def load_inventory(required_packages: Path) -> tuple[dict[str, str], set[str]]:
    """读取配套清单，返回规范化发行名到插件 ID 的映射与共享库集合。"""
    with required_packages.open("rb") as file:
        inventory = tomllib.load(file)
    if not isinstance(inventory, dict):
        raise ValueError("配套清单必须是 TOML 表")
    raw_plugins = inventory.get("plugins")
    raw_libraries = inventory.get("libraries")
    if not isinstance(raw_plugins, dict):
        raise ValueError("配套清单缺少 [plugins] 表")
    if not isinstance(raw_libraries, list):
        raise ValueError("配套清单缺少 libraries 列表")
    plugins: dict[str, str] = {}
    for name, expected_id in raw_plugins.items():
        if (
            not isinstance(name, str)
            or not isinstance(expected_id, str)
            or not expected_id
        ):
            raise ValueError("配套清单的插件映射必须是发行名到插件 ID 的字符串")
        plugins[canonicalize_name(name)] = expected_id
    libraries: set[str] = set()
    for name in raw_libraries:
        if not isinstance(name, str) or not name:
            raise ValueError("配套清单的 libraries 只能包含字符串")
        libraries.add(canonicalize_name(name))
    return plugins, libraries


def read_wheel_manifest(
    sources: dict[str, Path],
    *,
    required_packages: Path | None = None,
    sdk_version: str | None = None,
    packages: set[str] | None = None,
) -> list[dict[str, str | None]]:
    """按清单核对包的身份；指定 ``packages`` 时只校验并返回选中子集。"""
    plugins: dict[str, str] = {}
    libraries: set[str] = set()
    if required_packages is not None:
        if not sdk_version:
            raise ValueError("完整批次必须指定宿主 SDK 版本")
        plugins, libraries = load_inventory(required_packages)
        required = plugins.keys() | libraries
        if packages is not None:
            required = required & packages
        if missing := required - sources.keys():
            raise ValueError(f"配套 wheel 缺少维护包：{', '.join(sorted(missing))}")
    manifest: list[dict[str, str | None]] = []
    plugin_ids: set[str] = set()
    for package, wheel in sources.items():
        canonical = canonicalize_name(package)
        if packages is not None and canonical not in packages:
            continue
        listed_plugin = canonical in plugins
        listed_library = canonical in libraries
        info = inspect_wheel(
            wheel,
            sdk_version=sdk_version,
            expected_plugin_id=plugins.get(canonical),
            library=listed_library,
            require_plugin=not listed_plugin and not listed_library,
        )
        if info.package != canonical:
            raise PluginMetadataError(
                f"wheel 发行名与来源键不一致：{wheel.name}（来源键 {package}）"
            )
        if info.plugin_id is not None:
            if info.plugin_id in plugin_ids:
                raise PluginMetadataError(f"插件 ID 缺失或重复：{wheel.name}")
            plugin_ids.add(info.plugin_id)
        manifest.append(
            {
                "package": package,
                "version": info.version,
                "plugin_id": info.plugin_id,
                "sha256": info.sha256,
            }
        )
    return manifest
