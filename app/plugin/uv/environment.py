"""插件环境的候选安装、热发布与跨进程切换；旧环境保留至启动验证完成。"""

from __future__ import annotations

import csv
import importlib
import importlib.metadata as metadata
import io
import json
import os
import platform
import re
import shutil
import sys
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version
from pydantic import BaseModel, Field

from app.models.schema import PluginInstallation
from app.plugin.errors import PluginError
from app.utils import get_logger

logger = get_logger("插件环境")


class InstallationRecord(BaseModel):
    """保存切换基线和公开进度；磁盘位置始终由宿主计算。"""

    progress: PluginInstallation
    core_version: str
    host_constraints: list[str]
    baseline: dict[str, str]
    healthy_plugins: list[str] = Field(default_factory=list)
    local_sources: dict[str, str] = Field(default_factory=dict)
    previous_record: UUID | None = None
    # 为解开依赖一起升级的其他已装插件：规范化包名 → 新版本。
    co_upgraded: dict[str, str] = Field(default_factory=dict)
    # 候选目录通过完整性校验时的全部发行包快照：规范化包名 → 版本（供重启切换前复核）。
    staged_packages: dict[str, str] = Field(default_factory=dict)


def _infer_distribution_name_from_path(dist: metadata.Distribution) -> str:
    """元数据不可读时从 dist-info / egg-info 目录名推断规范化包名。"""
    raw_path = getattr(dist, "_path", None)
    if raw_path is None:
        return "<unknown>"
    dir_name = Path(str(raw_path)).name
    for suffix in (".dist-info", ".egg-info"):
        if dir_name.endswith(suffix):
            stem = dir_name[: -len(suffix)]
            pkg_part = stem.split("-", 1)[0].strip()
            if pkg_part:
                return canonicalize_name(pkg_part)
    return dir_name


def scan_distributions(
    directory: Path,
) -> tuple[dict[str, metadata.Distribution], dict[str, str]]:
    """逐包扫描指定环境中的发行包，统一校验包名与 PEP 440 版本，返回 (有效包映射, 损坏/非法包→原因映射)。"""
    from app.plugin.types import CORE_DISTRIBUTION_NAME

    core_canon = canonicalize_name(CORE_DISTRIBUTION_NAME)
    valid: dict[str, metadata.Distribution] = {}
    unreadable: dict[str, str] = {}
    for dist in metadata.distributions(path=[str(directory)]):
        try:
            raw_name = dist.name
            raw_version = dist.version
            if raw_name is None or raw_version is None:
                raise ValueError("缺少 Name 或 Version")
            canon = canonicalize_name(raw_name)
            Requirement(canon)
            Version(raw_version)
        except (
            OSError,
            UnicodeError,
            ValueError,
            InvalidVersion,
            InvalidRequirement,
        ) as error:
            inferred = _infer_distribution_name_from_path(dist)
            if inferred != core_canon:
                detail = f"{getattr(dist, '_path', '<unknown>')}: {error}"
                unreadable[inferred] = detail
                logger.warning(
                    "跳过元数据损坏或版本非法的发行包 {}：{}", inferred, detail
                )
            continue
        if canon != core_canon:
            valid[canon] = dist
    return valid, unreadable


def distributions(directory: Path) -> dict[str, metadata.Distribution]:
    """读取指定环境中的实际可读发行包，排除宿主合成的 SDK。"""
    valid, _ = scan_distributions(directory)
    return valid


