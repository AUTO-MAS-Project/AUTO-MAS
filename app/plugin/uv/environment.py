"""只读发行元数据及 RECORD 检查。"""

from __future__ import annotations

import importlib.metadata as metadata
import json
from pathlib import Path

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from app.plugin.errors import PluginError
from app.utils import get_logger

logger = get_logger("插件环境")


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


def check_legacy_installation(plugins_path: Path) -> Path | None:
    """迁移前只读检查旧安装现场。非空目录交给迁移方，未完成的交接禁止继续。"""
    root = plugins_path / "pypi"
    try:
        entries = {entry.name for entry in root.iterdir()}
    except FileNotFoundError:
        return None
    except OSError as error:
        raise PluginError(f"无法检查旧版插件目录 {root}：{error}") from error

    # 断电可能发生在目录换入与进度落盘之间，不能仅凭终态记录忽略备份。
    for name in entries:
        if name in {
            "site-packages.previous",
            "site-packages.failed",
            "site-packages.pending",
            "installation.tmp",
        } or name.startswith(".publish-"):
            raise PluginError(
                f"旧版插件安装仍有交接文件 {root / name}，请先核对并恢复旧环境"
            )

    record = root / "installation.json"
    if record.name in entries:
        try:
            state = json.loads(record.read_text(encoding="utf-8"))["progress"]["state"]
            if state not in ("waiting_restart", "applying", "failed", "succeeded"):
                raise ValueError(f"未知安装状态 {state!r}")
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise PluginError(
                f"旧版插件安装记录 {record} 损坏或不可读：{error}"
            ) from error
        if state in ("waiting_restart", "applying"):
            raise PluginError(
                f"旧版插件安装未完成（{state}），请先用旧版完成安装或恢复：{record}"
            )

    site = root / "site-packages"
    if site.name not in entries:
        return None
    try:
        return site if any(site.iterdir()) else None
    except OSError as error:
        raise PluginError(f"无法读取旧版插件环境 {site}：{error}") from error
