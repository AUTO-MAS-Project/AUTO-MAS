"""Stage 1 静态零执行：打包元数据、包布局、静态资源与依赖约束检查（BASE-S01..S03）。"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import struct
import subprocess
import tempfile
import tomllib
import zipfile
from dataclasses import dataclass
from email.parser import BytesParser
from pathlib import Path

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from app.plugin.types import PLUGIN_ID_PATTERN

from .models import ArtifactProvenance, Finding, Severity
from .sdk_manifest import SdkManifest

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
    readme_text: str | None = None
    wheel_sha256: str | None = None
    kind = "local_source" if project.is_dir() else "local_wheel"
    prefix = ""

    try:
        if project.is_dir():
            meta = project / "pyproject.toml"
            location = meta.as_posix()
            raw_toml = tomllib.loads(meta.read_text(encoding="utf-8"))
            cfg = raw_toml.get("project")
            if not isinstance(cfg, dict):
                raise TypeError("pyproject.toml 中的 [project] 必须是表（table）")
            package_name = str(cfg.get("name") or "").strip() or None
            version = str(cfg.get("version") or "").strip() or None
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
                    if file.suffix.lower() in {
                        ".py",
                        ".json",
                        ".js",
                        ".css",
                        ".html",
                        ".png",
                    }:
                        files[rel] = file.read_bytes()
                    else:
                        files[rel] = b""
                prefix = src.as_posix() + "/"
        else:
            raw_bytes = project.read_bytes()
            wheel_sha256 = hashlib.sha256(raw_bytes).hexdigest()
            with zipfile.ZipFile(project) as wheel:
                metas = [
                    n for n in wheel.namelist() if n.endswith(".dist-info/METADATA")
                ]
                if len(metas) != 1:
                    raise ValueError("wheel 必须恰有一份 .dist-info/METADATA")
                location = f"{project.as_posix()}!/{metas[0]}"
                msg = BytesParser().parsebytes(wheel.read(metas[0]))
                package_name = str(msg.get("Name") or "").strip() or None
                version = str(msg.get("Version") or "").strip() or None
                raw_kw_str = msg.get("Keywords", "") or ""
                keywords = [k for k in re.split(r"[\s,]+", raw_kw_str) if k]
                dependencies = list(msg.get_all("Requires-Dist", []) or [])
                raw_payload = msg.get_payload(decode=True)
                if isinstance(raw_payload, bytes):
                    readme_text = raw_payload.decode("utf-8", errors="replace")
                elif isinstance(raw_payload, str):
                    readme_text = raw_payload
                for name in wheel.namelist():
                    if name.endswith("/") or ".dist-info/" in name or ".data/" in name:
                        continue
                    if name.endswith((".py", ".json", ".js", ".css", ".html", ".png")):
                        files[name] = wheel.read(name)
                    else:
                        files[name] = b""
            prefix = project.as_posix() + "!/"
    except (KeyError, TypeError, OSError, ValueError, zipfile.BadZipFile) as exc:
        findings.append(
            Finding(
                "BASE-S01",
                "PACKAGING_METADATA_VIOLATION",
                location,
                1,
                f"读取工程元数据失败（{type(exc).__name__}: {exc}）",
                "提供可读取的 pyproject.toml [project] 或完整 .whl 发行物",
                severity="BLOCKER",
            )
        )
        return ExtractedArtifact(
            path=project,
            prefix=prefix,
            meta_location=location,
            provenance=ArtifactProvenance(
                path=project.as_posix(),
                kind="local_source" if project.is_dir() else "local_wheel",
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

    ids = [
        k.removeprefix("auto-mas-id:") for k in keywords if k.startswith("auto-mas-id:")
    ]
    is_library = "auto-mas-library" in keywords and "auto-mas-plugin" not in keywords
    plugin_id = ids[0] if len(ids) == 1 else None
    roots = {n.split("/")[0] for n in files}
    import_name = next(iter(roots)) if len(roots) == 1 else None

    if not is_library:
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
    )


def check_dependencies(
    artifact: ExtractedArtifact,
    manifest: SdkManifest,
    *,
    verify_index_with_uv: bool = False,
) -> list[Finding]:
    """BASE-S03：校验 SDK 依赖声明、宿主核心版本匹配、宿主锁定冲突与可选真实 uv 求解。"""
    findings: list[Finding] = []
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
        findings.extend(_uv_solve_check(artifact, parsed_reqs, manifest))

    return findings


def _uv_solve_check(
    artifact: ExtractedArtifact,
    reqs: list[Requirement],
    manifest: SdkManifest,
) -> list[Finding]:
    """可选真实 uv 求解（禁 --no-deps），区分无候选版本 vs 索引/环境不可用。"""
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

    with tempfile.TemporaryDirectory(prefix="mas-compliance-uv-") as tmp_dir:
        tmp = Path(tmp_dir)
        req_in = tmp / "requirements.in"
        constraints = tmp / "constraints.txt"
        req_in.write_text("\n".join(non_core_reqs) + "\n", encoding="utf-8")
        constraints.write_text(
            "\n".join(str(p) for p in manifest.host_pins.values()) + "\n",
            encoding="utf-8",
        )
        proc = subprocess.run(
            [
                uv_bin,
                "pip",
                "compile",
                str(req_in),
                "--constraint",
                str(constraints),
                "--quiet",
                "--no-header",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )
        if proc.returncode == 0:
            return []
        stderr = (proc.stderr or proc.stdout or "").strip()
        lower = stderr.lower()
        if any(
            tok in lower
            for tok in (
                "dns",
                "timed out",
                "connection",
                "offline",
                "failed to fetch",
                "network",
            )
        ):
            return [
                Finding(
                    "BASE-S03",
                    "DEPENDENCY_CHECK_INCOMPLETE",
                    artifact.meta_location,
                    1,
                    "依赖索引访问失败，真实求解未完成",
                    "确认网络/镜像可达或提供完整离线索引缓存后重试",
                    severity="BLOCKER",
                    owner="environment",
                    actual=stderr.splitlines()[-1] if stderr else "uv error",
                    plugin_id=artifact.plugin_id,
                )
            ]
        if any(
            tok in lower
            for tok in (
                "no version",
                "was not found",
                "no solution found",
                "cannot be satisfied",
            )
        ):
            category = (
                "DEPENDENCY_CONFLICT"
                if "conflict" in lower or "incompatible" in lower
                else "DEPENDENCY_NO_CANDIDATE"
            )
            return [
                Finding(
                    "BASE-S03",
                    category,
                    artifact.meta_location,
                    1,
                    "真实 uv 求解失败：依赖版本在发行源不可取或与宿主约束冲突",
                    "确保所有声明依赖已在目标发行源发布且兼容宿主锁定约束（禁止用 --no-deps 绕过）",
                    severity="BLOCKER",
                    actual=" | ".join(stderr.splitlines()[:4]),
                    plugin_id=artifact.plugin_id,
                )
            ]
        return [
            Finding(
                "BASE-S03",
                "DEPENDENCY_CONFLICT",
                artifact.meta_location,
                1,
                "真实 uv 联合求解失败",
                "修复依赖版本声明，确保在目标平台可通过真实 uv 求解",
                severity="BLOCKER",
                actual=" | ".join(stderr.splitlines()[:4]),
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
    out_dir.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [uv_bin, "build", "--wheel", "--out-dir", str(out_dir), str(project_dir)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    if proc.returncode != 0:
        detail = " | ".join(
            (proc.stderr or proc.stdout or "").strip().splitlines()[-4:]
        )
        return None, [
            Finding(
                "BASE-S02",
                "PACKAGING_METADATA_VIOLATION",
                project_dir.as_posix(),
                1,
                f"构建实际 .whl 失败：{detail}",
                "确保插件工程可通过标准 uv build --wheel 构建合法发行包",
                severity="BLOCKER",
                actual=detail,
            )
        ]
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


def install_wheel_deps_isolated(
    artifact: ExtractedArtifact,
    target_site: Path,
    manifest: SdkManifest,
) -> list[Finding]:
    """将非 auto-mas-core 的完整依赖按宿主约束装入隔离 site 目录（禁止 --no-deps）。"""
    non_core: list[str] = []
    for raw in artifact.dependencies:
        try:
            req = Requirement(raw)
        except InvalidRequirement:
            continue
        if req.marker is not None and not req.marker.evaluate():
            continue
        if canonicalize_name(req.name) != "auto-mas-core":
            non_core.append(str(req))
    if not non_core:
        return []
    uv_bin = shutil.which("uv")
    if not uv_bin:
        return [
            Finding(
                "BASE-S03",
                "DEPENDENCY_CHECK_INCOMPLETE",
                artifact.meta_location,
                1,
                "未找到 uv，无法将完整依赖装入隔离动态验证环境",
                "安装 uv 后重跑完整安装链验证",
                severity="BLOCKER",
                owner="environment",
                plugin_id=artifact.plugin_id,
            )
        ]
    target_site.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="mas-compliance-inst-") as tmp_dir:
        tmp = Path(tmp_dir)
        req_file = tmp / "deps.txt"
        constraints = tmp / "constraints.txt"
        req_file.write_text("\n".join(non_core) + "\n", encoding="utf-8")
        constraints.write_text(
            "\n".join(str(p) for p in manifest.host_pins.values()) + "\n",
            encoding="utf-8",
        )
        proc = subprocess.run(
            [
                uv_bin,
                "pip",
                "install",
                "--target",
                str(target_site),
                "--constraint",
                str(constraints),
                "--requirement",
                str(req_file),
                "--quiet",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            check=False,
        )
        if proc.returncode == 0:
            return []
        stderr = (proc.stderr or proc.stdout or "").strip()
        lower = stderr.lower()
        if any(
            tok in lower
            for tok in (
                "dns",
                "timed out",
                "connection",
                "offline",
                "failed to fetch",
                "network",
            )
        ):
            return [
                Finding(
                    "BASE-S03",
                    "DEPENDENCY_CHECK_INCOMPLETE",
                    artifact.meta_location,
                    1,
                    "完整依赖安装因网络/索引异常未完成",
                    "确认发行源可达或提供完整离线缓存后重跑",
                    severity="BLOCKER",
                    owner="environment",
                    actual=stderr.splitlines()[-1] if stderr else "uv install error",
                    plugin_id=artifact.plugin_id,
                )
            ]
        return [
            Finding(
                "BASE-S03",
                "DEPENDENCY_NO_CANDIDATE"
                if "not found" in lower or "no solution" in lower
                else "DEPENDENCY_CONFLICT",
                artifact.meta_location,
                1,
                "完整依赖无法安装进隔离验证环境",
                "确保全部依赖在目标源可用且兼容宿主锁定约束",
                severity="BLOCKER",
                actual=" | ".join(stderr.splitlines()[:4]),
                plugin_id=artifact.plugin_id,
            )
        ]