def read_record_files(
    dist: metadata.Distribution,
    root: Path,
    *,
    package_name: str | None = None,
    verify_exists: bool = False,
) -> list[Path]:
    """直接读取并校验发行包的原始 RECORD 文件清单，返回位于 ``root`` 内的相对路径列表。

    不依赖 ``importlib.metadata.Distribution.files``，避免 Python 3.12+ 过滤缺失文件，
    或因大小/列数/编码损坏抛出未受控的 ``ValueError`` / ``TypeError`` / ``csv.Error``。
    """
    label = package_name or _infer_distribution_name_from_path(dist)
    raw_dist_path = getattr(dist, "_path", None)
    if raw_dist_path is None:
        raise PluginError(
            f"发行包 {label} 缺少元数据目录，无法读取文件清单（RECORD）",
            payload={"package": label},
        )
    root_resolved = root.resolve()
    record_path = Path(str(raw_dist_path)) / "RECORD"
    if not record_path.is_file():
        raise PluginError(
            f"发行包 {label} 缺少文件清单（RECORD）",
            payload={"package": label},
        )
    try:
        record_resolved = record_path.resolve()
    except OSError as error:
        raise PluginError(
            f"发行包 {label} 的文件清单（RECORD）路径不可解析：{error}",
            payload={"package": label},
        ) from error
    if not record_resolved.is_relative_to(root_resolved):
        raise PluginError(
            f"发行包 {label} 的文件清单（RECORD）越出插件目录",
            payload={"package": label},
        )
    try:
        raw_text = record_resolved.read_bytes().decode("utf-8")
    except (OSError, UnicodeError) as error:
        raise PluginError(
            f"发行包 {label} 的文件清单（RECORD）损坏或不可读：{error}",
            payload={"package": label},
        ) from error
    if "\x00" in raw_text:
        raise PluginError(
            f"发行包 {label} 的文件清单（RECORD）包含非法空字节",
            payload={"package": label},
        )
    try:
        rows = list(
            csv.reader(io.StringIO(raw_text, newline=""), delimiter=",", quotechar='"')
        )
    except csv.Error as error:
        raise PluginError(
            f"发行包 {label} 的文件清单（RECORD）CSV 格式损坏：{error}",
            payload={"package": label},
        ) from error

    files: list[Path] = []
    for line_no, row in enumerate(rows, start=1):
        if not row:
            continue
        if len(row) != 3:
            raise PluginError(
                f"发行包 {label} 的文件清单（RECORD）第 {line_no} 行列数无效（应为 3 列，实际 {len(row)} 列）",
                payload={"package": label, "line": line_no},
            )
        rel_raw, hash_spec, size_str = row
        if not rel_raw.strip() or "\n" in rel_raw or "\r" in rel_raw:
            raise PluginError(
                f"发行包 {label} 的文件清单（RECORD）第 {line_no} 行文件路径无效",
                payload={"package": label, "line": line_no},
            )
        if hash_spec:
            algo, sep, digest = hash_spec.partition("=")
            if (
                not sep
                or not algo
                or not digest
                or any(ch.isspace() for ch in hash_spec)
            ):
                raise PluginError(
                    f"发行包 {label} 的文件清单（RECORD）第 {line_no} 行校验摘要格式无效：{hash_spec!r}",
                    payload={"package": label, "line": line_no},
                )
        if size_str and not (size_str.isascii() and size_str.isdigit()):
            raise PluginError(
                f"发行包 {label} 的文件清单（RECORD）第 {line_no} 行文件大小字段无效：{size_str!r}",
                payload={"package": label, "line": line_no},
            )

        normalized_rel = rel_raw.replace("\\", "/")
        raw_path = Path(rel_raw)
        norm_path = Path(normalized_rel)
        if (
            normalized_rel.startswith("/")
            or normalized_rel.endswith("/")
            or raw_path.is_absolute()
            or norm_path.is_absolute()
            or raw_path.drive != ""
            or norm_path.drive != ""
        ):
            raise PluginError(
                f"发行包 {label} 的文件清单（RECORD）第 {line_no} 行包含非法绝对或目录路径：{rel_raw}",
                payload={"package": label, "line": line_no, "file": rel_raw},
            )
        try:
            resolved = (root_resolved / norm_path).resolve()
        except OSError as error:
            raise PluginError(
                f"发行包 {label} 的文件清单（RECORD）第 {line_no} 行路径不可解析：{error}",
                payload={"package": label, "line": line_no, "file": rel_raw},
            ) from error
        if not resolved.is_relative_to(root_resolved):
            raise PluginError(
                f"发行包 {label} 的文件清单（RECORD）第 {line_no} 行路径越出插件目录：{rel_raw}",
                payload={"package": label, "line": line_no, "file": rel_raw},
            )
        if verify_exists and not resolved.is_file():
            raise PluginError(
                f"发行包 {label} 缺少清单声明文件：{rel_raw}",
                payload={"package": label, "file": rel_raw},
            )
        files.append(resolved.relative_to(root_resolved))

    if not files:
        raise PluginError(
            f"发行包 {label} 的文件清单（RECORD）为空",
            payload={"package": label},
        )
    return files


