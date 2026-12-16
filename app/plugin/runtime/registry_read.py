"""T02 与 T06 共用的插件注册表只读检查。"""

from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any

import yaml
from packaging.utils import canonicalize_name
from packaging.version import Version

from app.plugin.runtime.legacy_game_config import PLUGINS
from app.plugin.types import CORE_DISTRIBUTION_NAME, CORE_PLUGIN_NAME


def game_config_owners(records: Iterable[tuple[str, object]]) -> dict[str, str]:
    """启动核对与在线、离线求解共用游戏归属。旧档尚未登记的类型才查历史映射。"""
    owners: dict[str, str] = {}
    for name, types in records:
        kind = types.get("game") if isinstance(types, Mapping) else None
        if name and isinstance(kind, str) and kind:
            owners.setdefault(kind, name)
    for name, _, kind, _ in PLUGINS.values():
        owners.setdefault(kind, name)
    return owners


def registry_infos(path: Path) -> Iterator[dict[str, Any]]:
    """缺少文件表示未登记，已存在的索引及正文须完整。"""
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return
    if not isinstance(document, dict) or not isinstance(document.get("order"), list):
        raise ValueError("无效的插件注册表索引")
    data = document.get("data")
    if not isinstance(data, dict):
        raise ValueError("无效的插件注册表数据")

    indexed: set[str] = set()
    for item in document["order"]:
        if not isinstance(item, dict):
            raise ValueError("无效的插件注册表索引项")
        uid = item.get("uid")
        if (
            not isinstance(uid, str)
            or item.get("type") != "PluginRecord"
            or uid in indexed
        ):
            raise ValueError("无效的插件注册表索引项")
        indexed.add(uid)
        entry = data.get(uid)
        if not isinstance(entry, dict) or not isinstance(entry.get("info"), dict):
            raise ValueError(f"注册表项 {uid} 缺少 info")
        yield entry["info"]
    if indexed != data.keys():
        raise ValueError("插件注册表正文与索引不一致")


def installed_release(info: dict[str, Any]) -> tuple[str, Version] | None:
    """发行插件含停用项，空来源表示尚未发现。核心 SDK 另行读取。"""
    source = info.get("source", "")
    if info.get("code_drift") == "package_removed" or source in ("", "local"):
        return None
    if source != "installed":
        raise ValueError("未知的插件注册来源")
    package = canonicalize_name(info["package_name"], validate=True)
    core = package == canonicalize_name(CORE_DISTRIBUTION_NAME)
    if core != (info["plugin_name"] == CORE_PLUGIN_NAME):
        raise ValueError("核心插件与发行包身份不一致")
    return None if core else (package, Version(info["version"]))
