"""Stage 1 静态零执行：打包元数据、包布局、静态资源与依赖约束检查（BASE-S01..S03）。"""

from __future__ import annotations

import base64
import csv
import hashlib
import importlib.metadata as importlib_metadata
import io
import json
import lzma
import platform
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import tomllib
import zipfile
import zlib
from collections.abc import Sequence
from dataclasses import dataclass, field
from email.parser import BytesParser
from pathlib import Path, PurePosixPath
from typing import Literal

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.tags import Tag, parse_tag, sys_tags
from packaging.utils import (
    InvalidWheelFilename,
    canonicalize_name,
    parse_wheel_filename,
)
from packaging.version import InvalidVersion, Version

from app.plugin.types import PLUGIN_ID_PATTERN

from .models import ArtifactProvenance, Finding, Severity
from .sdk_manifest import SdkManifest, actual_core_version

RESERVED_PLUGIN_IDS: frozenset[str] = frozenset(
    {
        "auto_mas_core",
        "registry",
        "issue-report-rules",
        "issue-report-bundles",
        "list",
        "options",
        "installation",
    }
)

_README_I18N_RE = re.compile(r"^\s*<!--\s*auto-mas:i18n\s+(.*?)\s*-->", re.DOTALL)
_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_APNG_CHUNKS = {b"acTL", b"fcTL", b"fdAT"}
_MAX_ICON_RAW_BYTES = 256 * 1024
_MAX_ICON_DIM = 1024
_SCANNED_SUFFIXES = {".py", ".json", ".js", ".css", ".html", ".png"}


@dataclass
class ExtractedArtifact:
    """不执行任何代码提取出的插件源码/wheel 静态视图。"""

    path: Path
    prefix: str
    meta_location: str
    provenance: ArtifactProvenance
    is_library: bool
    plugin_id: str | None
    package_name: str | None
    version: str | None
    keywords: list[str]
    dependencies: list[str]
    readme_text: str | None
    files: dict[str, bytes]
    roots: set[str]
    findings: list[Finding]
    requires_python: str | None = None
    wheel_tags: list[str] = field(default_factory=list)


def _parse_png_icon(data: bytes) -> str | None:
    """纯字节解析 PNG 静态约束，不依赖外部解码器。返回错误原因或 None。"""
    if len(data) > _MAX_ICON_RAW_BYTES:
        return f"图标体积 {len(data)} B 超过上限 {_MAX_ICON_RAW_BYTES} B"
    if not data.startswith(_PNG_SIG) or len(data) < 24:
        return "图标不是合法 PNG 文件"
    pos = 8
    width = height = 0
    while pos + 8 <= len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        chunk_type = data[pos + 4 : pos + 8]
        chunk_end = pos + 12 + length
        if chunk_end > len(data):
            return "PNG 数据块损坏"
        if chunk_type in _APNG_CHUNKS:
            return f"检测到动态 APNG 块 {chunk_type.decode('ascii', 'ignore')}，禁止动态图标"
        if chunk_type == b"IHDR" and length >= 8:
            width, height = struct.unpack(">II", data[pos + 8 : pos + 16])
        pos = chunk_end
        if chunk_type == b"IEND":
            break
    if width <= 0 or height <= 0 or width > _MAX_ICON_DIM or height > _MAX_ICON_DIM:
        return f"图标尺寸 {width}x{height} 超出上限 {_MAX_ICON_DIM}x{_MAX_ICON_DIM}"
    return None


def _check_readme_i18n(
    readme_text: str | None,
    location: str,
    *,
    plugin_id: str | None,
    release_mode: bool,
) -> list[Finding]:
    severity: Severity = "ERROR" if release_mode else "WARN"
    if not readme_text:
        return [
            Finding(
                "BASE-S02",
                "PACKAGING_METADATA_VIOLATION",
                location,
                1,
                "缺少 README.md 或市场多语言自述头",
                "在 README.md 文件开头声明 <!-- auto-mas:i18n {...} --> 并包含 display_name_i18n/description_i18n/tags_i18n",
                severity=severity,
                plugin_id=plugin_id,
            )
        ]
    match = _README_I18N_RE.match(readme_text)
    if not match:
        return [
            Finding(
                "BASE-S02",
                "PACKAGING_METADATA_VIOLATION",
                location,
                1,
                "README.md 开头缺少 auto-mas:i18n 元数据注释块",
                "在 README.md 文件首部放置 <!-- auto-mas:i18n {...} -->（前面不可有标题或正文）",
                severity=severity,
                plugin_id=plugin_id,
            )
        ]
    try:
        payload = json.loads(match.group(1))
    except ValueError as exc:
        return [
            Finding(
                "BASE-S02",
                "PACKAGING_METADATA_VIOLATION",
                location,
                1,
                f"README.md auto-mas:i18n JSON 无效：{exc}",
                "提供合法 JSON 并包含非空 display_name_i18n、description_i18n、tags_i18n",
                severity=severity,
                plugin_id=plugin_id,
            )
        ]
    missing = [
        key
        for key in ("display_name_i18n", "description_i18n", "tags_i18n")
        if not isinstance(payload, dict)
        or not isinstance(payload.get(key), dict)
        or not payload.get(key)
    ]
    if missing:
        return [
            Finding(
                "BASE-S02",
                "PACKAGING_METADATA_VIOLATION",
                location,
                1,
                f"README.md auto-mas:i18n 缺少必填非空字段：{', '.join(missing)}",
                "同时提供非空的 display_name_i18n、description_i18n、tags_i18n 映射",
                severity=severity,
                plugin_id=plugin_id,
            )
        ]
    return []


def _validate_metadata_and_layout(
    *,
    keywords: list[str],
    files: dict[str, bytes],
    location: str,
    prefix: str,
) -> tuple[bool, str | None, set[str], str | None, list[Finding]]:
    """校验插件 keywords、唯一顶层包与静态 PNG 图标，供源码/wheel/已解包发行物共用。"""
    findings: list[Finding] = []
    is_library = "auto-mas-library" in keywords and "auto-mas-plugin" not in keywords
    plugin_id = None
    roots = {n.split("/")[0] for n in files}
    import_name = next(iter(roots)) if len(roots) == 1 else None

    if not is_library:
        ids = [
            k.removeprefix("auto-mas-id:")
            for k in keywords
            if k.startswith("auto-mas-id:")
        ]
        plugin_id = ids[0] if len(ids) == 1 else None
        if "auto-mas-plugin" not in keywords:
            findings.append(
                Finding(
                    "BASE-S01",
                    "PACKAGING_METADATA_VIOLATION",
                    location,
                    1,
                    "keywords 缺少 auto-mas-plugin 标记",
                    "在 keywords 中声明 auto-mas-plugin 和唯一的 auto-mas-id:<id>",
                    severity="BLOCKER",
                    plugin_id=plugin_id,
                )
            )
        if len(ids) != 1 or not PLUGIN_ID_PATTERN.fullmatch(ids[0]):
            findings.append(
                Finding(
                    "BASE-S01",
                    "PACKAGING_METADATA_VIOLATION",
                    location,
                    1,
                    f"插件 ID 缺失、重复或格式非法（检测到 {ids!r}）",
                    "声明恰好一个合法的 auto-mas-id:<id>（不含路径/空白/非法字符）",
                    severity="BLOCKER",
                    actual=str(ids),
                    plugin_id=plugin_id,
                )
            )
        elif ids[0] in RESERVED_PLUGIN_IDS:
            findings.append(
                Finding(
                    "BASE-S01",
                    "PACKAGING_METADATA_VIOLATION",
                    location,
                    1,
                    f"插件 ID `{ids[0]}` 命中宿主保留命名空间",
                    f"避开宿主保留名：{', '.join(sorted(RESERVED_PLUGIN_IDS))}",
                    severity="BLOCKER",
                    actual=ids[0],
                    plugin_id=ids[0],
                )
            )

    if len(roots) != 1 or f"{import_name}/__init__.py" not in files:
        findings.append(
            Finding(
                "BASE-S02",
                "PACKAGING_METADATA_VIOLATION",
                location,
                1,
                f"无法确定唯一普通 Python 顶层包（检测到顶层项：{sorted(roots)}）",
                "顶层恰好发布一个含 __init__.py 的普通包，禁止多顶层包、散落 .py 或 namespace package",
                severity="BLOCKER",
                actual=str(sorted(roots)),
                plugin_id=plugin_id,
            )
        )
    elif import_name is not None:
        icon_key = f"{import_name}/auto_mas_icon.png"
        if icon_key in files:
            icon_error = _parse_png_icon(files[icon_key])
            if icon_error:
                findings.append(
                    Finding(
                        "BASE-S02",
                        "PACKAGING_METADATA_VIOLATION",
                        prefix + icon_key,
                        1,
                        icon_error,
                        "提供包根静态 PNG 图标（禁 APNG，原图 ≤ 256 KB 且 ≤ 1024 px）",
                        severity="ERROR",
                        plugin_id=plugin_id,
                    )
                )

    return is_library, plugin_id, roots, import_name, findings