def verify_staged_integrity(
    staged: Path,
    *,
    expected_versions: Mapping[str, str] | None = None,
    required_packages: Collection[str] = (),
) -> dict[str, metadata.Distribution]:
    """核验即将发布或切换的候选目录完整性（与合规档位无关）。

    逐项确认：
    1. 候选目录不存在元数据损坏、缺失或 PEP 440 版本非法的发行包；
    2. 本批应保留、应新增、应更新的包全部存在且版本符合预期；
    3. 每个候选发行包的原始 RECORD 文件清单格式合法，且清单声明的目录内文件均实际存在。
    """
    valid, unreadable = scan_distributions(staged)
    if unreadable:
        raise PluginError(
            f"候选插件目录存在元数据损坏或版本非法的发行包：{'、'.join(sorted(unreadable))}",
            payload={"unreadable": dict(unreadable)},
        )

    missing: list[str] = []
    mismatched: list[str] = []
    for raw_pkg in sorted({canonicalize_name(p) for p in required_packages if p}):
        if raw_pkg not in valid:
            missing.append(raw_pkg)
    if expected_versions:
        for raw_pkg, expected_ver in sorted(expected_versions.items()):
            canon = canonicalize_name(raw_pkg)
            dist = valid.get(canon)
            if dist is None:
                if canon not in missing:
                    missing.append(canon)
                continue
            try:
                if Version(dist.version) != Version(expected_ver):
                    mismatched.append(f"{canon} ({dist.version} != {expected_ver})")
            except InvalidVersion:
                mismatched.append(f"{canon} ({dist.version})")
    if missing:
        raise PluginError(
            f"候选插件目录缺少预期发行包：{'、'.join(missing)}",
            payload={"missing": missing},
        )
    if mismatched:
        raise PluginError(
            f"候选插件目录发行版本与交易预期不一致：{'、'.join(mismatched)}",
            payload={"mismatched": mismatched},
        )

    for name, dist in sorted(valid.items()):
        read_record_files(dist, staged, package_name=name, verify_exists=True)
    return valid


def effective_core_version(version: str | None = None) -> str:
    """返回插件依赖求解与本地注册使用的宿主 SDK 版本。

    生产环境严格沿用发行版本号；开发源码环境处于下一目标版本开发周期中，
    默认将当前预发布号顺延一版（如 v5.10.0-beta.1 -> v5.10.0-beta.2），
    正式号顺延下一小版本预发布号，并支持通过 AUTO_MAS_DEV_CORE_VERSION 显式覆写。
    """
    from app.core import Config
    from app.utils.common.environment import is_development_environment

    raw = Config.VERSION if version is None else version
    if not is_development_environment():
        return raw
    override = os.environ.get("AUTO_MAS_DEV_CORE_VERSION", "").strip()
    if override:
        return override
    beta = re.fullmatch(r"(v?\d+\.\d+\.\d+)-beta\.(\d+)", raw)
    if beta:
        return f"{beta.group(1)}-beta.{int(beta.group(2)) + 1}"
    release = re.fullmatch(r"(v?)(\d+)\.(\d+)\.(\d+)", raw)
    if release:
        return (
            f"{release.group(1)}{release.group(2)}.{int(release.group(3)) + 1}.0-beta.1"
        )
    return raw


def environment_fingerprint(
    target: Path, *, targets: list[str], pins: list[str]
) -> dict[str, Any]:
    """计算本地环境的依赖、发行包和源码声明快照。"""
    return {
        "core": effective_core_version(),
        "python": platform.python_version(),
        "platform": sys.platform,
        "host": pins,
        "plugins": targets,
        "installed": {
            name: dist.version for name, dist in distributions(target).items()
        },
        "sources": {
            item: (Path(item) / "pyproject.toml").read_text(encoding="utf-8")
            for item in targets
            if (Path(item) / "pyproject.toml").is_file()
        },
    }


