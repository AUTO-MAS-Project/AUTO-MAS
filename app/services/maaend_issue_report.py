#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team
#
#   This file is part of AUTO-MAS.
#
#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of the
#   License, or (at your option) any later version.
#
#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty of
#   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See
#   the GNU Affero General Public License for more details.
#
#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.

"""MaaEnd 手动导出沿用适配器的 MXU 分卷格式，插件无法加载时也能打包。"""

import hashlib
import re
import shutil
import zipfile
import zlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Annotated

import json5
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from pydantic.alias_generators import to_snake

from app.config import ConfigEntry, ConfigGroup, FolderPath
from app.config.types import STANDARD_BLOCKED_DIRS, path_policy
from app.utils import get_logger

logger = get_logger("MaaEnd 日志打包")

_UNSAFE_NAME_CHARS = re.compile(r'[\\/:*?"<>|]')
_ARCHIVE_SEPARATORS = re.compile(r"[\\/]+")
_DRIVE_PREFIX = re.compile(r"^[A-Za-z]:")
_INSTALLATION_PATH = TypeAdapter(
    Annotated[
        Path | None, path_policy(kind="folder", blocked_dirs=STANDARD_BLOCKED_DIRS)
    ]
)
_LOG_BUNDLE_PATH = TypeAdapter(FolderPath)


@dataclass(frozen=True)
class SegmentedArchiveLayout:
    project_identity_file: str
    debug_directory: str
    root_log_extensions: frozenset[str]
    nested_log_extensions: frozenset[str]
    configuration_directory: str
    image_directories: tuple[str, ...]
    image_extensions: frozenset[str]


