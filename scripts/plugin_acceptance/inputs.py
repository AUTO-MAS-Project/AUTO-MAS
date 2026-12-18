"""验收输入校验：宿主身份、SDK、平台、配套清单、证据摘要与升级基线。"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlparse

from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import InvalidVersion, Version

from app.plugin.compliance.models import (
    RUNTIME_RULES,
    detect_host_commit,
    platform_tag,
)
from app.plugin.runtime.core_version import CoreMetadataError, source_core_version
from app.utils.common.tools import to_pep440
from plugin_acceptance.wheel_manifest import (
    load_inventory,
)

DEFAULT_SOURCE = "https://pypi.org/simple/"
FAILED_STAGE_STATUS = frozenset({"FAIL", "tool_error"})
REQUIRED_PASS_STAGES = ("static", "install")
ALLOWED_RUNTIME_STATUS = frozenset(
    {"PASS", "NOT_RUN", "NOT_VERIFIED", "NOT_APPLICABLE", "SKIPPED_DEFERRED_PHASE"}
)
ALLOWED_STATIC_COVERAGE = frozenset(
    {"PASS", "NOT_APPLICABLE", "NOT_RUN", "SKIPPED_DEFERRED_PHASE"}
)


class InputError(ValueError):
    """参数、宿主、清单或证据输入无效。"""


class ToolError(RuntimeError):
    """uv 等执行工具不可用或无法完成。"""


@dataclass(frozen=True)
class Inventory:
    """受维护插件与共享库清单。"""

    plugins: dict[str, str]
    libraries: tuple[str, ...]

    def items(self) -> list[tuple[str, str | None]]:
        """按清单顺序返回发行名与预期插件 ID（共享库为 None）。"""
        return [
            *self.plugins.items(),
            *((package, None) for package in self.libraries),
        ]

    def packages(self) -> set[str]:
        """返回全部受维护发行名。"""
        return set(self.plugins) | set(self.libraries)


@dataclass(frozen=True)
class Selection:
    """本次验收选中的包及身份预期。"""

    packages: list[str]
    expected_ids: dict[str, str | None]
    libraries: set[str]
    total: int

    def is_plugin(self, package: str) -> bool:
        """是否为插件（共享库返回 False，第三方样本按插件处理）。"""
        return package not in self.libraries

    def expected_id(self, package: str) -> str | None:
        """返回清单里登记的插件 ID；第三方样本返回 None 并需自行声明插件标记。"""
        return self.expected_ids.get(package)


@dataclass(frozen=True)
class Evidence:
    """T04 合规检查中实际受检制品的摘要声明。"""

    filename: str
    version: Version
    sha256: str
    tags: frozenset


@dataclass(frozen=True)
class Context:
    """通过输入校验后的验收上下文。"""

    stage: str
    strict: bool
    host_root: Path
    host_sha: str
    sdk: Version
    platform_key: tuple[str, str, str]
    platform_tag: str
    source: str
    manifest: Path
    selection: Selection
    evidence: dict[str, list[Evidence]]
    evidence_issues: dict[str, tuple[str, str]]
    skipped_reports: list[dict[str, str]]
    baselines: dict[str, Version]
    download_dir: Path | None
    report_path: Path | None
    markdown_path: Path | None


def filename_safe(filename: str) -> bool:
    """拒绝含路径分隔符或父目录跳转的远端文件名。"""
    return bool(filename) and not any(token in filename for token in ("/", "\\", ".."))


def tag_rank(tags: frozenset, rank: dict[Any, int]) -> int | None:
    """返回 wheel 标签在当前解释器兼容序列中的最优名次。"""
    ranks = [rank[tag] for tag in tags if tag in rank]
    return min(ranks) if ranks else None


def select_evidence(
    entries: list[Evidence], rank: dict[Any, int]
) -> tuple[Evidence | None, str | None]:
    """按平台优先级挑选同一制品的 T04 证据；无兼容条目或同优先级冲突时给出原因。"""
    if not entries:
        return None, None
    ranked = [
        (value, entry)
        for entry in entries
        if (value := tag_rank(entry.tags, rank)) is not None
    ]
    if not ranked:
        return None, "incompatible"
    best = min(value for value, _ in ranked)
    unique = {
        (entry.filename, entry.sha256): entry
        for value, entry in ranked
        if value == best
    }
    if len(unique) > 1:
        return None, "conflict"
    return next(iter(unique.values())), None


def _platform_key(raw: str) -> tuple[str, str, str]:
    parts = raw.split("-", 2)
    if len(parts) != 3 or not all(parts):
        raise ValueError(f"平台标识无效：{raw}")
    version = Version(parts[0])
    return (f"{version.major}.{version.minor}", parts[1].lower(), parts[2].lower())


def _current_platform() -> tuple[tuple[str, str, str], str]:
    tag = platform_tag()
    return _platform_key(tag), tag


def _load_manifest(path: Path) -> Inventory:
    try:
        plugins, libraries = load_inventory(path)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise InputError(f"无法读取配套清单 {path}：{error}") from error
    ordered = tuple(sorted(libraries))
    if overlap := set(plugins) & libraries:
        raise InputError(f"配套清单中插件与共享库重名：{', '.join(sorted(overlap))}")
    if not plugins and not ordered:
        raise InputError(f"配套清单不能为空：{path}")
    return Inventory(plugins, ordered)


def _parse_selection(inventory: Inventory, requested: list[str] | None) -> Selection:
    if not requested:
        items = inventory.items()
        return Selection(
            packages=[package for package, _ in items],
            expected_ids={package: expected for package, expected in items},
            libraries=set(inventory.libraries),
            total=len(items),
        )
    packages: list[str] = []
    for raw in requested:
        for token in raw.split(","):
            if not token.strip():
                continue
            try:
                package = canonicalize_name(token.strip(), validate=True)
            except ValueError as error:
                raise InputError(f"--package 发行名无效：{token}") from error
            if package not in packages:
                packages.append(package)
    if not packages:
        raise InputError("--package 至少指定一个发行名")
    library_set = set(inventory.libraries)
    return Selection(
        packages=packages,
        expected_ids={package: inventory.plugins.get(package) for package in packages},
        libraries={package for package in packages if package in library_set},
        total=len(inventory.plugins) + len(inventory.libraries),
    )


def _evidence_files(paths: list[Path]) -> list[tuple[Path, bool]]:
    files: dict[Path, bool] = {}
    for path in paths:
        if path.is_dir():
            found = sorted(path.rglob("plugin-compliance.json"))
            if not found:
                raise InputError(f"证据目录中没有 plugin-compliance.json：{path}")
            for item in found:
                files[item] = True
        elif path.is_file():
            files.setdefault(path, False)
        else:
            raise InputError(f"证据路径不存在：{path}")
    return list(files.items())


def _evidence_entry(
    item: Any, file: Path, *, strict: bool
) -> tuple[str, Evidence, str] | None:
    """解析 provenance 条目；返回 (包名, 证据, 原路径)。"""
    if not isinstance(item, dict):
        if strict:
            raise InputError(f"合规证据 provenance 条目无效：{file}")
        return None
    raw_path = item.get("path")
    if not isinstance(raw_path, str) or not raw_path:
        if strict:
            raise InputError(f"合规证据 provenance 缺少 path：{file}")
        return None
    filename = PurePosixPath(raw_path.replace("\\", "/")).name
    if not filename.endswith(".whl"):
        return None
    try:
        package, version, _, tags = parse_wheel_filename(filename)
    except ValueError as error:
        if strict:
            raise InputError(f"合规证据制品文件名无效：{filename}") from error
        return None
    package = canonicalize_name(package)
    package_name = item.get("package_name")
    if package_name is not None and canonicalize_name(str(package_name)) != package:
        if strict:
            raise InputError(f"合规证据发行名与文件名不一致：{filename}")
        return None
    raw_version = item.get("version")
    if raw_version is not None:
        try:
            parsed_version = Version(str(raw_version))
        except InvalidVersion as error:
            if strict:
                raise InputError(f"合规证据版本无效：{raw_version}") from error
            return None
        if parsed_version != version:
            if strict:
                raise InputError(f"合规证据版本与文件名不一致：{filename}")
            return None
    digest = item.get("wheel_sha256")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
        if strict:
            raise InputError(f"合规证据缺少 wheel SHA-256：{filename}")
        return None
    return (
        package,
        Evidence(filename, version, digest.lower(), frozenset(tags)),
        raw_path,
    )


def _report_failures(
    document: dict[str, Any], host_sha: str, sdk: Version
) -> tuple[list[tuple[str, str, str]], list[str]]:
    """检查单份当前平台报告；返回逐包问题 (包名, 状态, 原因) 与报告级错误。"""
    issues: list[tuple[str, str, str]] = []
    errors: list[str] = []
    if document.get("tool_error") is True or document.get("blocked") is True:
        errors.append("拒绝采用未通过的合规报告")
    stage_status = document.get("stage_status")
    if not isinstance(stage_status, dict):
        errors.append("合规证据缺少 stage_status")
        stage_status = {}
    for value in stage_status.values():
        if not isinstance(value, str):
            errors.append("合规证据 stage_status 的值必须是字符串")
            break
        if value in FAILED_STAGE_STATUS:
            errors.append("拒绝采用含失败或工具错误的合规报告")
            break
    if document.get("host_commit") != host_sha:
        errors.append("合规证据宿主提交与宿主不一致")
    try:
        evidence_sdk = Version(str(document.get("host_core_version")))
    except InvalidVersion:
        errors.append("合规证据缺少有效的 SDK")
        evidence_sdk = None
    if evidence_sdk is not None and evidence_sdk != sdk:
        errors.append(f"合规证据 SDK {evidence_sdk} 与实际 SDK {sdk} 不一致")
    if errors:
        return issues, errors
    for stage in REQUIRED_PASS_STAGES:
        if stage_status.get(stage) != "PASS":
            issues.append(("report", "pending", "evidence_incomplete"))
    runtime = stage_status.get("runtime")
    if runtime is not None and runtime not in ALLOWED_RUNTIME_STATUS:
        issues.append(("report", "failed", "evidence_check_failed"))
    if document.get("enforcement_mode") != "enforce-strict":
        issues.append(("report", "pending", "evidence_not_strict"))
    return issues, errors


def _load_evidence(
    paths: list[Path],
    host_sha: str,
    sdk: Version,
    platform_key: tuple[str, str, str],
    selection: Selection,
) -> tuple[
    dict[str, list[Evidence]],
    dict[str, tuple[str, str]],
    list[dict[str, str]],
]:
    collected: dict[str, list[Evidence]] = {}
    issues: dict[str, tuple[str, str]] = {}
    skipped: list[dict[str, str]] = []

    def note(package: str, status: str, reason: str) -> None:
        current = issues.get(package)
        if current is None or (status == "failed" and current[0] != "failed"):
            issues[package] = (status, reason)

    def report_packages(document: dict[str, Any], file: Path) -> set[str]:
        found: set[str] = set()
        provenance = document.get("provenance")
        if isinstance(provenance, list):
            for item in provenance:
                parsed = _evidence_entry(item, file, strict=False)
                if parsed is not None:
                    found.add(parsed[0])
        return found

    for file, from_directory in _evidence_files(paths):
        try:
            document = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            if not from_directory:
                raise InputError(f"无法读取合规证据 {file}：{error}") from error
            skipped.append({"file": str(file), "reason": f"invalid_json: {error}"})
            continue
        if not isinstance(document, dict):
            if not from_directory:
                raise InputError(f"合规证据格式无效：{file}")
            skipped.append({"file": str(file), "reason": "not_t04_report"})
            continue
        if "platform" not in document and "stage_status" not in document:
            if not from_directory:
                raise InputError(f"合规证据格式无效：{file}")
            skipped.append({"file": str(file), "reason": "not_t04_report"})
            continue
        try:
            evidence_platform = _platform_key(str(document.get("platform", "")))
        except (InvalidVersion, ValueError) as error:
            if not from_directory:
                raise InputError(f"合规证据缺少有效的平台：{file}") from error
            skipped.append({"file": str(file), "reason": "invalid_platform"})
            continue
        if evidence_platform != platform_key:
            if from_directory:
                # 多个平台共用一份证据目录：只采用当前平台的报告。
                continue
            raise InputError(f"合规证据平台与当前平台不一致：{file}")
        issues_for_report, errors = _report_failures(document, host_sha, sdk)
        packages = report_packages(document, file)
        if errors:
            message = f"{errors[0]}：{file}"
            if not from_directory:
                raise InputError(message)
            if any("宿主提交" in item or "SDK" in item for item in errors):
                for package in packages:
                    note(package, "pending", "evidence_stale")
            else:
                for package in packages:
                    note(package, "failed", "evidence_check_failed")
            skipped.append({"file": str(file), "reason": "; ".join(errors)})
            continue
        if issues_for_report:
            if not from_directory:
                _, _, reason = issues_for_report[0]
                raise InputError(f"合规证据未满足严格检查（{reason}）：{file}")
            for package, status, reason in issues_for_report:
                targets = packages if package == "report" else {package}
                for target in targets:
                    note(target, status, reason)
            continue
        provenance = document.get("provenance")
        if not isinstance(provenance, list):
            if not from_directory:
                raise InputError(f"合规证据缺少 provenance：{file}")
            skipped.append({"file": str(file), "reason": "missing_provenance"})
            continue
        coverage = document.get("artifact_coverage")
        for item in provenance:
            parsed = _evidence_entry(item, file, strict=not from_directory)
            if parsed is None:
                continue
            package, evidence, raw_path = parsed
            if package not in selection.packages:
                continue
            rules = coverage.get(raw_path) if isinstance(coverage, dict) else None
            valid_rules = (
                isinstance(rules, dict)
                and bool(rules)
                and all(
                    isinstance(name, str)
                    and isinstance(value, str)
                    and value
                    in (
                        ALLOWED_RUNTIME_STATUS
                        if name in RUNTIME_RULES
                        else ALLOWED_STATIC_COVERAGE
                    )
                    for name, value in rules.items()
                )
                and "PASS" in rules.values()
            )
            if not valid_rules:
                if not from_directory:
                    raise InputError(
                        "合规证据未满足严格检查（evidence_coverage_incomplete）："
                        f"{file}"
                    )
                note(package, "failed", "evidence_coverage_incomplete")
                continue
            collected.setdefault(package, []).append(evidence)
    return collected, issues, skipped


def _parse_baselines(values: list[str], selection: Selection) -> dict[str, Version]:
    baselines: dict[str, Version] = {}
    for raw in values:
        if raw.count("==") != 1:
            raise InputError(f"升级基线须为 package==version：{raw}")
        name, version_text = raw.split("==", 1)
        package = canonicalize_name(name.strip())
        try:
            version = Version(version_text.strip())
        except InvalidVersion as error:
            raise InputError(f"升级基线版本无效：{raw}") from error
        if not selection.is_plugin(package):
            raise InputError(f"升级基线只能对应插件，不能是共享库：{raw}")
        if package not in selection.packages:
            raise InputError(f"升级基线必须对应本次选中的包：{raw}")
        if package in baselines and baselines[package] != version:
            raise InputError(
                f"{package} 存在冲突的升级基线：{baselines[package]} 与 {version}"
            )
        baselines[package] = version
    return baselines


def _check_download_dir(path: Path | None) -> None:
    if path is None:
        return
    if path.exists():
        if not path.is_dir():
            raise InputError(f"下载目录不是目录：{path}")
        if any(path.iterdir()):
            raise InputError(f"下载目录必须为空：{path}")


def _check_release(host_root: Path, sdk: Version) -> None:
    version_file = host_root / "res/version.json"
    try:
        raw_version = json.loads(version_file.read_text(encoding="utf-8"))["version"]
        release_version = Version(to_pep440(str(raw_version)))
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise InputError(f"无法读取宿主发行版本 {version_file}：{error}") from error
    if release_version.is_devrelease:
        raise InputError(f"发行阶段不接受开发 SDK：{release_version}")
    if release_version != sdk:
        raise InputError(f"宿主发行版本 {release_version} 与实际 SDK {sdk} 不一致")


def load_context(args: argparse.Namespace) -> Context:
    """校验全部输入，失败时不触碰下载目录或报告文件。"""
    inventory = _load_manifest(args.manifest)
    selection = _parse_selection(inventory, args.package)
    host_root = args.host_root.resolve()
    if not host_root.is_dir():
        raise InputError(f"宿主目录不存在：{host_root}")
    try:
        host_sdk = source_core_version(host_root)
    except (CoreMetadataError, OSError) as error:
        raise InputError(f"无法读取宿主实际 SDK：{error}") from error
    if args.sdk:
        try:
            sdk = Version(args.sdk)
        except InvalidVersion as error:
            raise InputError(f"--sdk 无效：{args.sdk}") from error
        if sdk != host_sdk:
            raise InputError(f"--sdk {sdk} 与宿主实际 SDK {host_sdk} 不一致")
    else:
        sdk = host_sdk
    head = detect_host_commit(host_root)
    head = None if head == "unknown" else head
    if args.host_sha:
        host_sha = args.host_sha.lower()
        if not re.fullmatch(r"[0-9a-f]{40}", host_sha):
            raise InputError("--host-sha 必须为 40 位十六进制提交 SHA")
        if head is not None and head != host_sha:
            raise InputError(f"--host-sha {host_sha} 与宿主检出提交 {head} 不一致")
    elif head is not None:
        host_sha = head
    else:
        raise InputError("无法确定宿主提交，请传入 --host-sha")
    if args.stage == "release":
        _check_release(host_root, sdk)
    source = args.source
    parsed = urlparse(source)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise InputError(f"--source 必须是 HTTP(S) Simple 发行源：{source}")
    if parsed.username is not None or parsed.password is not None:
        raise InputError("--source 不能包含用户名或密码，请改用代理或环境变量")
    platform_key, current_tag = _current_platform()
    evidence, issues, skipped = _load_evidence(
        list(args.expected_digests), host_sha, sdk, platform_key, selection
    )
    baselines = _parse_baselines(list(args.upgrade_baseline), selection)
    _check_download_dir(args.download_dir)
    return Context(
        stage=args.stage,
        strict=args.require_complete or args.stage == "release",
        host_root=host_root,
        host_sha=host_sha,
        sdk=sdk,
        platform_key=platform_key,
        platform_tag=current_tag,
        source=source,
        manifest=args.manifest,
        selection=selection,
        evidence=evidence,
        evidence_issues=issues,
        skipped_reports=skipped,
        baselines=baselines,
        download_dir=args.download_dir,
        report_path=args.report,
        markdown_path=getattr(args, "markdown", None),
    )