def write_environment_fingerprint(target: Path, fingerprint: dict[str, Any]) -> None:
    """原子记录已经完成依赖求解的环境，供后续启动验证。"""
    marker = target.parent / "environment.json"
    pending = marker.with_suffix(".tmp")
    pending.write_text(json.dumps(fingerprint, ensure_ascii=False), encoding="utf-8")
    pending.replace(marker)


def read_quarantine(target: Path) -> set[str] | None:
    """读取等待重试的已隔离发行包；文件损坏时记录告警、保留原文件并返回 None。"""
    marker = target.parent / "quarantined.json"
    if not marker.is_file():
        return set()
    try:
        packages = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        logger.warning(
            "插件隔离记录 {} 损坏（{}），已保留原文件供排查并暂停本轮自动恢复",
            marker,
            error,
        )
        return None
    if not isinstance(packages, list) or not all(
        isinstance(package, str) for package in packages
    ):
        logger.warning(
            "插件隔离记录 {} 格式无效，已保留原文件供排查并暂停本轮自动恢复",
            marker,
        )
        return None
    return {canonicalize_name(package) for package in packages}


def preserve_corrupt_quarantine(target: Path) -> Path | None:
    """将损坏的 quarantined.json 另存备份供排查，绝不覆盖已有备份。"""
    marker = target.parent / "quarantined.json"
    if not marker.is_file():
        return None
    backup = target.parent / "quarantined.corrupt.json"
    index = 1
    while backup.exists():
        backup = target.parent / f"quarantined.corrupt.{index}.json"
        index += 1
    marker.replace(backup)
    logger.warning("已将损坏的插件隔离记录另存为 {}", backup)
    return backup


def write_quarantine(target: Path, packages: set[str]) -> None:
    """原子保存隔离记录，全部恢复或卸载后清理记录。"""
    marker = target.parent / "quarantined.json"
    if not packages:
        marker.unlink(missing_ok=True)
        return
    pending = marker.with_suffix(".tmp")
    pending.write_text(json.dumps(sorted(packages)), encoding="utf-8")
    pending.replace(marker)


def distribution_name(dist: metadata.Distribution) -> str | None:
    """规范化的发行名；缺或损坏 METADATA 的 dist-info 记一条警告后跳过。"""
    try:
        name = dist.name
    except (OSError, UnicodeError, ValueError) as error:
        logger.warning(
            "跳过无法读取名称的元数据 {}：{}",
            getattr(dist, "_path", "<unknown>"),
            error,
        )
        return None
    if name is None:
        logger.warning(
            "跳过缺少发行名称的元数据：{}", getattr(dist, "_path", "<unknown>")
        )
        return None
    return canonicalize_name(name)


def read_installation() -> InstallationRecord | None:
    """读取最近一次安装的持久进度，重启期间也可重复查询。"""
    from .ops import site_dir

    path = site_dir(activate=False).parent / "installation.json"
    if not path.is_file():
        return None
    return InstallationRecord.model_validate_json(path.read_text(encoding="utf-8"))


def write_installation(record: InstallationRecord) -> None:
    """原子保存安装进度，避免中断留下半份重启交接记录。"""
    from .ops import site_dir

    path = site_dir(activate=False).parent / "installation.json"
    pending = path.with_suffix(".tmp")
    pending.write_text(record.model_dump_json(), encoding="utf-8")
    pending.replace(path)


def ensure_writable() -> None:
    """等待重启或尚有恢复原件时拒绝另一轮装卸，防止覆盖交接所有权。"""
    from .ops import site_dir

    record = read_installation()
    if record is None:
        return
    target = site_dir(activate=False)
    if record.progress.state in {"waiting_restart", "applying"} or (
        record.progress.state == "failed"
        and (
            target.with_suffix(".previous").exists()
            or (target.parent / f".publish-{record.progress.installationId}").exists()
        )
    ):
        raise PluginError("已有插件安装等待重启或恢复，请先重启后端完成该操作")