def _wheel_members(
    wheel: zipfile.ZipFile,
) -> tuple[str, dict[str, zipfile.ZipInfo]]:
    members: dict[str, zipfile.ZipInfo] = {}
    seen: set[str] = set()
    metadata_dirs: set[str] = set()
    for member in wheel.infolist():
        name = member.orig_filename
        parts = name.removesuffix("/").split("/")
        if (
            any(not part or part.rstrip(" .") != part for part in parts)
            or any(char in name for char in ("\\", ":", "\0"))
            or stat.S_ISLNK(member.external_attr >> 16)
        ):
            raise ValueError(f"wheel 包含非法归档路径：{name!r}")
        key = "/".join(parts).casefold()
        if key in seen:
            raise ValueError(f"wheel 包含重复归档路径：{name!r}")
        seen.add(key)
        for index, part in enumerate(parts):
            if part.casefold().endswith(".dist-info"):
                if index or (len(parts) == 1 and not member.is_dir()):
                    raise ValueError(f"wheel 包含非法 .dist-info 路径：{name!r}")
                metadata_dirs.add(part)
        members[name] = member
    if len(metadata_dirs) != 1:
        raise ValueError("wheel 必须恰有一个顶层 .dist-info 目录")
    return metadata_dirs.pop(), members


def _wheel_install_path(name: str, metadata_dir: str, data_dir: str) -> str | None:
    parts = name.removesuffix("/").split("/")
    if parts[0] == metadata_dir:
        return name.removesuffix("/")
    if parts[0].casefold().endswith(".data"):
        # 合规候选只允许将顶层 .data 目录展开到 Python 安装根，其他安装方案在包边界之外。
        if (
            parts[0] != data_dir
            or metadata_dir != data_dir.removesuffix(".data") + ".dist-info"
            or (len(parts) > 1 and parts[1] not in {"purelib", "platlib"})
            or (len(parts) < 3 and not name.endswith("/"))
        ):
            raise ValueError(f"wheel 包含非法 .data 安装路径：{name!r}")
        parts = parts[2:]
    return "/".join(parts) or None


_RECORD_HASH_ALGORITHMS = frozenset(
    {
        "sha256",
        "sha384",
        "sha512",
        "sha3_256",
        "sha3_384",
        "sha3_512",
        "blake2b",
        "blake2s",
    }
)


def _parse_record_hash(expected_digest: str, name: str) -> str:
    algo, sep, encoded = expected_digest.partition("=")
    if (
        not sep
        or algo not in _RECORD_HASH_ALGORITHMS
        or not encoded
        or encoded.endswith("=")
    ):
        raise ValueError(f"RECORD 的哈希算法或格式无效：{name!r}")
    return algo


def _format_record_hash(algo: str, digest: bytes) -> str:
    return f"{algo}=" + base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def _sha256_record_value(digest: bytes) -> str:
    return _format_record_hash("sha256", digest)


def _read_wheel_contents(
    wheel: zipfile.ZipFile,
    metadata_dir: str,
    members: dict[str, zipfile.ZipInfo],
    data_dir: str,
) -> tuple[dict[str, bytes], dict[str, bytes]]:
    record = f"{metadata_dir}/RECORD"
    headers = {f"{metadata_dir}/{name}" for name in ("METADATA", "WHEEL")}
    if not {record, *headers} <= members.keys():
        raise ValueError("wheel 的 .dist-info 必须包含 METADATA、WHEEL 和 RECORD")
    signatures = {f"{record}.jws", f"{record}.p7s"}
    expected = {
        name for name, entry in members.items() if not entry.is_dir()
    } - signatures
    record_data = wheel.read(record)
    if len(record_data) != members[record].file_size:
        raise ValueError("wheel 归档中的 RECORD 大小不符")
    rows: dict[str, tuple[str, str]] = {}
    try:
        reader = csv.reader(
            io.StringIO(record_data.decode("utf-8"), newline=""), strict=True
        )
        for row in reader:
            if len(row) != 3 or row[0] in rows or row[0] not in expected:
                raise ValueError(f"RECORD 行非法、重复或没有对应归档文件：{row!r}")
            name, digest, size = row
            rows[name] = digest, size
    except (csv.Error, UnicodeDecodeError) as exc:
        raise ValueError(f"RECORD 不是合法的 UTF-8 CSV：{exc}") from exc
    missing = expected - rows.keys()
    if missing:
        raise ValueError(f"RECORD 缺少归档文件：{min(missing)!r}")
    if rows.get(record) != ("", ""):
        raise ValueError("RECORD 自身的哈希和大小必须为空")

    files: dict[str, bytes] = {}
    metadata: dict[str, bytes] = {}
    installed_entries: set[str] = set()
    installed_files: set[str] = set()
    installed_dirs: set[str] = set()
    for name, member in members.items():
        path = _wheel_install_path(name, metadata_dir, data_dir)
        if path:
            key = path.casefold()
            parents = {parent.as_posix() for parent in PurePosixPath(key).parents}
            if (
                key in installed_entries
                or parents & installed_files
                or (not member.is_dir() and key in installed_dirs)
            ):
                raise ValueError(f"wheel 安装路径冲突：{name!r} 映射到 {path!r}")
            installed_entries.add(key)
            installed_dirs.update(parents)
            if not member.is_dir():
                installed_files.add(key)

        if name == record:  # 已读完整 RECORD 并校验 ZIP CRC。
            continue
        package_file = (
            path and not member.is_dir() and not name.startswith(metadata_dir + "/")
        )
        keep = name in headers or (
            package_file and PurePosixPath(path).suffix in _SCANNED_SUFFIXES
        )
        hash_algo: str | None = None
        if name in rows:
            hash_algo = _parse_record_hash(rows[name][0], name)
        with wheel.open(member) as stream:
            if keep:
                data = stream.read()
                digest = (
                    hashlib.new(hash_algo, data).digest()
                    if hash_algo is not None
                    else b""
                )
            elif hash_algo is not None:
                data = b""
                digest = hashlib.file_digest(stream, hash_algo).digest()
            else:
                data = b""
                digest = b""
                while stream.read(65536):
                    pass
            size = stream.tell()
        if size != member.file_size or (member.is_dir() and size != 0):
            raise ValueError(f"wheel 归档成员大小不符：{name!r}")
        if name in rows and hash_algo is not None:
            expected_digest, expected_size = rows[name]
            if expected_digest != _format_record_hash(hash_algo, digest):
                raise ValueError(f"RECORD 的 {hash_algo} 无效或不匹配：{name!r}")
            if not re.fullmatch(r"[0-9]+", expected_size) or expected_size.lstrip(
                "0"
            ) != str(size).lstrip("0"):
                raise ValueError(f"RECORD 的文件大小无效或不匹配：{name!r}")
        if path and package_file:
            files[path] = data
        elif name in headers:
            metadata[name] = data
    return files, metadata