class _PackageArchiveLayout(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    reuse_flag_field: str = Field(alias="reuseFlagField", pattern=r"^[A-Za-z_]+$")
    reuse_directory_field: str = Field(
        alias="reuseDirectoryField", pattern=r"^[A-Za-z_]+$"
    )
    default_reuse_directory: str = Field(
        alias="defaultReuseDirectory", pattern=r"^[A-Za-z0-9_-]{1,64}$"
    )
    project_identity_file: str = Field(
        alias="projectIdentityFile", pattern=r"^[A-Za-z0-9_-]+\.json$"
    )
    debug_directory: str = Field(alias="debugDirectory", pattern=r"^[A-Za-z0-9_-]+$")
    root_log_extensions: list[str] = Field(
        alias="rootLogExtensions", min_length=1, max_length=10
    )
    nested_log_extensions: list[str] = Field(
        alias="nestedLogExtensions", min_length=1, max_length=10
    )
    configuration_directory: str = Field(
        alias="configurationDirectory", pattern=r"^[A-Za-z0-9_-]+$"
    )
    image_directories: list[str] = Field(alias="imageDirectories", max_length=10)
    image_extensions: list[str] = Field(
        alias="imageExtensions", min_length=1, max_length=10
    )

    def file_layout(self) -> SegmentedArchiveLayout:
        if any(
            not re.fullmatch(r"[A-Za-z0-9_-]+", name) for name in self.image_directories
        ):
            raise ValueError("MaaEnd 截图目录必须是单层相对路径")
        extensions = [
            *self.root_log_extensions,
            *self.nested_log_extensions,
            *self.image_extensions,
        ]
        if any(
            not re.fullmatch(r"\.[a-z0-9]{1,10}", extension) for extension in extensions
        ):
            raise ValueError("MaaEnd 诊断文件扩展名无效")
        return SegmentedArchiveLayout(
            project_identity_file=self.project_identity_file,
            debug_directory=self.debug_directory,
            root_log_extensions=frozenset(self.root_log_extensions),
            nested_log_extensions=frozenset(self.nested_log_extensions),
            configuration_directory=self.configuration_directory,
            image_directories=tuple(self.image_directories),
            image_extensions=frozenset(self.image_extensions),
        )


@dataclass
class LogExport:
    """一次导出的结果，对应导出根目录下的一个日志包目录。"""

    directory: Path
    volumes: list[Path] = field(default_factory=list)
    files: int = 0
    failed_files: int = 0
    bytes: int = 0


def read_project_info(root_path: Path, identity_file: str) -> tuple[str, str]:
    """读取 MaaEnd 安装目录 ``interface.json`` 声明的项目名与版本。

    只用于压缩包命名：公开的 ``interface.json`` 与 MXU 导出时的取值口径一致。

    Args:
        root_path (Path): MaaEnd 安装目录。

    Returns:
        tuple[str, str]: 项目名与版本；读不到名称时回退 ``mxu``，版本缺失为空串。
    """

    try:
        value = json5.loads(
            _source_under(root_path, identity_file).read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return "mxu", ""
    if not isinstance(value, dict):
        return "mxu", ""
    name = value.get("name")
    version = value.get("version")
    return (
        safe_file_name(name) or "mxu",
        safe_file_name(version) if isinstance(version, str) else "",
    )


def safe_file_name(text: object) -> str:
    """去掉文件名非法字符，保留可读部分。"""

    if not isinstance(text, str):
        return ""
    return _UNSAFE_NAME_CHARS.sub("_", text).strip(". ")[:100]


def _source_under(root: Path, relative: str) -> Path:
    candidate = (root / relative).resolve()
    if candidate == root or not candidate.is_relative_to(root):
        raise ValueError("MaaEnd 诊断目录超出安装范围")
    return candidate


def _collect_files(
    directory: Path,
    prefix: str,
    *,
    suffixes: frozenset[str] | None = None,
    recursive: bool = False,
) -> list[tuple[Path, str]]:
    """收集指定目录；可选目录缺失时跳过，读取失败直接向调用方报错。"""

    try:
        children = sorted(directory.iterdir())
    except FileNotFoundError:
        return []
    entries = []
    for path in children:
        if path.is_symlink() or path.is_junction():
            continue
        member = f"{prefix}/{path.name}" if prefix else path.name
        if recursive and path.is_dir():
            entries.extend(
                _collect_files(path, member, suffixes=suffixes, recursive=True)
            )
        elif path.is_file() and (suffixes is None or path.suffix.lower() in suffixes):
            entries.append((path, member))
    return sorted(entries, key=lambda entry: entry[1])


def collect_mxu_entries(
    root_path: Path, layout: SegmentedArchiveLayout
) -> list[tuple[Path, str]]:
    """按 MXU 顺序收集：根日志、配置、子目录日志、由新到旧的截图。"""

    debug_dir = _source_under(root_path, layout.debug_directory)
    subdirs = sorted(
        path
        for path in debug_dir.iterdir()
        if path.is_dir() and not path.is_symlink() and not path.is_junction()
    )
    entries = [
        *_collect_files(debug_dir, "", suffixes=layout.root_log_extensions),
        *_collect_files(
            _source_under(root_path, layout.configuration_directory),
            layout.configuration_directory,
            recursive=True,
        ),
    ]
    entries.extend(
        sorted(
            (
                entry
                for subdir in subdirs
                for entry in _collect_files(
                    subdir,
                    subdir.name,
                    suffixes=layout.nested_log_extensions,
                    recursive=True,
                )
            ),
            key=lambda entry: entry[1],
        )
    )
    for name in layout.image_directories:
        images = _collect_files(
            _source_under(debug_dir, name), name, suffixes=layout.image_extensions
        )
        entries.extend(
            sorted(images, key=lambda entry: entry[0].stat().st_mtime, reverse=True)
        )
    return entries


def _archive_member(name: str) -> str:
    """把收集到的归档名清洗成安全的 ZIP 成员名。

    文件名来自本机安装目录，但压缩包可能被解压到把反斜杠当路径分隔符的系统上，
    所以统一按 ``/`` 与 ``\\`` 切分后丢掉空段、``.`` 与 ``..``，再去掉盘符。
    清洗后为空的条目由调用方记为未写入。
    """

    parts: list[str] = []
    for part in _ARCHIVE_SEPARATORS.split(name):
        part = part.strip().replace("\x00", "")
        if not part or part in {".", ".."}:
            continue
        part = _DRIVE_PREFIX.sub("", part)
        if part:
            parts.append(part)
    return "/".join(parts)


def _deflate_size(path: Path) -> int:
    """估算文件压缩后的大小，只在快要超出单卷上限时用来确认。"""

    compressor = zlib.compressobj(zlib.Z_DEFAULT_COMPRESSION, zlib.DEFLATED, -15)
    total = 0
    with path.open("rb") as handle:
        while chunk := handle.read(1 << 20):
            total += len(compressor.compress(chunk))
    return total + len(compressor.flush())


def _write_volumes(
    out_dir: Path,
    dir_name: str,
    members: list[tuple[Path, str]],
    *,
    width: int,
) -> tuple[list[Path], int]:
    """按 MXU 两阶段容量判断换卷；单个超大文件独占一卷，不截断。

    卷先写 .tmp 再改名。文件读写失败计入不完整结果；导出文件的创建和收尾失败
    直接抛出，由调用方保留现场。上下文管理器负责关闭压缩流和文件。
    """

    max_volume_bytes = 24_500_000  # 与 MXU 的单卷上限一致。
    central_fixed_bytes = 46  # ZIP 中央目录每条记录，不含文件名。
    eocd_bytes = 22  # ZIP 结尾记录。
    local_header_overhead = 64  # local header + DEFLATE 帧头及余量，与 MXU 一致。
    # 文本先按四分之一体积估算，触线后再实测压缩大小。
    text_suffixes = {".log", ".json", ".txt", ".toml", ".yaml", ".yml", ".xml", ".csv"}
    volumes: list[Path] = []
    failed_files = 0
    index = 0
    while index < len(members):
        volume = out_dir / f"{dir_name}-part{len(volumes) + 1:0{width}d}.zip"
        temporary = volume.with_name(volume.name + ".tmp")
        try:
            with (
                temporary.open("wb") as handle,
                zipfile.ZipFile(
                    handle,
                    "w",
                    zipfile.ZIP_DEFLATED,
                    allowZip64=True,
                    strict_timestamps=False,
                ) as archive,
            ):
                written = 0
                central = eocd_bytes
                while index < len(members):
                    source, member = members[index]
                    member_bytes = len(member.encode("utf-8")) + central_fixed_bytes
                    before = len(archive.filelist)
                    try:
                        size = source.stat().st_size
                        estimated = (
                            size // 4
                            if source.suffix.lower() in text_suffixes
                            else size
                        )
                        remaining = max_volume_bytes - (written + central)
                        overhead = local_header_overhead + member_bytes
                        if (
                            written
                            and estimated + overhead > remaining
                            and _deflate_size(source) + overhead > remaining
                        ):
                            break
                        archive.write(source, member)
                    except OSError as error:
                        logger.warning(f"写入日志文件失败 {source}: {error}")
                        failed_files += 1
                    index += 1
                    written = handle.tell()
                    if len(archive.filelist) > before:
                        central += member_bytes
            if written:
                temporary.replace(volume)
                volumes.append(volume)
        finally:
            temporary.unlink(missing_ok=True)
    return volumes, failed_files


def _parse_export_timestamp(dir_name: str) -> str | None:
    """取名称末尾的 ASCII 时间戳；无时间戳的目录不参与保留策略。"""

    match = re.search(r"[0-9]{8}-[0-9]{6}\Z", dir_name)
    return match.group() if match else None


def export_failure_logs(
    exports_root: Path,
    root_path: Path,
    *,
    layout: SegmentedArchiveLayout,
    now: datetime | None = None,
) -> LogExport | None:
    """把当前失败现场导出一份 MXU 口径的日志包目录。

    Args:
        exports_root (Path): 保存日志包的根目录，不存在时创建。
        root_path (Path): MaaEnd 安装目录，读取 ``interface.json``、``debug/``、``config/``。
        now (datetime | None): 用于目录名与时间戳的时间，默认当前时间。

    Returns:
        LogExport | None: 导出结果；没有可导出的日志时返回 ``None``。

    Raises:
        OSError: 日志目录不存在、导出目录建不出来，或一个日志文件都没写成功。
    """

    entries = collect_mxu_entries(root_path, layout)
    if not entries:
        logger.warning(f"没有可导出的日志文件: {root_path}")
        return None
    failed_files = 0
    members: list[tuple[Path, str]] = []
    for source, archive_name in entries:
        member = _archive_member(archive_name)
        if not member:
            logger.warning(f"跳过无法归档的文件名: {archive_name}")
            failed_files += 1
            continue
        members.append((source, member))
    if not members:
        logger.warning(f"没有可归档的文件: {root_path}")
        return None

    project_name, project_version = read_project_info(
        root_path, layout.project_identity_file
    )
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    dir_name = (
        f"{project_name}-logs-{project_version}-{stamp}"
        if project_version
        else f"{project_name}-logs-{stamp}"
    )
    out_dir = exports_root / dir_name
    out_dir.mkdir(parents=True)
    # 卷数硬上界是条目数（每个文件独占一卷的退化情形），据此选零填充宽度。
    width = 3 if len(entries) >= 100 else 2
    volumes, write_failures = _write_volumes(out_dir, dir_name, members, width=width)
    failed_files += write_failures
    if not volumes:
        shutil.rmtree(out_dir, ignore_errors=True)
        # 一个文件都没写成功说明现场没存下来：报错让调用方保留现场、收尾再试。
        raise OSError(f"没有日志文件写入成功: {root_path}")

    export = LogExport(
        directory=out_dir,
        volumes=volumes,
        files=len(members) - write_failures,
        failed_files=failed_files,
        bytes=sum(volume.stat().st_size for volume in volumes),
    )
    logger.success(
        f"MaaEnd 日志导出完成: {out_dir}（{len(volumes)} 卷，{export.files} 个文件）"
    )
    return export


@dataclass
class LogBundleSelection:
    directories: list[str] = field(default_factory=list)
    needs_directory: bool = False
    incomplete_count: int = 0


@dataclass(frozen=True)
class MaaEndInstallation:
    root: Path
    existing_exports: tuple[Path, ...] = ()
    reuse_enabled: bool = True


@dataclass(frozen=True)
class MaaEndIssueReportRule:
    installation_path_field: str
    reuse_flag_field: str
    reuse_directory_field: str
    default_reuse_directory: str
    layout: SegmentedArchiveLayout

    def snapshot(self, script: ConfigEntry) -> dict[str, object]:
        """仅向打包线程传递安装和归档字段，不序列化账号或其他配置。"""
        result: dict[str, object] = {}
        for name, fields in (
            ("Info", (self.installation_path_field,)),
            ("Run", (self.reuse_flag_field, self.reuse_directory_field)),
        ):
            key = name.lower() if name.lower() in type(script).model_fields else name
            group = getattr(script, key, None)
            if isinstance(group, ConfigGroup):
                result[key] = group.model_dump(
                    mode="json",
                    include={*fields, *map(to_snake, fields)},
                    context={"audience": "persist"},
                )
        return result


def _config_value(data: Mapping[str, object], name: str) -> object:
    # 静态规则仍声明旧字段名。仅在新键缺席时兼容旧配置，保留显式关闭和清空。
    return data.get(to_snake(name), data.get(name))


def parse_segmented_issue_report_rule(
    rule: Mapping[str, object],
) -> MaaEndIssueReportRule:
    """解析分卷布局，读取现场日志前即可判断规则是否可用。"""
    field_name = rule.get("installationPathField")
    if field_name not in ("Path", "RootPath"):
        raise ValueError("MaaEnd 安装配置字段无效")
    declaration = _PackageArchiveLayout.model_validate(rule.get("segmentedArchive"))
    prefix = rule.get("archivePrefix")
    if not isinstance(prefix, str) or not (
        declaration.default_reuse_directory == prefix
        or declaration.default_reuse_directory.startswith(prefix + "-")
    ):
        raise ValueError("自动归档目录须位于专项自己的命名空间")
    return MaaEndIssueReportRule(
        installation_path_field=str(field_name),
        reuse_flag_field=declaration.reuse_flag_field,
        reuse_directory_field=declaration.reuse_directory_field,
        default_reuse_directory=declaration.default_reuse_directory,
        layout=declaration.file_layout(),
    )


def resolve_package_log_bundles(
    rule: MaaEndIssueReportRule,
    scripts: Iterable[Mapping[str, object]],
    *,
    diagnostic_root: Path,
    output_directory: Path | None = None,
) -> LogBundleSelection:
    """将安装包规则应用于宿主保留的 MaaEnd 配置。"""
    installations: list[MaaEndInstallation] = []
    skipped_installations = 0
    for script in scripts:
        info = _config_value(script, "Info")
        if not isinstance(info, Mapping):
            continue
        saved_installation = _config_value(info, rule.installation_path_field)
        if saved_installation is None or saved_installation == "":
            continue
        if (
            not isinstance(saved_installation, (str, Path))
            or not Path(saved_installation).is_absolute()
        ):
            skipped_installations += 1
            continue
        # 分卷规则接收宿主导出的字段，在读取现场日志前复核安装目录。
        root = _INSTALLATION_PATH.validate_python(saved_installation)
        if root is None:
            skipped_installations += 1
            continue
        run = _config_value(script, "Run")
        settings = run if isinstance(run, Mapping) else {}
        # 关闭自动归档不会删除旧包。保留目录用于辨别归属，复用权限另行判断。
        saved = _LOG_BUNDLE_PATH.validate_python(
            _config_value(settings, rule.reuse_directory_field)
        )
        installations.append(
            MaaEndInstallation(
                root,
                existing_exports=(
                    saved or diagnostic_root / rule.default_reuse_directory,
                ),
                reuse_enabled=_config_value(settings, rule.reuse_flag_field) is True,
            )
        )
    result = resolve_log_bundles(
        installations,
        layout=rule.layout,
        output_directory=output_directory,
    )
    result.incomplete_count += skipped_installations
    return result


def resolve_log_bundles(
    scripts: list[MaaEndInstallation],
    *,
    layout: SegmentedArchiveLayout,
    output_directory: Path | None = None,
) -> LogBundleSelection:
    """每个安装优先复用最近自动归档，缺失时按原 MXU 顺序导出当前现场。"""

    prefixes: dict[Path, str] = {}
    # 同一归档目录按物理安装合并。该安装至少有一个配置允许复用此目录时才能选包。
    archive_sources: dict[Path, dict[Path, bool]] = {}
    for script in scripts:
        root = script.root.resolve()
        if root not in prefixes:
            project, _ = read_project_info(root, layout.project_identity_file)
            prefixes[root] = f"{project}-logs-"
        for saved_root in script.existing_exports:
            sources = archive_sources.setdefault(saved_root.resolve(), {})
            sources[root] = sources.get(root, False) or script.reuse_enabled
    if not prefixes:
        raise ValueError("请先配置 MaaEnd 安装路径")

    candidates_by_root: dict[Path, list[Path]] = {root: [] for root in prefixes}
    for saved_root, sources in archive_sources.items():
        if not any(sources.values()) or not saved_root.is_dir():
            continue
        for directory in saved_root.iterdir():
            # MXU 目录名没有安装标识。即使只有一个安装仍允许复用，也要排除历史来源歧义。
            owners = [
                root for root in sources if directory.name.startswith(prefixes[root])
            ]
            if len(owners) != 1 or not sources[owners[0]]:
                continue
            if (
                directory.is_dir()
                and not directory.is_symlink()
                and not directory.is_junction()
                and _parse_export_timestamp(directory.name) is not None
                and any(directory.glob(f"{directory.name}-part*.zip"))
            ):
                candidates_by_root[owners[0]].append(directory)

    result = LogBundleSelection()
    for root_path, candidates in candidates_by_root.items():
        if candidates:
            latest = max(
                candidates,
                key=lambda directory: _parse_export_timestamp(directory.name),
            )
            result.directories.append(str(latest))
        elif output_directory is None:
            result.needs_directory = True
        else:
            # 各安装分开保存，避免相同项目版本在同一秒导出时互相覆盖。
            install_key = hashlib.sha256(str(root_path).encode()).hexdigest()[:12]
            export = export_failure_logs(
                output_directory / install_key, root_path, layout=layout
            )
            if export is None:
                raise ValueError(f"没有可导出的 MaaEnd 日志: {root_path}")
            result.directories.append(str(export.directory))
            result.incomplete_count += export.failed_files
    return result