def preserve_local_packages(target: Path, prepared: Path) -> None:
    """保留被本地源码覆盖的发行副本，不允许候选包覆盖其文件。"""
    from app.core import Config
    from app.plugin.types import CORE_PLUGIN_NAME

    packages = {
        canonicalize_name(record.info.package_name)
        for record in Config.plugin_registry.values()
        if record.info.source == "local"
        and record._project_dir is not None
        and record.info.plugin_name != CORE_PLUGIN_NAME
    }
    for name, distribution in distributions(target).items():
        if name not in packages:
            continue
        for relative in read_record_files(
            distribution, target, package_name=name, verify_exists=True
        ):
            source = target / relative
            destination = prepared / relative
            if destination.exists():
                raise PluginError(f"本地源码的发行副本与新环境文件冲突：{relative}")
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)


def preserve_installed_packages(
    target: Path, prepared: Path, packages: Collection[str]
) -> None:
    """将已验证兼容的在线发行包闭包复制到候选目录，已有同版本时跳过、版本冲突则拒绝。"""
    wanted = {canonicalize_name(pkg) for pkg in packages}
    if not wanted:
        return
    current = distributions(target)
    proposed = distributions(prepared)
    for name in sorted(wanted):
        distribution = current.get(name)
        if distribution is None:
            raise PluginError(f"在线环境缺少待保留的发行包：{name}")
        existing = proposed.get(name)
        if existing is not None:
            if existing.version == distribution.version:
                continue
            raise PluginError(
                f"待保留的在线发行包与候选版本冲突：{name} ({distribution.version} vs {existing.version})"
            )
        for relative in read_record_files(
            distribution, target, package_name=name, verify_exists=True
        ):
            source = target / relative
            destination = prepared / relative
            if destination.exists():
                raise PluginError(f"待保留的在线发行包与候选环境文件冲突：{relative}")
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)


def changed_loaded_dependencies(
    prepared: Path, replacing: str, *, shared_environment_in_use: bool = False
) -> list[str]:
    """在线共享依赖有外部读者时，保护它们可延迟导入的已装发行包。"""
    from .ops import site_dir

    current_root = site_dir(activate=False)
    current = distributions(current_root)
    proposed = distributions(prepared)
    loaded = {
        Path(file).resolve()
        for module in tuple(sys.modules.values())
        if (file := getattr(module, "__file__", None)) is not None
    }
    restart = []
    replacing = canonicalize_name(replacing)
    for name, distribution in current.items():
        other = proposed.get(name)
        if (
            name != replacing
            and other is not None
            and other.version == distribution.version
        ):
            continue
        if shared_environment_in_use:
            restart.append(name)
            continue
        if name == replacing:
            # 插件自身由既有生命周期重载；已加载的原生扩展仍须交给新进程。
            # 若在线旧版清单损坏，无法确认原生扩展加载状态，保守要求重启切换。
            try:
                files = read_record_files(
                    distribution, current_root, package_name=name, verify_exists=False
                )
            except PluginError:
                restart.append(name)
                continue
            if not any(
                str(path).casefold().endswith((".pyd", ".so", ".dll")) for path in files
            ):
                continue
        else:
            files = read_record_files(
                distribution, current_root, package_name=name, verify_exists=False
            )
        if any((current_root / relative).resolve() in loaded for relative in files):
            restart.append(name)
    return restart


def _remove_empty_parents(root: Path, files: set[Path]) -> None:
    """清除已删除文件的空父目录，避免残留空 dist-info 被识别为发行包。"""
    directories = {
        root / parent
        for path in files
        for parent in path.parents
        if parent != Path(".")
    }
    for directory in sorted(
        directories, key=lambda path: len(path.parts), reverse=True
    ):
        if directory.is_dir() and next(directory.iterdir(), None) is None:
            directory.rmdir()


def _clear_bytecode(root: Path, files: set[Path]) -> None:
    """清除变更模块的字节码，防止同时间戳和文件长度使旧代码被再次复用。"""
    for relative in files:
        if relative.suffix != ".py":
            continue
        directory = root / relative.parent / "__pycache__"
        for cache in directory.glob(f"{relative.stem}.*.pyc"):
            cache.unlink(missing_ok=True)
        if directory.is_dir() and next(directory.iterdir(), None) is None:
            directory.rmdir()