def extract_artifact(
    project: Path,
    *,
    trust_level: str = "dev_local_untrusted",
    release_mode: bool = False,
) -> ExtractedArtifact:
    """只读解包源码目录或 .whl 发行物，零代码执行。"""
    findings: list[Finding] = []
    location = str(project)
    files: dict[str, bytes] = {}
    keywords: list[str] = []
    dependencies: list[str] = []
    package_name: str | None = None
    version: str | None = None
    requires_python: str | None = None
    wheel_tags: list[str] = []
    readme_text: str | None = None
    wheel_sha256: str | None = None
    kind = "local_wheel"
    prefix = ""

    try:
        if project.is_dir():
            kind = "local_source"
            meta = project / "pyproject.toml"
            location = meta.as_posix()
            raw_toml = tomllib.loads(meta.read_text(encoding="utf-8"))
            cfg = raw_toml.get("project")
            if not isinstance(cfg, dict):
                raise TypeError("pyproject.toml 中的 [project] 必须是表（table）")
            package_name = str(cfg.get("name") or "").strip() or None
            version = str(cfg.get("version") or "").strip() or None
            raw_req_py = cfg.get("requires-python")
            if isinstance(raw_req_py, str) and raw_req_py.strip():
                requires_python = raw_req_py.strip()
            raw_kw = cfg.get("keywords", [])
            if not isinstance(raw_kw, list) or not all(
                isinstance(k, str) for k in raw_kw
            ):
                findings.append(
                    Finding(
                        "BASE-S01",
                        "PACKAGING_METADATA_VIOLATION",
                        location,
                        1,
                        "pyproject.toml [project].keywords 类型错误",
                        "使用字符串列表声明 keywords",
                        severity="BLOCKER",
                    )
                )
            else:
                keywords = list(raw_kw)
            raw_deps = cfg.get("dependencies", [])
            if not isinstance(raw_deps, list) or not all(
                isinstance(d, str) for d in raw_deps
            ):
                findings.append(
                    Finding(
                        "BASE-S03",
                        "PACKAGING_METADATA_VIOLATION",
                        location,
                        1,
                        "pyproject.toml [project].dependencies 类型错误",
                        "使用 PEP 508 依赖字符串列表",
                        severity="BLOCKER",
                    )
                )
            else:
                dependencies = list(raw_deps)
            readme_file = project / "README.md"
            if readme_file.is_file():
                readme_text = readme_file.read_text(encoding="utf-8", errors="replace")
            src = project / "src"
            if not src.is_dir():
                findings.append(
                    Finding(
                        "BASE-S02",
                        "PACKAGING_METADATA_VIOLATION",
                        location,
                        1,
                        "缺少 src/ 源码目录",
                        "采用 src/<import_name>/__init__.py 布局且仅含单一顶层包",
                        severity="BLOCKER",
                    )
                )
            else:
                src_resolved = src.resolve()
                for file in sorted(src.rglob("*")):
                    if "__pycache__" in file.parts:
                        continue
                    if file.is_symlink() or file.is_junction():
                        findings.append(
                            Finding(
                                "BASE-S02",
                                "PACKAGING_METADATA_VIOLATION",
                                file.as_posix(),
                                1,
                                "源码目录内禁止使用符号链接或目录联接",
                                "所有发布所需文件必须为包内普通文件",
                                severity="BLOCKER",
                            )
                        )
                        continue
                    if not file.is_file():
                        continue
                    if not file.resolve().is_relative_to(src_resolved):
                        findings.append(
                            Finding(
                                "BASE-S02",
                                "PACKAGING_METADATA_VIOLATION",
                                file.as_posix(),
                                1,
                                "资源指向源码根之外",
                                "发布所需文件须位于插件包内",
                                severity="BLOCKER",
                            )
                        )
                        continue
                    rel = file.relative_to(src).as_posix()
                    if file.suffix.lower() in _SCANNED_SUFFIXES:
                        files[rel] = file.read_bytes()
                    else:
                        files[rel] = b""
                prefix = src.as_posix() + "/"
        else:
            raw_bytes = project.read_bytes()
            wheel_sha256 = hashlib.sha256(raw_bytes).hexdigest()
            with zipfile.ZipFile(io.BytesIO(raw_bytes)) as wheel:
                metadata_dir, members = _wheel_members(wheel)
                meta_name = f"{metadata_dir}/METADATA"
                location = f"{project.as_posix()}!/{meta_name}"
                data_dir = "-".join(project.name.split("-", 2)[:2]) + ".data"
                files, metadata = _read_wheel_contents(
                    wheel, metadata_dir, members, data_dir
                )
                msg = BytesParser().parsebytes(metadata[meta_name])
                package_name = str(msg.get("Name") or "").strip() or None
                version = str(msg.get("Version") or "").strip() or None
                if (
                    msg.defects
                    or len(msg.get_all("Name", [])) != 1
                    or len(msg.get_all("Version", [])) != 1
                ):
                    raise ValueError("METADATA 必须各声明一次 Name 和 Version")
                raw_req_py = str(msg.get("Requires-Python") or "").strip()
                if raw_req_py:
                    requires_python = raw_req_py
                wheel_msg = BytesParser().parsebytes(metadata[f"{metadata_dir}/WHEEL"])
                if wheel_msg.defects:
                    raise ValueError("WHEEL 元数据格式非法")
                wheel_tags = [
                    str(t).strip()
                    for t in (wheel_msg.get_all("Tag", []) or [])
                    if str(t).strip()
                ]
                raw_kw_str = msg.get("Keywords", "") or ""
                keywords = [k for k in re.split(r"[\s,]+", raw_kw_str) if k]
                dependencies = list(msg.get_all("Requires-Dist", []) or [])
                raw_payload = msg.get_payload(decode=True)
                if isinstance(raw_payload, bytes):
                    readme_text = raw_payload.decode("utf-8", errors="replace")
                elif isinstance(raw_payload, str):
                    readme_text = raw_payload
            prefix = project.as_posix() + "!/"
    except (
        KeyError,
        TypeError,
        OSError,
        ValueError,
        zipfile.BadZipFile,
        RuntimeError,
        struct.error,
        lzma.LZMAError,
        zlib.error,
        EOFError,
    ) as exc:
        io_failure = (
            wheel_sha256 is None
            and isinstance(exc, OSError)
            and not isinstance(exc, FileNotFoundError)
        )
        findings.append(
            Finding(
                "BASE-S01",
                "TOOL_ERROR" if io_failure else "PACKAGING_METADATA_VIOLATION",
                location,
                1,
                f"读取工程元数据失败（{type(exc).__name__}: {exc}）",
                "提供可读取的 pyproject.toml [project] 或完整 .whl 发行物",
                severity="BLOCKER",
                owner="environment" if io_failure else "plugin",
            )
        )
        return ExtractedArtifact(
            path=project,
            prefix=prefix,
            meta_location=location,
            provenance=ArtifactProvenance(
                path=project.as_posix(),
                kind=kind,
                wheel_sha256=wheel_sha256,
                trust_level="pr_ci_advisory"
                if trust_level == "pr_ci_advisory"
                else "dev_local_untrusted",
            ),
            is_library=False,
            plugin_id=None,
            package_name=None,
            version=None,
            keywords=[],
            dependencies=[],
            readme_text=None,
            files={},
            roots=set(),
            findings=findings,
        )

    is_library, plugin_id, roots, import_name, layout_findings = (
        _validate_metadata_and_layout(
            keywords=keywords,
            files=files,
            location=location,
            prefix=prefix,
        )
    )
    findings.extend(layout_findings)

    if not is_library:
        readme_loc = (
            (project / "README.md").as_posix() if project.is_dir() else location
        )
        findings.extend(
            _check_readme_i18n(
                readme_text,
                readme_loc,
                plugin_id=plugin_id,
                release_mode=release_mode,
            )
        )

    provenance = ArtifactProvenance(
        path=project.as_posix(),
        kind="local_source" if kind == "local_source" else "local_wheel",
        plugin_id=plugin_id,
        package_name=package_name,
        version=version,
        import_name=import_name,
        wheel_sha256=wheel_sha256,
        trust_level="pr_ci_advisory"
        if trust_level == "pr_ci_advisory"
        else "dev_local_untrusted",
    )

    return ExtractedArtifact(
        path=project,
        prefix=prefix,
        meta_location=location,
        provenance=provenance,
        is_library=is_library,
        plugin_id=plugin_id,
        package_name=package_name,
        version=version,
        keywords=keywords,
        dependencies=dependencies,
        readme_text=readme_text,
        files=files,
        roots=roots,
        findings=findings,
        requires_python=requires_python,
        wheel_tags=wheel_tags,
    )


