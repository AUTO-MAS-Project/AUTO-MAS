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

import tomli_w
from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.tags import (
    Tag,
    compatible_tags,
    cpython_tags,
    mac_platforms,
    parse_tag,
    sys_tags,
)
from packaging.utils import (
    InvalidWheelFilename,
    canonicalize_name,
    parse_wheel_filename,
)
from packaging.version import InvalidVersion, Version

from app.plugin.types import PLUGIN_ID_PATTERN

from .artifact_policy import binary_artifact_kind, packed_source_kind
from .models import ArtifactProvenance, Finding, Severity
from .sdk_manifest import (
    CoreMetadataError,
    CoreVersionConflict,
    SdkManifest,
    actual_core_version,
)

RESERVED_PLUGIN_IDS: frozenset[str] = frozenset(
    {
        "auto_mas_core",
        "registry",
        "issue-report-rules",
        "issue-report-bundles",
        "solver-input",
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
_PACKED_SOURCE_SUFFIXES = {".py", ".js", ".mjs", ".cjs"}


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
    payload_issues: dict[str, str] | None = None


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


def _wheel_members(wheel: zipfile.ZipFile) -> str:
    metadata_dirs: set[str] = set()
    metadata_files: set[str] = set()
    for member in wheel.infolist():
        name = member.orig_filename
        parts = name.removesuffix("/").split("/")
        if (
            any(not part or part.rstrip(" .") != part for part in parts)
            or any(char in name for char in ("\\", ":", "\0"))
            or stat.S_ISLNK(member.external_attr >> 16)
        ):
            raise ValueError(f"wheel 包含非法归档路径：{name!r}")
        if len(parts) > 2 and name.endswith(".dist-info/METADATA"):
            raise ValueError(f"wheel 的 METADATA 必须位于顶层 .dist-info：{name!r}")
        if len(parts) > 1 and parts[0].casefold().endswith(".dist-info"):
            metadata_dirs.add(parts[0])
            if member.is_dir():
                continue
            key = name.casefold()
            if key in metadata_files:
                raise ValueError(f"wheel 包含重复的 .dist-info 文件：{name!r}")
            metadata_files.add(key)
    if len(metadata_dirs) != 1:
        raise ValueError("wheel 必须恰有一个顶层 .dist-info 目录")
    return metadata_dirs.pop()


def _wheel_files(
    wheel: zipfile.ZipFile,
    metadata_dir: str,
    data_dir: str,
    payload_issues: dict[str, str] | None,
) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    installed: set[str] = set()
    for member in wheel.infolist():
        name = member.filename
        root, _, path = name.partition("/")
        if member.is_dir():
            continue
        suffix = PurePosixPath(name).suffix.casefold()
        content = None
        if payload_issues is not None:
            with wheel.open(member) as stream:
                issue = binary_artifact_kind(name, stream)
            if issue is None and suffix in _PACKED_SOURCE_SUFFIXES:
                content = wheel.read(member)
                issue = packed_source_kind(name, content)
            if issue is not None:
                payload_issues[name] = issue
        if root == metadata_dir:
            continue
        if root.casefold().endswith(".data"):
            scheme, _, path = path.partition("/")
            if (
                root.casefold() != data_dir.casefold()
                or metadata_dir.casefold()
                != data_dir.casefold().removesuffix(".data") + ".dist-info"
                or scheme not in {"purelib", "platlib"}
                or not path
            ):
                raise ValueError(f"wheel 包含非法 .data 安装路径：{name!r}")
            if PurePosixPath(path).parts[0].casefold().endswith(".dist-info"):
                raise ValueError(f"wheel 不得通过 .data 安装发行元数据：{name!r}")
        else:
            path = name
        key = path.casefold()
        if key in installed:
            raise ValueError(f"wheel 安装路径冲突：{name!r} 映射到 {path!r}")
        installed.add(key)
        if suffix in _SCANNED_SUFFIXES:
            files[path] = wheel.read(member) if content is None else content
        else:
            files[path] = b""
    return files


def extract_artifact(
    project: Path,
    *,
    trust_level: str = "dev_local_untrusted",
    release_mode: bool = False,
    inspect_payload: bool = False,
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
    kind: Literal["local_source", "local_wheel"] = "local_wheel"
    prefix = ""

    payload_issues: dict[str, str] | None = {} if inspect_payload else None
    try:
        if project.is_dir():
            kind = "local_source"
            meta = project / "pyproject.toml"
            location = meta.as_posix()
            try:
                raw_toml = tomllib.loads(meta.read_text(encoding="utf-8"))
            except FileNotFoundError as exc:
                raise ValueError("源码目录缺少 pyproject.toml") from exc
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
                    if payload_issues is not None:
                        with file.open("rb") as stream:
                            issue = binary_artifact_kind(rel, stream)
                        if (
                            issue is None
                            and file.suffix.casefold() in _PACKED_SOURCE_SUFFIXES
                        ):
                            content = (
                                files[rel]
                                if file.suffix.lower() in _SCANNED_SUFFIXES
                                else file.read_bytes()
                            )
                            issue = packed_source_kind(rel, content)
                        if issue is not None:
                            payload_issues[rel] = issue
                prefix = src.as_posix() + "/"
        else:
            raw_bytes = project.read_bytes()
            wheel_sha256 = hashlib.sha256(raw_bytes).hexdigest()
            with zipfile.ZipFile(io.BytesIO(raw_bytes)) as wheel:
                metadata_dir = _wheel_members(wheel)
                meta_name = f"{metadata_dir}/METADATA"
                location = f"{project.as_posix()}!/{meta_name}"
                data_dir = "-".join(project.name.split("-", 2)[:2]) + ".data"
                files = _wheel_files(wheel, metadata_dir, data_dir, payload_issues)
                msg = BytesParser().parsebytes(wheel.read(meta_name))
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
                wheel_msg = BytesParser().parsebytes(
                    wheel.read(f"{metadata_dir}/WHEEL")
                )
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
        NotImplementedError,
        struct.error,
        lzma.LZMAError,
        zlib.error,
        EOFError,
    ) as exc:
        io_failure = wheel_sha256 is None and isinstance(exc, OSError)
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
        kind=kind,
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
        payload_issues=payload_issues,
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
        if rel.endswith("/") or rel.partition("/")[0].casefold().endswith(".dist-info"):
            continue
        file_path = Path(str(dist.locate_file(item))).resolve()
        if not file_path.is_file() or not file_path.is_relative_to(site_resolved):
            continue
        if PurePosixPath(rel).suffix.lower() in _SCANNED_SUFFIXES:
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
    target_platform: str | None = None,
    skip_reasons: dict[Path, str] | None = None,
) -> tuple[list[Path], list[str]]:
    """从混合多平台 .whl 候选列表中为目标宿主平台筛选匹配的最佳 wheel。

    规则：
    - 非 .whl 路径和文件名不符合 PEP 427 的 .whl 原样保留；
    - 同一 ``(canonical_name, version)`` 组内仅 1 个 wheel 时原样保留（绝不静默丢弃单个不兼容包）；
    - 显式指定 ``target_platform`` 时按 ``target_compatible_tags(target_py, target_platform)`` 优先级筛选；
      未指定时仅在目标 Python 主次版本与当前解释器一致时按 ``packaging.tags.sys_tags()`` 优先级筛选；
      若目标平台 0 个匹配，则保留按文件名排序的首个 wheel 以继续触发 ``WHEEL_TAG_INCOMPATIBLE`` 硬拦截。
    """
    host_py = target_python_version or platform.python_version()
    if target_platform is not None:
        if target_platform not in TARGET_PLATFORM_SPECS:
            raise ValueError(f"unsupported target platform: {target_platform}")
        target_py = Version(host_py)
        rank_tags = target_compatible_tags(target_py, target_platform)
    else:
        same_py_minor = ".".join(host_py.split(".")[:2]) == ".".join(
            platform.python_version().split(".")[:2]
        )
        if not same_py_minor:
            return list(paths), []
        rank_tags = list(sys_tags())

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

    tag_rank = {tag: rank for rank, tag in enumerate(rank_tags)}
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
                            else f"文件名标签与目标平台 {target_platform or sys.platform} 不兼容"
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


TARGET_PLATFORM_SPECS: dict[str, dict[str, str]] = {
    "win_amd64": {
        "sys_platform": "win32",
        "os_name": "nt",
        "platform_system": "Windows",
        "platform_machine": "AMD64",
    },
    "win_arm64": {
        "sys_platform": "win32",
        "os_name": "nt",
        "platform_system": "Windows",
        "platform_machine": "ARM64",
    },
    "linux_x86_64": {
        "sys_platform": "linux",
        "os_name": "posix",
        "platform_system": "Linux",
        "platform_machine": "x86_64",
    },
    "linux_aarch64": {
        "sys_platform": "linux",
        "os_name": "posix",
        "platform_system": "Linux",
        "platform_machine": "aarch64",
    },
    "macosx_x86_64": {
        "sys_platform": "darwin",
        "os_name": "posix",
        "platform_system": "Darwin",
        "platform_machine": "x86_64",
    },
    "macosx_arm64": {
        "sys_platform": "darwin",
        "os_name": "posix",
        "platform_system": "Darwin",
        "platform_machine": "arm64",
    },
}

TARGET_PLATFORM_UV_TRIPLES: dict[str, str] = {
    "win_amd64": "x86_64-pc-windows-msvc",
    "win_arm64": "aarch64-pc-windows-msvc",
    "linux_x86_64": "x86_64-unknown-linux-gnu",
    "linux_aarch64": "aarch64-unknown-linux-gnu",
    "macosx_x86_64": "x86_64-apple-darwin",
    "macosx_arm64": "aarch64-apple-darwin",
}


def current_runner_platform() -> str | None:
    """将当前运行器 OS 与 CPU 架构映射为受支持的目标平台标识。"""
    machine = platform.machine().lower()
    if sys.platform == "win32":
        if machine in {"amd64", "x86_64"}:
            return "win_amd64"
        if machine in {"arm64", "aarch64"}:
            return "win_arm64"
    elif sys.platform.startswith("linux"):
        if machine in {"x86_64", "amd64"}:
            return "linux_x86_64"
        if machine in {"aarch64", "arm64"}:
            return "linux_aarch64"
    elif sys.platform == "darwin":
        if machine in {"x86_64", "amd64"}:
            return "macosx_x86_64"
        if machine in {"arm64", "aarch64"}:
            return "macosx_arm64"
    return None


_LINUX_GLIBC_MAX_MINOR = 28
_MACOS_MAX_VERSION = (13, 0)


def _platforms_for_target(target_platform: str) -> list[str]:
    if target_platform in {"win_amd64", "win_arm64"}:
        return [target_platform]
    if target_platform in {"linux_x86_64", "linux_aarch64"}:
        arch = target_platform.removeprefix("linux_")
        plats = [
            f"manylinux_2_{minor}_{arch}"
            for minor in range(_LINUX_GLIBC_MAX_MINOR, 4, -1)
        ]
        plats.append(f"manylinux2014_{arch}")
        if arch == "x86_64":
            plats.extend([f"manylinux2010_{arch}", f"manylinux1_{arch}"])
        plats.append(f"linux_{arch}")
        return plats
    if target_platform == "macosx_x86_64":
        return list(mac_platforms(_MACOS_MAX_VERSION, "x86_64"))
    if target_platform == "macosx_arm64":
        return list(mac_platforms(_MACOS_MAX_VERSION, "arm64"))
    raise ValueError(f"unsupported target platform: {target_platform}")


def _build_marker_env(
    target_python_version: str | None,
    target_platform: str | None,
) -> dict[str, str] | None:
    """按目标 Python 与目标平台构造 PEP 508 marker 环境变量。"""
    if not target_python_version and target_platform is None:
        return None
    marker_env: dict[str, str] = {}
    if target_python_version:
        target = Version(target_python_version)
        marker_env["python_version"] = f"{target.major}.{target.minor}"
        marker_env["python_full_version"] = (
            f"{target.major}.{target.minor}.{target.micro}"
            if target == Version(target.base_version)
            else str(target)
        )
    if target_platform is not None:
        marker_env.update(TARGET_PLATFORM_SPECS[target_platform])
    return marker_env


def target_compatible_tags(target_py: Version, target_platform: str) -> list[Tag]:
    """复用 packaging.tags 生成目标 (Python, OS, 架构) 的完整 PEP 425 兼容标签序列。"""
    py_ver = (target_py.major, target_py.minor)
    interp = f"cp{target_py.major}{target_py.minor}"
    platforms = _platforms_for_target(target_platform)
    return [
        *cpython_tags(python_version=py_ver, abis=[interp], platforms=platforms),
        *compatible_tags(
            python_version=py_ver, interpreter=interp, platforms=platforms
        ),
    ]


def _check_python_and_wheel_compat(
    artifact: ExtractedArtifact,
    *,
    target_python_version: str | None = None,
    target_platform: str | None = None,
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
        if candidate_tags:
            if target_platform is not None:
                try:
                    target_py = Version(host_py)
                except InvalidVersion:
                    target_py = Version(platform.python_version())
                supported = set(target_compatible_tags(target_py, target_platform))
                if not (candidate_tags & supported):
                    tag_preview = ", ".join(sorted(str(t) for t in candidate_tags)[:4])
                    findings.append(
                        Finding(
                            "BASE-S03",
                            "WHEEL_TAG_INCOMPATIBLE",
                            artifact.meta_location,
                            1,
                            f"wheel 标签 `{tag_preview}` 与目标宿主平台（{target_platform} / Python {host_py}）不兼容",
                            "发布兼容目标宿主 Python 版本与操作系统的 wheel（纯 Python 建议 py3-none-any）",
                            severity="BLOCKER",
                            actual=tag_preview,
                            plugin_id=artifact.plugin_id,
                        )
                    )
            else:
                # 仅在目标 Python 与当前解释器主次版本一致时用当前 sys_tags 做精确平台标签比对
                same_py_minor = ".".join(host_py.split(".")[:2]) == ".".join(
                    platform.python_version().split(".")[:2]
                )
                if same_py_minor:
                    supported = set(sys_tags())
                    if not (candidate_tags & supported):
                        tag_preview = ", ".join(
                            sorted(str(t) for t in candidate_tags)[:4]
                        )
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
    target_platform: str | None = None,
    find_links: list[Path] | None = None,
    no_index: bool = False,
) -> list[Finding]:
    """BASE-S03：校验 Python/wheel 兼容性、SDK 依赖声明、宿主锁定冲突与可选真实 uv 求解。"""
    if any(finding.tool_error for finding in artifact.findings) or (
        not artifact.package_name and not artifact.files and artifact.findings
    ):
        return []
    if target_platform is not None and target_platform not in TARGET_PLATFORM_SPECS:
        return [
            Finding(
                "BASE-S03",
                "TOOL_ERROR",
                artifact.meta_location,
                1,
                f"目标平台无效：{target_platform}",
                f"指定受支持的目标平台（{', '.join(sorted(TARGET_PLATFORM_SPECS))}）",
                owner="environment",
            )
        ]
    findings: list[Finding] = []
    findings.extend(
        _check_python_and_wheel_compat(
            artifact,
            target_python_version=target_python_version,
            target_platform=target_platform,
        )
    )
    has_active_core_dep = False
    parsed_reqs: list[Requirement] = []
    try:
        marker_env = _build_marker_env(target_python_version, target_platform)
    except InvalidVersion:
        return [
            Finding(
                "BASE-S03",
                "TOOL_ERROR",
                artifact.meta_location,
                1,
                f"目标 Python 版本无效：{target_python_version}",
                "指定合法的目标 Python 版本",
                owner="environment",
            )
        ]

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

        if req.marker is not None and not req.marker.evaluate(marker_env):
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
                    target_platform=target_platform,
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


def _tool_failure(
    location: str,
    exc: Exception | str,
    rule: str = "BASE-S03",
    *,
    plugin_id: str | None = None,
    actual: str | None = None,
) -> Finding:
    summary = (
        exc if isinstance(exc, str) else f"uv 无法完成检查：{type(exc).__name__}: {exc}"
    )
    return Finding(
        rule,
        "TOOL_ERROR",
        location,
        1,
        summary,
        "检查 uv 运行环境后重试",
        severity="BLOCKER",
        owner="environment",
        actual=actual,
        plugin_id=plugin_id,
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
    backend_failed = stage == "build" and (
        "the build backend returned an error" in lower
        or re.search(r"call to .*build_wheel.* failed", lower)
    )
    if re.search(
        r"no space left|disk full|read-only file system|winerror 112|errno 28", lower
    ):
        return _tool_failure(
            location,
            "uv 因本地存储环境异常未能完成检查",
            rule,
            plugin_id=plugin_id,
            actual=detail,
        )
    if backend_failed:
        category = "PACKAGING_METADATA_VIOLATION"
    elif re.search(
        r"failed to fetch|error sending request|dns (?:error|lookup)|name resolution|"
        r"failed to resolve host|tls |certificate verify failed|"
        r"connection (?:refused|reset|aborted)|network is unreachable|"
        r"permission denied|access is denied|timed out|offline mode|"
        r"\b(?:http(?: status)?(?: [a-z]+){0,2}[ (:]+(?:429|500|502|503|504)|"
        r"(?:429|500|502|503|504) (?:too many requests|internal server error|"
        r"bad gateway|service unavailable|gateway time-?out))\b",
        lower,
    ):
        return _tool_failure(
            location,
            "uv 因环境异常未能完成检查",
            rule,
            plugin_id=plugin_id,
            actual=detail,
        )
    elif re.search(
        r"`?record`? file is invalid|invalid (?:wheel|zip|metadata)|wheel is invalid|"
        r"failed to (?:read|parse) (?:the )?metadata|"
        r"failed to parse.*pyproject\.toml",
        lower,
    ):
        category = "PACKAGING_METADATA_VIOLATION"
    elif proc.returncode != 1:
        return _tool_failure(
            location,
            f"uv 异常退出（exit {proc.returncode}）",
            rule,
            plugin_id=plugin_id,
            actual=detail,
        )
    elif stage == "build":
        category = "PACKAGING_METADATA_VIOLATION"
    elif (
        "building source distributions is disabled" in lower
        or "not available as a binary distribution" in lower
    ):
        category = "WHEEL_BINARY_UNAVAILABLE"
    elif "no solution found" in lower:
        category = "DEPENDENCY_CONFLICT"
    else:
        category = "DEPENDENCY_NO_CANDIDATE"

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


def _uv_platform_args(target_platform: str | None) -> list[str]:
    # uv 显式指定 Windows x64 时会把 platform_machine 改为 x86_64。
    # 本机检查直接使用真实解释器的 AMD64，让传递依赖也按本机标记求解。
    if target_platform is None or (
        target_platform == "win_amd64" and current_runner_platform() == target_platform
    ):
        return []
    return ["--python-platform", TARGET_PLATFORM_UV_TRIPLES[target_platform]]


def _active_requirement(req: Requirement) -> str:
    """已通过目标环境筛选的直接依赖不再交给 uv 重判标记。"""
    if req.marker is None:
        return str(req)
    active = Requirement(str(req))
    active.marker = None
    return str(active)


def _uv_solve_check(
    artifact: ExtractedArtifact,
    reqs: list[Requirement],
    manifest: SdkManifest,
    *,
    target_python_version: str | None = None,
    target_platform: str | None = None,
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
        _active_requirement(r)
        for r in reqs
        if canonicalize_name(r.name) != "auto-mas-core"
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
        cmd.extend(_uv_platform_args(target_platform))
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
                (
                    name,
                    "sha256="
                    + base64.urlsafe_b64encode(hashlib.sha256(data).digest())
                    .decode("ascii")
                    .rstrip("="),
                    len(data),
                )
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
    target_platform: str | None = None,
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
        platform_args = _uv_platform_args(target_platform)
        cmd.extend(platform_args)
        if (
            target_platform == "win_amd64"
            and platform_args
            and any("platform_machine" in raw for raw in artifact.dependencies)
        ):
            # 跨平台仍需目标 wheel 标签。仅为受检包的精确版本提供已按 AMD64
            # 筛选的依赖元数据，原始 wheel、SDK 约束和传递依赖仍由 uv 安装校验。
            marker_env = _build_marker_env(target_python_version, target_platform)
            active = [
                _active_requirement(req)
                for req in map(Requirement, artifact.dependencies)
                if req.marker is None or req.marker.evaluate(marker_env)
            ]
            metadata = {
                "name": artifact.package_name,
                "version": artifact.version,
                "requires-dist": active,
            }
            if artifact.requires_python:
                metadata["requires-python"] = artifact.requires_python
            config = tmp / "uv.toml"
            config.write_text(
                tomli_w.dumps({"dependency-metadata": [metadata]}), encoding="utf-8"
            )
            cmd.extend(["--config-file", str(config)])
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
            except (CoreMetadataError, CoreVersionConflict) as exc:
                return [
                    Finding(
                        "BASE-S03",
                        "PACKAGING_METADATA_VIOLATION",
                        artifact.meta_location,
                        1,
                        str(exc),
                        "安装候选不得覆写或重复安装宿主 SDK 元数据",
                        severity="BLOCKER",
                        plugin_id=artifact.plugin_id,
                    )
                ]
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