def publish_hot(
    prepared: Path,
    replacing: str,
    *,
    required_packages: Collection[str] = (),
    expected_versions: Mapping[str, str] | None = None,
) -> None:
    """只替换发生变化的发行包；文件发布失败时恢复原件，未变化的已加载库不动。"""
    from .ops import site_dir

    target = site_dir()
    current = distributions(target)
    proposed = verify_staged_integrity(
        prepared,
        expected_versions=expected_versions,
        required_packages={canonicalize_name(replacing), *required_packages},
    )
    changed = {
        name
        for name in current.keys() | proposed.keys()
        if name == canonicalize_name(replacing)
        or name not in current
        or name not in proposed
        or current[name].version != proposed[name].version
    }
    old_files: set[Path] = set()
    new_files: set[Path] = set()
    for packages, root, paths, check_exists in (
        (current, target, old_files, False),
        (proposed, prepared, new_files, True),
    ):
        for name in changed & packages.keys():
            distribution = packages[name]
            for relative in read_record_files(
                distribution, root, package_name=name, verify_exists=check_exists
            ):
                if (root / relative).is_file():
                    paths.add(relative)
    # 先备份全部原件，任何备份失败均不改变在线环境。
    record = read_installation()
    assert record is not None
    backup = target.parent / f".publish-{record.progress.installationId}"
    original = backup / "original"
    for relative in old_files:
        destination = original / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(target / relative, destination)
    fresh = backup / "new"
    fresh.mkdir(parents=True, exist_ok=True)
    for relative in new_files:
        destination = fresh / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(prepared / relative, destination)
    manifest = backup / "files.json"
    temporary_manifest = manifest.with_suffix(".tmp")
    temporary_manifest.write_text(
        json.dumps(
            {
                "old": [str(path) for path in old_files],
                "new": [str(path) for path in new_files],
            }
        ),
        encoding="utf-8",
    )
    temporary_manifest.replace(manifest)
    try:
        for relative in sorted(new_files):
            destination = target / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            (fresh / relative).replace(destination)
        for relative in old_files - new_files:
            (target / relative).unlink(missing_ok=True)
        _clear_bytecode(target, old_files | new_files)
        _remove_empty_parents(target, old_files - new_files)
    except BaseException:
        restore_hot(record)
        raise
    importlib.invalidate_caches()
    metadata.MetadataPathFinder.invalidate_caches()
    (target.parent / "environment.json").unlink(missing_ok=True)


def restore_hot(record: InstallationRecord) -> bool:
    """恢复未确认的热发布；恢复失败时保留全部原件，下次启动继续处理。"""
    from .ops import site_dir

    target = site_dir(activate=False)
    backup = target.parent / f".publish-{record.progress.installationId}"
    manifest = backup / "files.json"
    if not manifest.is_file():
        if backup.exists():
            # 恢复清单尚未提交时在线文件还没有变化，只需回收未完成的备份。
            shutil.rmtree(backup)
        return False
    files = json.loads(manifest.read_text(encoding="utf-8"))
    old, new = ({Path(path) for path in files[key]} for key in ("old", "new"))
    # 恢复清单也是文件输入，所有目标必须仍位于插件环境与原件目录内。
    for relative in old | new:
        (target / relative).resolve().relative_to(target.resolve())
        (backup / "original" / relative).resolve().relative_to(
            (backup / "original").resolve()
        )
    for relative in new - old:
        (target / relative).unlink(missing_ok=True)
    for relative in old:
        source = backup / "original" / relative
        destination = target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.is_file() and destination.read_bytes() == source.read_bytes():
            continue
        shutil.copy2(source, destination)
    _clear_bytecode(target, old | new)
    _remove_empty_parents(target, new - old)
    shutil.rmtree(backup)
    importlib.invalidate_caches()
    metadata.MetadataPathFinder.invalidate_caches()
    return True