def extract_installed_distribution(
    dist: importlib_metadata.Distribution,
    site_root: Path,
    *,
    trust_level: str = "pr_ci_advisory",
    release_mode: bool = False,
) -> ExtractedArtifact:
    """只读提取隔离目录中已解包发行包的静态视图，供市场装包门禁零执行校验。"""
    findings: list[Finding] = []
    meta = dist.metadata
    package_name = str(meta.get("Name") or "").strip() or None
    version = str(meta.get("Version") or "").strip() or None
    requires_python = str(meta.get("Requires-Python") or "").strip() or None
    raw_kw_str = str(meta.get("Keywords") or "")
    keywords = [k for k in re.split(r"[\s,]+", raw_kw_str) if k]
    dependencies = list(dist.requires or [])
    wheel_tags: list[str] = []
    readme_text: str | None = None
    raw_payload = (
        meta.get_payload(decode=True) if hasattr(meta, "get_payload") else None
    )
    if isinstance(raw_payload, bytes):
        readme_text = raw_payload.decode("utf-8", errors="replace")
    elif isinstance(raw_payload, str):
        readme_text = raw_payload

    dist_path = getattr(dist, "_path", None)
    location = (
        f"{Path(dist_path).as_posix()}/METADATA"
        if dist_path is not None
        else f"{site_root.as_posix()}/{package_name or 'unknown'}/METADATA"
    )
    if dist_path is not None:
        wheel_meta = Path(dist_path) / "WHEEL"
        if wheel_meta.is_file():
            wmsg = BytesParser().parsebytes(wheel_meta.read_bytes())
            wheel_tags = [
                str(t).strip()
                for t in (wmsg.get_all("Tag", []) or [])
                if str(t).strip()
            ]

    files: dict[str, bytes] = {}
    site_resolved = site_root.resolve()
    for item in dist.files or []:
        rel = str(item).replace("\\", "/")
        if rel.endswith("/") or ".dist-info/" in rel or ".data/" in rel:
            continue
        file_path = Path(str(dist.locate_file(item))).resolve()
        if not file_path.is_file() or not file_path.is_relative_to(site_resolved):
            continue
        if rel.endswith((".py", ".json", ".js", ".css", ".html", ".png")):
            files[rel] = file_path.read_bytes()
        else:
            files[rel] = b""

    prefix = site_resolved.as_posix() + "/"
    is_library, plugin_id, roots, import_name, layout_findings = (
        _validate_metadata_and_layout(
            keywords=keywords,
            files=files,
            location=location,
            prefix=prefix,
        )
    )
    findings.extend(layout_findings)

    provenance = ArtifactProvenance(
        path=site_resolved.as_posix(),
        kind="installed_wheel",
        plugin_id=plugin_id,
        package_name=package_name,
        version=version,
        import_name=import_name,
        wheel_sha256=None,
        trust_level="pr_ci_advisory"
        if trust_level == "pr_ci_advisory"
        else "dev_local_untrusted",
    )
    return ExtractedArtifact(
        path=site_resolved,
        prefix=prefix,
        meta_location=location,
        provenance=provenance,
        is_library=is_library,
        plugin_id=plugin_id,
        package_name=package_name,
        version=version,
        keywords=keywords,
        dependencies=dependencies,
        readme_text=readme_text,
        files=files,
        roots=roots,
        findings=findings,
        requires_python=requires_python,
        wheel_tags=wheel_tags,
    )


def select_platform_wheels(
    paths: Sequence[Path],
    *,
    target_python_version: str | None = None,
    skip_reasons: dict[Path, str] | None = None,
) -> tuple[list[Path], list[str]]:
    """从混合多平台 .whl 候选列表中为当前宿主平台筛选匹配的最佳 wheel。

    规则：
    - 非 .whl 路径和文件名不符合 PEP 427 的 .whl 原样保留；
    - 同一 ``(canonical_name, version)`` 组内仅 1 个 wheel 时原样保留（绝不静默丢弃单个不兼容包）；
    - 同一 ``(canonical_name, version)`` 组内有多个平台变体且目标 Python 主次版本与当前解释器一致时，
      按 ``packaging.tags.sys_tags()`` 优先级选取匹配本平台的最佳 wheel，跳过其他平台变体；
      若本平台 0 个匹配，则保留按文件名排序的首个 wheel 以继续触发 ``WHEEL_TAG_INCOMPATIBLE`` 硬拦截。
    """
    host_py = target_python_version or platform.python_version()
    same_py_minor = ".".join(host_py.split(".")[:2]) == ".".join(
        platform.python_version().split(".")[:2]
    )
    if not same_py_minor:
        return list(paths), []

    chosen: dict[int, Path] = {}
    groups: dict[tuple[str, Version], list[tuple[int, Path, frozenset[Tag]]]] = {}
    for idx, path in enumerate(paths):
        if path.suffix.lower() != ".whl":
            chosen[idx] = path
            continue
        try:
            dist_name, dist_ver, _, fname_tags = parse_wheel_filename(path.name)
        except InvalidWheelFilename:
            chosen[idx] = path
            continue
        key = (canonicalize_name(dist_name), dist_ver)
        groups.setdefault(key, []).append((idx, path, frozenset(fname_tags)))

    tag_rank = {tag: rank for rank, tag in enumerate(sys_tags())}
    skipped: list[str] = []
    for items in groups.values():
        if len(items) == 1:
            idx, path, _ = items[0]
            chosen[idx] = path
            continue
        compatible: list[tuple[int, str, int, Path]] = []
        for idx, path, tags in items:
            matched_ranks = [tag_rank[t] for t in tags if t in tag_rank]
            if matched_ranks:
                compatible.append((min(matched_ranks), path.name, idx, path))
        if compatible:
            best_rank = min(item[0] for item in compatible)
            # 若同一平台最高优先级存在多份并列构建（例如 build 1 与 build 2），全部保留交由批次重名检查报错，不静默择一。
            winner_indices = {
                idx for rank, _, idx, _ in compatible if rank == best_rank
            }
            for idx, path, tags in items:
                if idx in winner_indices:
                    chosen[idx] = path
                else:
                    skipped.append(path.name)
                    if skip_reasons is not None:
                        skip_reasons[path] = (
                            "已选用更优先的兼容标签"
                            if any(t in tag_rank for t in tags)
                            else "文件名标签与当前平台不兼容"
                        )
        else:
            ordered = sorted(items, key=lambda item: item[1].name)
            first_idx, first_path, _ = ordered[0]
            chosen[first_idx] = first_path
            for _, path, _ in ordered[1:]:
                skipped.append(path.name)
                if skip_reasons is not None:
                    skip_reasons[path] = "本组无兼容变体，已保留首个 wheel 报告不兼容"

    return [chosen[i] for i in sorted(chosen)], skipped


