"""验收输入校验：宿主身份、SDK、平台、配套清单、证据摘要与升级基线。"""

from __future__ import annotations

import argparse
import json
import platform
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlparse

from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import InvalidVersion, Version

from app.plugin.runtime.core_version import CoreMetadataError, source_core_version
from app.utils.common.tools import to_pep440
from plugin_acceptance.common import Evidence, InputError, Inventory
from plugin_acceptance.wheel_manifest import load_inventory

DEFAULT_SOURCE = "https://pypi.org/simple/"
FAILED_STAGE_STATUS = frozenset({"FAIL", "tool_error"})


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
    inventory: Inventory
    evidence: dict[str, list[Evidence]]
    baselines: dict[str, Version]
    download_dir: Path | None
    report_path: Path | None


def _git_head(root: Path) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    sha = result.stdout.strip()
    if result.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", sha):
        return sha
    return None


def _current_platform() -> tuple[tuple[str, str, str], str]:
    version = Version(platform.python_version())
    system, machine = platform.system().lower(), platform.machine().lower()
    return (
        (f"{version.major}.{version.minor}", system, machine),
        f"{platform.python_version()}-{system}-{machine}",
    )


def _platform_key(raw: str) -> tuple[str, str, str]:
    parts = raw.split("-", 2)
    if len(parts) != 3 or not all(parts):
        raise ValueError(f"平台标识无效：{raw}")
    version = Version(parts[0])
    return (f"{version.major}.{version.minor}", parts[1].lower(), parts[2].lower())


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


def _evidence_entry(item: Any, file: Path) -> tuple[str, Evidence] | None:
    if not isinstance(item, dict):
        raise InputError(f"合规证据 provenance 条目无效：{file}")
    raw_path = item.get("path")
    if not isinstance(raw_path, str) or not raw_path:
        raise InputError(f"合规证据 provenance 缺少 path：{file}")
    filename = PurePosixPath(raw_path.replace("\\", "/")).name
    if not filename.endswith(".whl"):
        return None
    try:
        package, version, _, tags = parse_wheel_filename(filename)
    except ValueError as error:
        raise InputError(f"合规证据制品文件名无效：{filename}") from error
    package = canonicalize_name(package)
    package_name = item.get("package_name")
    if package_name is not None and canonicalize_name(str(package_name)) != package:
        raise InputError(f"合规证据发行名与文件名不一致：{filename}")
    raw_version = item.get("version")
    if raw_version is not None:
        try:
            if Version(str(raw_version)) != version:
                raise InputError(f"合规证据版本与文件名不一致：{filename}")
        except InvalidVersion as error:
            raise InputError(f"合规证据版本无效：{raw_version}") from error
    digest = item.get("wheel_sha256")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
        raise InputError(f"合规证据缺少 wheel SHA-256：{filename}")
    return package, Evidence(filename, version, digest.lower(), frozenset(tags))


def _read_evidence(
    file: Path,
    host_sha: str,
    sdk: Version,
    platform_key: tuple[str, str, str],
    *,
    skip_other_platform: bool,
) -> list[Any] | None:
    try:
        document = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise InputError(f"无法读取合规证据 {file}：{error}") from error
    if not isinstance(document, dict):
        raise InputError(f"合规证据格式无效：{file}")
    if document.get("tool_error") is True or document.get("blocked") is True:
        raise InputError(f"拒绝采用未通过的合规报告：{file}")
    stage_status = document.get("stage_status")
    if not isinstance(stage_status, dict):
        raise InputError(f"合规证据缺少 stage_status：{file}")
    for value in stage_status.values():
        if not isinstance(value, str):
            raise InputError(f"合规证据 stage_status 的值必须是字符串：{file}")
        if value in FAILED_STAGE_STATUS:
            raise InputError(f"拒绝采用含失败或工具错误的合规报告：{file}")
    if document.get("host_commit") != host_sha:
        raise InputError(f"合规证据宿主提交与宿主不一致：{file}")
    try:
        evidence_sdk = Version(str(document.get("host_core_version")))
        evidence_platform = _platform_key(str(document.get("platform", "")))
    except (InvalidVersion, ValueError) as error:
        raise InputError(f"合规证据缺少有效的 SDK 或平台：{file}") from error
    if evidence_sdk != sdk:
        raise InputError(f"合规证据 SDK {evidence_sdk} 与实际 SDK {sdk} 不一致：{file}")
    if evidence_platform != platform_key:
        if skip_other_platform:
            # 目录形式的证据批次可能同时含多个平台的 T04 报告，只采用当前平台的。
            return None
        raise InputError(f"合规证据平台与当前平台不一致：{file}")
    provenance = document.get("provenance")
    if not isinstance(provenance, list):
        raise InputError(f"合规证据缺少 provenance：{file}")
    return provenance


def _load_evidence(
    paths: list[Path],
    host_sha: str,
    sdk: Version,
    platform_key: tuple[str, str, str],
    packages: set[str],
) -> dict[str, list[Evidence]]:
    collected: dict[str, list[Evidence]] = {}
    for file, from_directory in _evidence_files(paths):
        entries = _read_evidence(
            file,
            host_sha,
            sdk,
            platform_key,
            skip_other_platform=from_directory,
        )
        if entries is None:
            continue
        for item in entries:
            parsed = _evidence_entry(item, file)
            if parsed is None:
                continue
            package, evidence = parsed
            if package in packages:
                collected.setdefault(package, []).append(evidence)
    return collected


def _parse_baselines(values: list[str], inventory: Inventory) -> dict[str, Version]:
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
        if package not in inventory.plugins:
            raise InputError(f"升级基线必须对应维护清单中的插件：{raw}")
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
    head = _git_head(host_root)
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
    platform_key, platform_tag = _current_platform()
    evidence = _load_evidence(
        list(args.expected_digests), host_sha, sdk, platform_key, inventory.packages()
    )
    baselines = _parse_baselines(list(args.upgrade_baseline), inventory)
    _check_download_dir(args.download_dir)
    return Context(
        stage=args.stage,
        strict=args.require_complete or args.stage == "release",
        host_root=host_root,
        host_sha=host_sha,
        sdk=sdk,
        platform_key=platform_key,
        platform_tag=platform_tag,
        source=source,
        inventory=inventory,
        evidence=evidence,
        baselines=baselines,
        download_dir=args.download_dir,
        report_path=args.report,
    )