def in_managed_operation() -> bool:
    """判断当前启动是否由 T08 操作接管，包括回退恢复。"""
    return bool(os.getenv("AUTO_MAS_OPERATION_ID"))


def active_plugin_discovery_mode() -> Literal["managed_venv", "legacy_site"]:
    """启动验证扫描候选 venv，恢复和普通启动按已结案的基线选择发现范围。"""
    if in_managed_operation() and not os.getenv("AUTO_MAS_RESTORE_MANIFEST"):
        return "managed_venv"
    prefix = Path(sys.prefix).resolve()
    if prefix.name != "venv" or prefix.parent.name != "runtime":
        return "legacy_site"
    app_root_override = os.getenv("AUTO_MAS_APP_ROOT")
    app_root = (
        Path(app_root_override).resolve() if app_root_override else prefix.parent.parent
    )
    if prefix != app_root / "runtime" / "venv":
        return "legacy_site"
    env_state = prefix.parent / "state" / "environment.json"
    try:
        env_data = json.loads(env_state.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "legacy_site"
    if not isinstance(env_data, dict) or env_data.get("status") != "ready_to_start":
        return "legacy_site"
    ops_dir = app_root / "runtime-state" / "operations"
    candidates: list[Path] = []
    active_file = ops_dir / "active.json"
    if active_file.is_file():
        candidates.append(active_file)
    history_dir = ops_dir / "history"
    if history_dir.is_dir():
        candidates.extend(
            p for p in history_dir.iterdir() if p.suffix == ".json" and p.is_file()
        )
    for entry in candidates:
        try:
            record = json.loads(entry.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (
            isinstance(record, dict)
            and record.get("stage") == "completed"
            and record.get("status") == "ready"
        ):
            return "managed_venv"
    return "legacy_site"


async def apply_pending() -> bool:
    """新进程首次导入前切换候选；上次启动未确认成功时恢复旧环境。"""
    if in_managed_operation() or active_plugin_discovery_mode() == "managed_venv":
        return False

    from app.core import Config

    from .ops import site_dir
    from .precheck import host_constraints, plugin_targets

    record = read_installation()
    if record is None or record.progress.state == "succeeded":
        return False
    target = site_dir(activate=False)
    previous = target.with_suffix(".previous")
    pending = target.with_suffix(".pending")
    if record.progress.state in {"applying", "failed"}:
        restored = restore_hot(record)
        if previous.exists():
            failed = target.with_suffix(".failed")
            if failed.exists():
                shutil.rmtree(failed)
            target.rename(failed)
            previous.rename(target)
            importlib.invalidate_caches()
            metadata.MetadataPathFinder.invalidate_caches()
            (target.parent / "environment.json").unlink(missing_ok=True)
            restored = True
        if restored and record.previous_record is None:
            created = Config.plugin_registry.by_name(record.progress.pluginName)
            if (
                created is not None
                and created.info.source == "installed"
                and canonicalize_name(created.info.package_name)
                == canonicalize_name(record.progress.packageName)
            ):
                Config.plugin_registry.remove(created.uid)
                await Config.plugin_registry.commit()
        record.progress.state = "failed"
        record.progress.message = "插件环境启动未完成，已保留原环境，请检查后重试"
        write_installation(record)
        return False
    actual = {name: dist.version for name, dist in distributions(target).items()}
    current_sources = {
        str(project.resolve()): project.read_text(encoding="utf-8")
        for item in plugin_targets(
            Config.plugin_registry.values(),
            replacing=record.progress.packageName,
            installed_path=target,
        )
        if (project := Path(item) / "pyproject.toml").is_file()
    }
    current_plugin = Config.plugin_registry.by_name(record.progress.pluginName)
    if (
        effective_core_version() != record.core_version
        or host_constraints() != record.host_constraints
        or actual != record.baseline
        or current_sources != record.local_sources
        or (
            current_plugin is not None
            and current_plugin.info.source == "local"
            and current_plugin._project_dir is not None
        )
        or not pending.is_dir()
        or any(
            not Path(path).is_file()
            or Path(path).read_text(encoding="utf-8") != declaration
            for path, declaration in record.local_sources.items()
        )
    ):
        record.progress.state = "failed"
        record.progress.message = "插件环境已变化，候选安装已停止，请重新安装"
        write_installation(record)
        return False
    # 重启接管换目录前必须复核 .pending 自身完整性（与合规档位无关），
    # 防止进入等待重启后候选目录损坏仍被换入在线目录导致启动中断。
    expected_pending: dict[str, str] = (
        dict(record.staged_packages)
        if record.staged_packages
        else {
            canonicalize_name(record.progress.packageName): record.progress.version,
            **{canonicalize_name(pkg): ver for pkg, ver in record.co_upgraded.items()},
        }
    )
    required_pending = {
        canonicalize_name(record.progress.packageName),
        *expected_pending.keys(),
        *(
            canonicalize_name(plugin.info.package_name)
            for plugin in Config.plugin_registry.values()
            if plugin.info.source == "installed"
            and plugin.info.package_name
            and canonicalize_name(plugin.info.package_name) in actual
        ),
    }
    try:
        verify_staged_integrity(
            pending,
            expected_versions=expected_pending,
            required_packages=required_pending,
        )
    except PluginError as error:
        logger.warning(
            "等待重启的候选插件目录完整性校验失败，已取消本次切换并继续使用原环境：{}",
            error,
        )
        record.progress.state = "failed"
        record.progress.message = (
            f"候选插件目录已损坏或不完整，已取消本次切换并保留原环境：{error}"
        )
        write_installation(record)
        return False
    if previous.exists():
        shutil.rmtree(previous)
    # 先写切换意图：任意一步中断，下一次启动都按旧环境恢复。
    record.progress.state = "applying"
    write_installation(record)
    target.rename(previous)
    try:
        pending.rename(target)
    except OSError:
        previous.rename(target)
        raise
    importlib.invalidate_caches()
    metadata.MetadataPathFinder.invalidate_caches()
    (target.parent / "environment.json").unlink(missing_ok=True)
    return True


def finish_installation(held_back: Collection[str] = ()) -> None:
    """在插件完成加载和启用后确认安装；故障保留旧环境供下次启动恢复。

    ``held_back``：版本低于存量配置要求、这一轮有意不启用的插件，不按启用意图判断。
    """
    if in_managed_operation() or active_plugin_discovery_mode() == "managed_venv":
        return

    from app.core import Config
    from app.plugin.types import PluginState

    from .ops import site_dir
    from .precheck import plugin_targets

    record = read_installation()
    if record is None or record.progress.state != "applying":
        return
    for name in {record.progress.pluginName, *record.healthy_plugins}:
        if name in held_back:
            continue
        plugin = Config.plugin_registry.by_name(name)
        # pre_enable 失败会保留 disabled；只有达到用户保存的启用意图才算新环境可用。
        if plugin is None or plugin.info.state != (
            PluginState.ENABLED if plugin.info.enabled else PluginState.DISABLED
        ):
            record.progress.state = "failed"
            record.progress.message = "新插件环境加载失败，下次启动将恢复原环境"
            write_installation(record)
            raise PluginError(record.progress.message)
    target = site_dir(activate=False)
    if effective_core_version() == record.core_version:
        try:
            targets = plugin_targets(
                Config.plugin_registry.values(), installed_path=target
            )
            fingerprint = environment_fingerprint(
                target, targets=targets, pins=record.host_constraints
            )
            current_sources = {
                str((Path(path) / "pyproject.toml").resolve()): content
                for path, content in fingerprint["sources"].items()
            }
            if current_sources == record.local_sources:
                write_environment_fingerprint(target, fingerprint)
        except (OSError, PluginError) as error:
            logger.warning(f"插件环境记录暂未保存，下次启动将重新检查依赖：{error}")
    record.progress.state = "succeeded"
    record.progress.message = None
    write_installation(record)
    previous = target.with_suffix(".previous")
    backup = previous.parent / f".publish-{record.progress.installationId}"
    for directory in (previous, backup):
        if not directory.exists():
            continue
        try:
            shutil.rmtree(directory)
        except OSError:
            logger.warning("旧插件环境暂未清理，下次启动继续回收")