def _check_python_and_wheel_compat(
    artifact: ExtractedArtifact,
    *,
    target_python_version: str | None = None,
) -> list[Finding]:
    """静态校验 Requires-Python 与 .whl 平台/ABI 标签是否兼容目标宿主。"""
    findings: list[Finding] = []
    host_py = target_python_version or platform.python_version()
    if artifact.requires_python:
        try:
            spec = SpecifierSet(artifact.requires_python)
        except InvalidSpecifier as exc:
            findings.append(
                Finding(
                    "BASE-S03",
                    "PACKAGING_METADATA_VIOLATION",
                    artifact.meta_location,
                    1,
                    f"Requires-Python 约束语法无效 `{artifact.requires_python}`：{exc}",
                    "使用合法 PEP 440 版本区间声明 Requires-Python",
                    severity="BLOCKER",
                    actual=artifact.requires_python,
                    plugin_id=artifact.plugin_id,
                )
            )
        else:
            try:
                target_ver = Version(host_py)
            except InvalidVersion:
                target_ver = None
            if target_ver is not None and not spec.contains(
                target_ver, prereleases=True
            ):
                findings.append(
                    Finding(
                        "BASE-S03",
                        "WHEEL_PYTHON_INCOMPATIBLE",
                        artifact.meta_location,
                        1,
                        f"Requires-Python `{artifact.requires_python}` 不兼容目标宿主 Python {host_py}",
                        f"将 requires-python 调整为覆盖目标宿主 Python {host_py}",
                        severity="BLOCKER",
                        actual=f"requires-python={artifact.requires_python}, host={host_py}",
                        plugin_id=artifact.plugin_id,
                        symbol="requires-python",
                    )
                )

    is_wheel_file = artifact.path.is_file() and artifact.path.suffix.lower() == ".whl"
    if is_wheel_file or artifact.wheel_tags:
        candidate_tags: set[Tag] = set()
        if is_wheel_file:
            try:
                name, version, _, fname_tags = parse_wheel_filename(artifact.path.name)
            except InvalidWheelFilename as exc:
                findings.append(
                    Finding(
                        "BASE-S02",
                        "PACKAGING_METADATA_VIOLATION",
                        artifact.meta_location,
                        1,
                        f"wheel 文件名不符合 PEP 427 规范 `{artifact.path.name}`：{exc}",
                        "使用标准 PEP 427 命名与有效兼容性标签构建 wheel",
                        severity="BLOCKER",
                        actual=artifact.path.name,
                        plugin_id=artifact.plugin_id,
                    )
                )
                return findings
            try:
                metadata_version = Version(artifact.version or "")
            except InvalidVersion:
                metadata_version = None
            if (
                name != canonicalize_name(artifact.package_name or "")
                or version != metadata_version
            ):
                findings.append(
                    Finding(
                        "BASE-S02",
                        "WHEEL_IDENTITY_MISMATCH",
                        artifact.meta_location,
                        1,
                        "wheel 文件名与 METADATA 的 Name / Version 不一致",
                        "使用相同的发行名与版本构建文件名和元数据",
                        severity="BLOCKER",
                        actual=f"{artifact.path.name}: {artifact.package_name} {artifact.version}",
                        plugin_id=artifact.plugin_id,
                    )
                )
        for raw_tag in artifact.wheel_tags:
            try:
                candidate_tags.update(parse_tag(raw_tag))
            except ValueError:
                findings.append(
                    Finding(
                        "BASE-S02",
                        "PACKAGING_METADATA_VIOLATION",
                        artifact.meta_location,
                        1,
                        f"WHEEL 元数据包含非法 Tag `{raw_tag}`",
                        "提供合法的 PEP 425 wheel Tag",
                        severity="BLOCKER",
                        actual=raw_tag,
                        plugin_id=artifact.plugin_id,
                    )
                )
        if is_wheel_file:
            if fname_tags != candidate_tags:
                findings.append(
                    Finding(
                        "BASE-S02",
                        "WHEEL_TAG_MISMATCH",
                        artifact.meta_location,
                        1,
                        "wheel 文件名标签与 WHEEL/Tag 不一致",
                        "文件名与 WHEEL 必须声明相同的兼容标签",
                        severity="BLOCKER",
                        actual=f"{artifact.path.name}: {artifact.wheel_tags}",
                        plugin_id=artifact.plugin_id,
                    )
                )
            candidate_tags = set(fname_tags)
        # 仅在目标 Python 与当前解释器主次版本一致时用当前 sys_tags 做精确平台标签比对
        same_py_minor = ".".join(host_py.split(".")[:2]) == ".".join(
            platform.python_version().split(".")[:2]
        )
        if candidate_tags and same_py_minor:
            supported = set(sys_tags())
            if not (candidate_tags & supported):
                tag_preview = ", ".join(sorted(str(t) for t in candidate_tags)[:4])
                findings.append(
                    Finding(
                        "BASE-S03",
                        "WHEEL_TAG_INCOMPATIBLE",
                        artifact.meta_location,
                        1,
                        f"wheel 标签 `{tag_preview}` 与当前目标宿主平台（{sys.platform} / Python {host_py}）不兼容",
                        "发布兼容目标宿主 Python 版本与操作系统的 wheel（纯 Python 建议 py3-none-any）",
                        severity="BLOCKER",
                        actual=tag_preview,
                        plugin_id=artifact.plugin_id,
                    )
                )
    return findings


def check_dependencies(
    artifact: ExtractedArtifact,
    manifest: SdkManifest,
    *,
    verify_index_with_uv: bool = False,
    target_python_version: str | None = None,
    find_links: list[Path] | None = None,
    no_index: bool = False,
) -> list[Finding]:
    """BASE-S03：校验 Python/wheel 兼容性、SDK 依赖声明、宿主锁定冲突与可选真实 uv 求解。"""
    if any(finding.tool_error for finding in artifact.findings):
        return []
    findings: list[Finding] = []
    findings.extend(
        _check_python_and_wheel_compat(
            artifact, target_python_version=target_python_version
        )
    )
    has_active_core_dep = False
    parsed_reqs: list[Requirement] = []

    for raw in artifact.dependencies:
        try:
            req = Requirement(raw)
        except InvalidRequirement as exc:
            findings.append(
                Finding(
                    "BASE-S03",
                    "PACKAGING_METADATA_VIOLATION",
                    artifact.meta_location,
                    1,
                    f"依赖声明语法无效 `{raw}`：{exc}",
                    "使用合法 PEP 508 依赖声明",
                    severity="BLOCKER",
                    actual=raw,
                    plugin_id=artifact.plugin_id,
                )
            )
            continue

        if req.marker is not None and not req.marker.evaluate():
            continue
        parsed_reqs.append(req)
        canon = canonicalize_name(req.name)

        if canon == "auto-mas-core":
            has_active_core_dep = True
            if manifest.host_core_version is not None and req.specifier:
                try:
                    host_ver = Version(manifest.host_core_version)
                except InvalidVersion:
                    host_ver = None
                if host_ver is not None and not req.specifier.contains(
                    host_ver, prereleases=True
                ):
                    findings.append(
                        Finding(
                            "BASE-S03",
                            "CORE_VERSION_MISMATCH",
                            artifact.meta_location,
                            1,
                            f"声明要求 auto-mas-core{req.specifier}，但目标宿主版本为 {host_ver}",
                            "将 auto-mas-core 约束与目标宿主实际版本对齐，不冒充未来宿主版本",
                            severity="BLOCKER",
                            actual=f"requires={req.specifier}, host={host_ver}",
                            plugin_id=artifact.plugin_id,
                            symbol="auto-mas-core",
                        )
                    )

        host_pin = manifest.host_pins.get(canon)
        if host_pin is not None and host_pin.specifier and req.specifier:
            # 若宿主钉死了精确版本 ==X，直接判断插件约束是否包含该版本。
            exact_versions = [
                spec.version
                for spec in host_pin.specifier
                if spec.operator in {"==", "==="}
            ]
            if exact_versions:
                try:
                    pinned_ver = Version(exact_versions[0])
                except InvalidVersion:
                    pinned_ver = None
                if pinned_ver is not None and not req.specifier.contains(
                    pinned_ver, prereleases=True
                ):
                    findings.append(
                        Finding(
                            "BASE-S03",
                            "DEPENDENCY_CONFLICT",
                            artifact.meta_location,
                            1,
                            f"依赖 `{req}` 与宿主锁定依赖 `{host_pin}` 冲突",
                            f"调整 `{req.name}` 约束以兼容宿主锁定版本 {pinned_ver}",
                            severity="BLOCKER",
                            actual=f"plugin={req}, host_pin={host_pin}",
                            plugin_id=artifact.plugin_id,
                            symbol=canon,
                        )
                    )

    if not artifact.is_library and not has_active_core_dep:
        findings.append(
            Finding(
                "BASE-S03",
                "PACKAGING_METADATA_VIOLATION",
                artifact.meta_location,
                1,
                "当前目标平台下未声明对 auto-mas-core 的有效依赖",
                "在 dependencies / Requires-Dist 中声明对 auto-mas-core 的有效依赖（平台 marker 为真）",
                severity="BLOCKER",
                plugin_id=artifact.plugin_id,
                symbol="auto-mas-core",
            )
        )

    if verify_index_with_uv and parsed_reqs:
        try:
            findings.extend(
                _uv_solve_check(
                    artifact,
                    parsed_reqs,
                    manifest,
                    target_python_version=target_python_version,
                    find_links=find_links,
                    no_index=no_index,
                )
            )
        except OSError as exc:
            findings.append(_tool_failure(artifact.meta_location, exc))

    return findings


def _run_uv(cmd: list[str], timeout: int) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def _tool_failure(location: str, exc: Exception, rule: str = "BASE-S03") -> Finding:
    return Finding(
        rule,
        "TOOL_ERROR",
        location,
        1,
        f"uv 无法完成检查：{type(exc).__name__}: {exc}",
        "检查 uv 运行环境后重试",
        severity="BLOCKER",
        owner="environment",
    )


def _uv_failure(
    proc: subprocess.CompletedProcess[str],
    *,
    stage: Literal["solve", "install", "build"],
    location: str,
    plugin_id: str | None = None,
) -> Finding:
    diagnostic = (proc.stderr or proc.stdout or "").strip()
    lower = diagnostic.lower()
    detail = f"uv exit {proc.returncode}: {diagnostic[-1000:]}"
    rule = "BASE-S02" if stage == "build" else "BASE-S03"
    # 先找明确的根因。failed to unpack / build 也可能包装后面的 I/O 故障。
    invalid_wheel = any(
        phrase in lower
        for phrase in (
            "record file is invalid",
            "invalid record",
            "invalid wheel",
            "wheel is invalid",
            "bad zip",
            "invalid zip",
        )
    )
    if not invalid_wheel and any(
        phrase in lower
        for phrase in (
            "error sending request",
            "failed to connect",
            "dns error",
            "dns lookup",
            "failed to resolve host",
            "name resolution",
            "network error",
            "network is unreachable",
            "connection error",
            "connection refused",
            "connection reset",
            "connection closed",
            "connection aborted",
            "timed out",
            "timeout was reached",
            "tls handshake",
            "tls error",
            "tls alert",
            "invalid certificate",
            "invalid peer certificate",
            "certificate verify failed",
            "offline mode",
            "network connectivity is disabled",
            "401 unauthorized",
            "403 forbidden",
            "permission denied",
            "access is denied",
            "no space left",
            "disk full",
            "not enough space on the disk",
            "read-only file system",
            "read-only filesystem",
            "oserror:",
        )
    ):
        return Finding(
            rule,
            "DEPENDENCY_CHECK_INCOMPLETE",
            location,
            1,
            "uv 因环境异常未能完成构建"
            if stage == "build"
            else "uv 因环境异常未能完成依赖检查",
            "检查网络、索引缓存及本地运行环境后重试",
            severity="BLOCKER",
            owner="environment",
            actual=detail,
            plugin_id=plugin_id,
        )

    if invalid_wheel or any(
        phrase in lower
        for phrase in (
            "failed to unpack",
            "failed to extract wheel",
            "failed to read metadata",
            "failed to parse metadata",
            "failed to parse the metadata",
            "invalid metadata",
        )
    ):
        category = "PACKAGING_METADATA_VIOLATION"
    elif (
        "not available as a binary distribution" in lower
        or "building source distributions is disabled" in lower
        or "sdist-only" in lower
    ):
        category = "WHEEL_BINARY_UNAVAILABLE"
    elif "requires-python" in lower or "does not satisfy python" in lower:
        category = "WHEEL_PYTHON_INCOMPATIBLE"
    elif "wheel tag" in lower or "platform tag" in lower:
        category = "WHEEL_TAG_INCOMPATIBLE"
    elif any(
        phrase in lower
        for phrase in ("conflict", "unsatisfiable", "incompatible", "no solution found")
    ):
        category = "DEPENDENCY_CONFLICT"
    elif re.search(r"no versions? of .* (?:is|are) available", lower) or any(
        phrase in lower
        for phrase in (
            "was not found in the package registry",
            "no matching distribution",
        )
    ):
        category = "DEPENDENCY_NO_CANDIDATE"
    elif "failed to fetch" in lower:
        return _tool_failure(location, RuntimeError(detail), rule)
    elif stage == "build" and (
        proc.returncode == 1
        or any(
            phrase in lower
            for phrase in (
                "failed to parse `pyproject.toml`",
                "failed to parse pyproject.toml",
                "failed to parse: pyproject.toml",
                "no `pyproject.toml`",
                "build backend",
                "build-backend",
                "failed to build",
                "build_wheel failed",
            )
        )
    ):
        category = "PACKAGING_METADATA_VIOLATION"
    elif proc.returncode == 1:
        category = "DEPENDENCY_NO_CANDIDATE"
    else:
        return _tool_failure(location, RuntimeError(detail), rule)

    return Finding(
        rule,
        category,
        location,
        1,
        "构建实际 .whl 失败"
        if stage == "build"
        else "uv 无法为目标宿主解析或安装兼容的 wheel 依赖",
        "确保插件工程可通过标准 uv build --wheel 构建合法发行包"
        if stage == "build"
        else "确保发行源提供与目标 Python、平台及宿主依赖约束兼容的 wheel",
        severity="BLOCKER",
        actual=detail,
        plugin_id=plugin_id,
    )


def _uv_solve_check(
    artifact: ExtractedArtifact,
    reqs: list[Requirement],
    manifest: SdkManifest,
    *,
    target_python_version: str | None = None,
    find_links: list[Path] | None = None,
    no_index: bool = False,
) -> list[Finding]:
    """可选真实 uv 求解（禁 --no-deps，强校 --only-binary :all: 禁源码构建），区分无候选 vs 索引不可用。"""
    uv_bin = shutil.which("uv")
    if not uv_bin:
        return [
            Finding(
                "BASE-S03",
                "DEPENDENCY_CHECK_INCOMPLETE",
                artifact.meta_location,
                1,
                "未找到 uv 可执行文件，无法完成真实依赖求解",
                "安装 uv 或在 CI 环境中提供锁定版 uv 后重跑依赖求解",
                severity="BLOCKER",
                owner="environment",
                plugin_id=artifact.plugin_id,
            )
        ]

    non_core_reqs = [
        str(r) for r in reqs if canonicalize_name(r.name) != "auto-mas-core"
    ]
    if not non_core_reqs:
        return []

    core_ver = manifest.host_core_version or "0.0.0"
    with tempfile.TemporaryDirectory(prefix="mas-compliance-uv-") as tmp_dir:
        tmp = Path(tmp_dir)
        links = tmp / "links"
        links.mkdir()
        core_whl = _write_synthetic_core_wheel(links, core_ver)
        req_in = tmp / "requirements.in"
        resolved = tmp / "requirements.txt"
        constraints = tmp / "constraints.txt"
        req_in.write_text(
            "\n".join([f"auto-mas-core @ {core_whl.as_uri()}", *non_core_reqs]) + "\n",
            encoding="utf-8",
        )
        constraint_lines = [
            f"auto-mas-core=={core_ver}",
            *(
                str(p)
                for k, p in manifest.host_pins.items()
                if canonicalize_name(k) != "auto-mas-core"
            ),
        ]
        constraints.write_text("\n".join(constraint_lines) + "\n", encoding="utf-8")
        cmd = [
            uv_bin,
            "pip",
            "compile",
            str(req_in),
            "--python",
            sys.executable,
            "--only-binary",
            ":all:",
            "--find-links",
            str(links),
            "--constraint",
            str(constraints),
            "--prerelease",
            "allow",
            "--output-file",
            str(resolved),
            "--quiet",
            "--no-header",
            "--no-annotate",
        ]
        if target_python_version:
            cmd.extend(["--python-version", target_python_version])
        if no_index:
            cmd.append("--no-index")
        for extra_link in find_links or ():
            cmd.extend(["--find-links", str(extra_link)])
        try:
            proc = _run_uv(cmd, 60)
        except (OSError, subprocess.SubprocessError) as exc:
            return [_tool_failure(artifact.meta_location, exc)]
        if proc.returncode == 0:
            try:
                resolved_text = resolved.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                return [_tool_failure(artifact.meta_location, exc)]
            solved_core = _extract_resolved_core_version(
                resolved_text,
                expected_uri=core_whl.as_uri(),
                expected_version=core_ver,
            )
            if solved_core != Version(core_ver):
                return [
                    Finding(
                        "BASE-S03",
                        "DEPENDENCY_CONFLICT",
                        artifact.meta_location,
                        1,
                        f"依赖求解实际选用了 auto-mas-core=={solved_core or 'missing'}，与目标宿主版本 {core_ver} 不一致",
                        "依赖链必须严格绑定目标宿主 SDK 版本，不得通过索引中的未来版本绕过校验",
                        severity="BLOCKER",
                        actual=str(solved_core or "missing"),
                        plugin_id=artifact.plugin_id,
                        symbol="auto-mas-core",
                    )
                ]
            return []
        return [
            _uv_failure(
                proc,
                stage="solve",
                location=artifact.meta_location,
                plugin_id=artifact.plugin_id,
            )
        ]


def check_batch_collisions(artifacts: list[ExtractedArtifact]) -> list[Finding]:
    """同批次内检查 plugin_id / package_name / import_name 唯一性（BASE-S01）。"""
    findings: list[Finding] = []
    seen_ids: dict[str, str] = {}
    seen_pkgs: dict[str, str] = {}
    seen_imports: dict[str, str] = {}
    for art in artifacts:
        if art.plugin_id:
            prev = seen_ids.get(art.plugin_id)
            if prev is not None:
                findings.append(
                    Finding(
                        "BASE-S01",
                        "PACKAGING_METADATA_VIOLATION",
                        art.meta_location,
                        1,
                        f"插件 ID `{art.plugin_id}` 与 `{prev}` 冲突",
                        "同批次候选插件的 auto-mas-id 必须全局唯一",
                        severity="BLOCKER",
                        actual=art.plugin_id,
                        plugin_id=art.plugin_id,
                    )
                )
            else:
                seen_ids[art.plugin_id] = art.meta_location
        if art.package_name:
            canon_pkg = canonicalize_name(art.package_name)
            prev = seen_pkgs.get(canon_pkg)
            if prev is not None:
                findings.append(
                    Finding(
                        "BASE-S01",
                        "PACKAGING_METADATA_VIOLATION",
                        art.meta_location,
                        1,
                        f"发行包名 `{art.package_name}` 与 `{prev}` 冲突",
                        "同批次候选插件的规范化发行包名必须唯一",
                        severity="BLOCKER",
                        actual=art.package_name,
                        plugin_id=art.plugin_id,
                    )
                )
            else:
                seen_pkgs[canon_pkg] = art.meta_location
        if art.provenance.import_name:
            imp = art.provenance.import_name
            prev = seen_imports.get(imp)
            if prev is not None:
                findings.append(
                    Finding(
                        "BASE-S01",
                        "PACKAGING_METADATA_VIOLATION",
                        art.meta_location,
                        1,
                        f"顶层导入包名 `{imp}` 与 `{prev}` 冲突",
                        "不同插件禁止共用同一顶层 Python 导入包名",
                        severity="BLOCKER",
                        actual=imp,
                        plugin_id=art.plugin_id,
                    )
                )
            else:
                seen_imports[imp] = art.meta_location
    return findings


def build_wheel_isolated(
    project_dir: Path,
    out_dir: Path,
) -> tuple[Path | None, list[Finding]]:
    """在静态检查通过后，用 uv build --wheel 在隔离目录产出真实 .whl。"""
    uv_bin = shutil.which("uv")
    if not uv_bin:
        return None, [
            Finding(
                "BASE-S03",
                "DEPENDENCY_CHECK_INCOMPLETE",
                project_dir.as_posix(),
                1,
                "未找到 uv，无法从源码构建实际 wheel 进行发行验收",
                "提供锁定版 uv 或直接传入已构建的 .whl 发行物",
                severity="BLOCKER",
                owner="environment",
            )
        ]
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        proc = _run_uv(
            [uv_bin, "build", "--wheel", "--out-dir", str(out_dir), str(project_dir)],
            120,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return None, [_tool_failure(project_dir.as_posix(), exc, "BASE-S02")]
    if proc.returncode != 0:
        return None, [_uv_failure(proc, stage="build", location=project_dir.as_posix())]
    wheels = sorted(out_dir.glob("*.whl"))
    if len(wheels) != 1:
        return None, [
            Finding(
                "BASE-S02",
                "PACKAGING_METADATA_VIOLATION",
                project_dir.as_posix(),
                1,
                f"构建产物数量异常：预期 1 个 .whl，实际 {len(wheels)} 个",
                "每个插件源码工程应仅产出 1 个标准 wheel",
                severity="BLOCKER",
            )
        ]
    return wheels[0], []


def _extract_resolved_core_version(
    resolved_text: str,
    *,
    expected_uri: str,
    expected_version: str,
) -> Version | None:
    """从 uv pip compile 产出中核验 auto-mas-core 实际选中的版本。"""
    for raw_line in resolved_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("#", "-")):
            continue
        try:
            req = Requirement(line)
        except InvalidRequirement:
            continue
        if canonicalize_name(req.name) != "auto-mas-core":
            continue
        if req.url:
            return Version(expected_version) if req.url == expected_uri else None
        for spec in req.specifier:
            if spec.operator == "==":
                try:
                    return Version(spec.version)
                except InvalidVersion:
                    return None
        return None
    return None


def _write_synthetic_core_wheel(links_dir: Path, core_version: str) -> Path:
    """生成仅含目标宿主版本号的合成 auto-mas-core wheel，供真实 uv 安装受检 wheel。"""
    safe = "auto_mas_core"
    info = f"{safe}-{core_version}.dist-info"
    path = links_dir / f"{safe}-{core_version}-py3-none-any.whl"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as wheel:
        wheel.writestr(
            f"{info}/METADATA",
            "\n".join(
                [
                    "Metadata-Version: 2.1",
                    "Name: auto-mas-core",
                    f"Version: {core_version}",
                    "Summary: Synthetic AUTO-MAS host SDK contract for compliance install check",
                    "",
                    "",
                ]
            ),
        )
        wheel.writestr(
            f"{info}/WHEEL",
            "Wheel-Version: 1.0\nGenerator: auto-mas-compliance\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        record = f"{info}/RECORD"
        output = io.StringIO(newline="")
        writer = csv.writer(output, lineterminator="\n")
        for name in wheel.namelist():
            data = wheel.read(name)
            writer.writerow(
                (name, _sha256_record_value(hashlib.sha256(data).digest()), len(data))
            )
        writer.writerow((record, "", ""))
        wheel.writestr(record, output.getvalue())
    return path


def install_wheel_isolated(
    artifact: ExtractedArtifact,
    target_site: Path,
    manifest: SdkManifest,
    *,
    target_python_version: str | None = None,
    find_links: list[Path] | None = None,
    no_index: bool = False,
) -> list[Finding]:
    """用真实 uv 将同一份 SHA-256 的受检 .whl 及其全部依赖装入隔离目录（禁 --no-deps，禁源码构建）。"""
    if not artifact.path.is_file() or artifact.path.suffix.lower() != ".whl":
        return [
            Finding(
                "BASE-S02",
                "WHEEL_ARTIFACT_REQUIRED",
                artifact.meta_location,
                1,
                "完整安装链校验必须以实际 .whl 文件作为安装目标，禁止直接以源码目录替代发行验收",
                "先在隔离步骤构建 .whl 或直接传入待发布的 .whl 文件",
                severity="BLOCKER",
                plugin_id=artifact.plugin_id,
            )
        ]

    expected_sha = artifact.provenance.wheel_sha256
    before_sha = hashlib.sha256(artifact.path.read_bytes()).hexdigest()
    if expected_sha is not None and before_sha != expected_sha:
        return [
            Finding(
                "BASE-S02",
                "WHEEL_SHA256_DRIFT",
                artifact.meta_location,
                1,
                "受检 .whl 在静态检查后发生字节变化，拒绝继续安装校验",
                "确保静态扫描与真实安装消费的是同一份不可变 .whl（SHA-256 一致）",
                severity="BLOCKER",
                actual=f"expected={expected_sha[:12]}, actual={before_sha[:12]}",
                plugin_id=artifact.plugin_id,
            )
        ]

    uv_bin = shutil.which("uv")
    if not uv_bin:
        return [
            Finding(
                "BASE-S03",
                "DEPENDENCY_CHECK_INCOMPLETE",
                artifact.meta_location,
                1,
                "未找到 uv，无法对受检 wheel 执行真实安装链校验",
                "安装 uv 后重跑完整安装链验证",
                severity="BLOCKER",
                owner="environment",
                plugin_id=artifact.plugin_id,
            )
        ]
    target_site.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="mas-compliance-inst-") as tmp_dir:
        tmp = Path(tmp_dir)
        links = tmp / "links"
        links.mkdir()
        core_ver = manifest.host_core_version or "0.0.0"
        core_whl = _write_synthetic_core_wheel(links, core_ver)
        constraints = tmp / "constraints.txt"
        constraint_lines = [
            f"auto-mas-core=={core_ver}",
            *(
                str(p)
                for k, p in manifest.host_pins.items()
                if canonicalize_name(k) != "auto-mas-core"
            ),
        ]
        constraints.write_text("\n".join(constraint_lines) + "\n", encoding="utf-8")
        cmd = [
            uv_bin,
            "pip",
            "install",
            "--python",
            sys.executable,
            "--target",
            str(target_site),
            "--only-binary",
            ":all:",
            "--find-links",
            str(links),
            "--constraint",
            str(constraints),
            "--prerelease",
            "allow",
            "--quiet",
        ]
        if target_python_version:
            cmd.extend(["--python-version", target_python_version])
        if no_index:
            cmd.append("--no-index")
        for extra_link in find_links or ():
            cmd.extend(["--find-links", str(extra_link)])
        cmd.extend(
            [f"auto-mas-core @ {core_whl.as_uri()}", str(artifact.path.resolve())]
        )
        try:
            proc = _run_uv(cmd, 120)
        except (OSError, subprocess.SubprocessError) as exc:
            return [_tool_failure(artifact.meta_location, exc)]
        if proc.returncode == 0:
            try:
                installed_core = actual_core_version(target_site)
            except (ValueError, OSError) as exc:
                return [_tool_failure(artifact.meta_location, exc)]
            # 清除合成的 auto_mas_core dist-info，避免遮蔽宿主真实 SDK
            for synth in target_site.glob("auto_mas_core-*.dist-info"):
                shutil.rmtree(synth, ignore_errors=True)
            if installed_core != Version(core_ver):
                return [
                    Finding(
                        "BASE-S03",
                        "DEPENDENCY_CONFLICT",
                        artifact.meta_location,
                        1,
                        f"真实安装实际落地的 auto-mas-core 版本为 {installed_core or 'missing'}，与目标宿主版本 {core_ver} 不一致",
                        "依赖链必须严格绑定目标宿主 SDK 版本，不得通过索引中的未来版本绕过校验",
                        severity="BLOCKER",
                        actual=str(installed_core or "missing"),
                        plugin_id=artifact.plugin_id,
                        symbol="auto-mas-core",
                    )
                ]
            return []
        return [
            _uv_failure(
                proc,
                stage="install",
                location=artifact.meta_location,
                plugin_id=artifact.plugin_id,
            )
        ]
