#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team
#
#   This file is part of AUTO-MAS.
#
#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of
#   the License, or (at your option) any later version.
#
#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty
#   of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See
#   the GNU Affero General Public License for more details.
#
#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.

"""
OK-NTE 配置文件 Schema 定义

半自动模式：
- 字段名 / 类型从 JSON 配置文件值自动推断
- 中文标签从 OK-NTE 安装目录的 .po / .mo / .ts 自动加载
- 仅下拉 / 多选的可选项列表需在此手工维护
"""

from __future__ import annotations

import json
import os
from copy import deepcopy
from itertools import islice
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from time import sleep
from typing import Any
from xml.etree import ElementTree

from app.utils import get_logger, update_files
from app.utils import i18n as _utils_i18n

logger = get_logger("OK-NTE 配置 Schema")

# ─── OK-NTE 翻译文件自动加载 ─────────────────────────────────────────────────

_OKNTE_CONFIG_WRITE_LOCK = Lock()


def _parse_po_file(po_path: Path) -> dict[str, str]:
    """解析 .po 翻译文件，返回 {msgid: msgstr} 映射。"""
    try:
        return _utils_i18n.parse_po(po_path)
    except Exception as e:
        logger.warning(f"解析 OK-NTE 翻译文件失败，选项将显示英文: {po_path} ({e})")
        return {}


def _parse_mo_file(mo_path: Path) -> dict[str, str]:
    """解析 .mo 编译翻译文件，返回 {msgid: msgstr} 映射。"""
    labels = _utils_i18n.parse_mo(mo_path)
    if not labels:
        logger.warning(f"解析 OK-NTE 翻译文件失败，选项将显示英文: {mo_path}")
    return labels


def _parse_ts_file(ts_path: Path) -> dict[str, str]:
    """解析 Qt .ts 翻译文件（ok-script 框架级翻译）。"""
    labels: dict[str, str] = {}
    try:
        root = ElementTree.parse(str(ts_path)).getroot()
        for message in root.iter("message"):
            source = message.find("source")
            translation = message.find("translation")
            if (
                source is not None
                and translation is not None
                and source.text
                and translation.text
                and translation.attrib.get("type") != "unfinished"
            ):
                labels[source.text] = translation.text
    except Exception as e:
        logger.warning(f"解析 ok-script 翻译文件失败，选项将显示英文: {ts_path} ({e})")
    return labels


def _translation_candidates(root: Path) -> tuple[list[Path], list[Path]]:
    """按优先级返回 gettext 与 ok-script 框架 .ts 翻译文件候选路径。"""
    app_root = root / "data" / "apps" / "ok-nte"
    gettext_candidates: list[Path] = []
    ts_candidates: list[Path] = []
    # 冻结包资源在本体旁和 _internal 中；源码安装保留 repo / working 两处。
    for base in (root, app_root / "working", app_root / "repo"):
        for resource_root in (base, base / "_internal"):
            lc_messages = resource_root / "i18n" / "zh_CN" / "LC_MESSAGES"
            gettext_candidates.append(lc_messages / "ok.mo")
            gettext_candidates.append(lc_messages / "ok.po")
            for framework_dir in ("ok/gui/i18n", "ok/ui/qt/i18n"):
                ts_candidates.append(resource_root / framework_dir / "zh_CN.ts")
    return gettext_candidates, ts_candidates


def _file_state(path: Path) -> tuple[Path, int | None, int | None]:
    """候选文件的缓存状态：存在记 (mtime_ns, size)，不存在记 (None, None)。"""
    try:
        st = path.stat()
        return (path, st.st_mtime_ns, st.st_size)
    except OSError:
        return (path, None, None)


# 标签解析缓存: 安装目录 -> (全部候选文件的存在性/mtime/size 快照, 标签); 每次请求重解析 .mo/.ts 太慢
# 快照必须覆盖所有候选而非仅命中的文件——ok-nte 自更新带来新翻译文件时才能触发重扫
_OPTION_LABELS_CACHE: dict[
    Path, tuple[tuple[tuple[Path, int | None, int | None], ...], dict[str, str]]
] = {}


_MAX_PLUGIN_MANIFEST_BYTES = 256 * 1024
_MAX_PLUGIN_DIR_ENTRIES = 256


def _is_unsafe_path(path: Path) -> bool:
    """检查路径是否为符号链接或 Windows 目录联接。"""
    try:
        if path.is_symlink():
            return True
        isjunction = getattr(os.path, "isjunction", None)
        if isjunction is not None and isjunction(path):
            return True
    except OSError:
        return True
    return False


def _has_unsafe_ancestor(path: Path, *, stop_at: Path) -> bool:
    """检查从 path 到 stop_at（含）之间是否存在符号链接或目录联接。"""
    current = path
    while True:
        if _is_unsafe_path(current):
            return True
        if current == stop_at or current.parent == current:
            return False
        current = current.parent


def _plugin_manifest_candidates(root: Path) -> tuple[list[Path], list[Path]]:
    """返回 OK-NTE 第三方插件根目录与可读的 manifest.json 候选路径。"""
    app_root = root / "data" / "apps" / "ok-nte"
    plugin_roots: list[Path] = []
    manifests: list[Path] = []
    seen_roots: set[Path] = set()
    if _is_unsafe_path(root):
        return plugin_roots, manifests
    for base in (root, app_root / "working"):
        if _has_unsafe_ancestor(base, stop_at=root):
            continue
        for folder_name in ("ok_import", "ok_tasks"):
            plugin_root = base / folder_name
            if plugin_root in seen_roots:
                continue
            seen_roots.add(plugin_root)
            plugin_roots.append(plugin_root)
            if not plugin_root.is_dir() or _is_unsafe_path(plugin_root):
                continue
            try:
                with os.scandir(plugin_root) as entries:
                    sampled = list(islice(entries, _MAX_PLUGIN_DIR_ENTRIES * 2))
                subdirs = sorted(
                    (
                        Path(entry.path)
                        for entry in sampled
                        if not entry.name.startswith(".")
                        and entry.name != "__pycache__"
                        and entry.is_dir(follow_symlinks=False)
                    ),
                    key=lambda item: (item.name.casefold(), item.name),
                )[:_MAX_PLUGIN_DIR_ENTRIES]
            except OSError:
                continue
            for subdir in subdirs:
                if _is_unsafe_path(subdir):
                    continue
                manifest = subdir / "manifest.json"
                if manifest.is_file() and not _is_unsafe_path(manifest):
                    manifests.append(manifest)
    return plugin_roots, manifests


def _load_plugin_manifest_labels(manifests: list[Path]) -> tuple[dict[str, str], bool]:
    """从插件 manifest.json 读取插件 ID → 显示名映射（纯只读 JSON，不执行代码）。

    返回 ``(labels, all_succeeded)``；有单个 manifest 读失败时返回 ``all_succeeded=False``，
    防止把残缺结果写入缓存。
    """
    labels: dict[str, str] = {}
    all_succeeded = True
    for manifest in manifests:
        try:
            with manifest.open("rb") as stream:
                raw = stream.read(_MAX_PLUGIN_MANIFEST_BYTES + 1)
            if len(raw) > _MAX_PLUGIN_MANIFEST_BYTES:
                all_succeeded = False
                continue
            data = json.loads(raw.decode("utf-8-sig"))
        except (OSError, ValueError, RecursionError):
            all_succeeded = False
            continue
        if not isinstance(data, dict):
            all_succeeded = False
            continue
        script_name = data.get("script_name")
        if not isinstance(script_name, str) or not script_name.strip():
            continue
        display_name = script_name.strip()
        folder_key = manifest.parent.name
        if folder_key:
            labels.setdefault(folder_key, display_name)
        file_name = data.get("file_name")
        if isinstance(file_name, str) and file_name.strip():
            labels.setdefault(file_name.strip(), display_name)
    return labels, all_succeeded


def load_oknte_option_labels(root_path: Path | str) -> dict[str, str]:
    """从 OK-NTE 安装目录自动加载选项的英文→中文翻译映射。

    搜索优先级：ok.mo > ok.po，同时补充 ok-script 框架的 zh_CN.ts 与插件 manifest 显示名。
    解析结果按全部候选文件的存在性与 mtime/size 快照缓存，候选出现、更新或删除都会重扫。
    """
    root = Path(root_path)
    gettext_candidates, ts_candidates = _translation_candidates(root)
    plugin_roots, manifest_candidates = _plugin_manifest_candidates(root)
    snapshot = tuple(
        _file_state(path)
        for path in (
            *gettext_candidates,
            *ts_candidates,
            *plugin_roots,
            *manifest_candidates,
        )
    )

    cached = _OPTION_LABELS_CACHE.get(root)
    if cached is not None and cached[0] == snapshot:
        return cached[1]

    labels: dict[str, str] = dict(_FALLBACK_LABELS)
    found = False

    for path in gettext_candidates:
        if not path.is_file():
            continue
        loaded = _parse_mo_file(path) if path.suffix == ".mo" else _parse_po_file(path)
        if loaded:
            labels.update(loaded)
            found = True
            break

    for path in ts_candidates:
        if not path.is_file():
            continue
        loaded = _parse_ts_file(path)
        if loaded:
            labels.update(loaded)
            found = True
            break

    plugin_labels, manifests_ok = _load_plugin_manifest_labels(manifest_candidates)
    if plugin_labels:
        for key, value in plugin_labels.items():
            labels.setdefault(key, value)
        found = True

    # 没读到任何文件或存在清单读取失败时不缓存, 避免残缺结果长期滞留
    if found and manifests_ok:
        _OPTION_LABELS_CACHE[root] = (snapshot, labels)
    return labels


# ─── 通用兜底标签（JSON 中不出现但前端需要） ─────────────────────────────

_FALLBACK_LABELS: dict[str, str] = {
    "Yes": "是",
    "No": "否",
    "Auto": "自动",
    "None": "无",
    "Routine Items": "日常任务流程",
    "daily_anomaly": "异象界域",
    "daily_anomaly_hunter": "异象追猎",
    "anomaly_pilgrimage": "异象巡礼",
    "Dress Sleeves of Vanity": "永不谢幕的阿拉克涅",
    "Eternal Memory": "讨债人",
    "Good Boy Stamp": "墨菲克斯",
    "Hollowflower Seeds": "贵腐巢母",
    "coffee": "一咖舍",
    "daily_claim": "日常领取",
    "cinema_date": "影院约会",
    "fountain": "喷泉签到",
    "furniture": "异象家具",
    "gift": "羁遇赠礼",
}


# ─── 新版 DailyRoutine 默认值与旧版 DailyTask 迁移 ────────────────────────

DAILY_ROUTINE_TASK_FILE = "DailyRoutineTask.json"
DAILY_ROUTINE_CONFIGS_FILE = "DailyRoutineTaskConfigs.json"
LEGACY_DAILY_TASK_FILE = "DailyTask.json"

PILGRIMAGE_DESCRIPTIONS = {
    "目标": "按清单顺序循环，末项后回到首项；重复选择表示重复挑战同一目标。",
    "每周开始运行日": "仅在所选星期至周日运行，本周更早的日期会跳过。计划表显式选择周本时会覆写此设置；继承时沿用账号设置。",
    "轮换起始日期": "可选，格式 YYYY-MM-DD；每满 7 天按清单推进 3 项，本周已领取次数也计入进度。留空则每次从清单首项开始循环。",
}

DAILY_ROUTINE_ITEMS: list[dict[str, Any]] = [
    {
        "id": "anomaly_pilgrimage",
        "label": "异象巡礼",
        "enabled": False,
        "exclusiveGroup": None,
    },
    {
        "id": "daily_anomaly",
        "label": "异象界域",
        "enabled": True,
        "exclusiveGroup": "daily_anomaly",
    },
    {
        "id": "daily_anomaly_hunter",
        "label": "异象追猎",
        "enabled": False,
        "exclusiveGroup": "daily_anomaly",
    },
    {"id": "coffee", "label": "一咖舍", "enabled": False, "exclusiveGroup": None},
    {"id": "daily_claim", "label": "日常领取", "enabled": True, "exclusiveGroup": None},
    {
        "id": "cinema_date",
        "label": "影院约会",
        "enabled": False,
        "exclusiveGroup": None,
    },
    {"id": "fountain", "label": "喷泉签到", "enabled": False, "exclusiveGroup": None},
    {"id": "furniture", "label": "异象家具", "enabled": False, "exclusiveGroup": None},
    {"id": "gift", "label": "羁遇赠礼", "enabled": False, "exclusiveGroup": None},
]

DAILY_ROUTINE_ITEM_DEFINITIONS: list[dict[str, Any]] = [
    {
        "id": item["id"],
        "label": item["label"],
        "exclusiveGroup": item["exclusiveGroup"],
        "defaultEnabled": item["enabled"],
    }
    for item in DAILY_ROUTINE_ITEMS
]

DEFAULT_CONFIG_DATA: dict[str, dict[str, Any]] = {
    DAILY_ROUTINE_TASK_FILE: {
        "Routine Items": [
            {"id": item["id"], "enabled": item["enabled"]}
            for item in DAILY_ROUTINE_ITEMS
        ],
        "Exit After Task": True,
    },
    DAILY_ROUTINE_CONFIGS_FILE: {
        "anomaly_pilgrimage": {
            "目标": [],
            "每周开始运行日": "周五",
            "轮换起始日期": "",
        },
        "daily_anomaly": {
            "目标消耗体力": 180,
            "任务类型": "经验与甲硬币",
            "具体奖励目标": "角色经验",
            "异能材料序号": 1,
            "弧盘材料序号": 1,
            "空幕序号": 1,
            "循环模式": "停用",
            "循环序列": [],
        },
        "daily_anomaly_hunter": {
            "目标消耗体力": 180,
            "追猎目标": "音霸魔王",
        },
        "coffee": {
            "模式": "领取/补货",
            "领取收益": True,
            "补货货物": True,
            "购买货物送货上门": True,
            "优化商品": False,
            "补货时长": "auto",
            "商品位数量": "auto",
            "价格表": "auto",
        },
        "daily_claim": {
            "邮件": True,
            "活跃度奖励": True,
            "环期任务奖励": True,
        },
        "cinema_date": {
            "约会目标": "",
        },
        "fountain": {
            "签到方式": "签到",
        },
        "furniture": {},
        "gift": {},
    },
    "CoffeeTask.json": {
        "模式": "领取/补货",
        "领取收益": True,
        "补货货物": True,
        "购买货物送货上门": True,
        "优化商品": False,
        "补货时长": "auto",
        "商品位数量": "auto",
        "价格表": "auto",
    },
}


def _deep_merge_config(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """合并配置默认值，保留用户已有字段。"""

    result = deepcopy(base)
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge_config(result[key], value)
        else:
            result[key] = deepcopy(value)
    return result


def merge_oknte_config_data(
    existing_data: dict[str, Any],
    update_data: dict[str, Any],
) -> dict[str, Any]:
    """深合并前端提交的 OK-NTE 配置更新。"""

    return _deep_merge_config(existing_data, update_data)


def _normalize_daily_routine_items(
    raw_items: Any,
    *,
    extra_items: Any = None,
) -> list[dict[str, Any]]:
    """按新版 ok-nte 的日常任务项结构补齐缺失项并处理互斥组。

    - 已知内置项按 id 去重，保留其扩展字段；
    - 未知（插件或上游新增）项原样保留，不丢弃重复条目或扩展字段；
    - extra_items（通常来自原生配置或已有文件）：按 (id, 出现次序) 匹配已有条目深合并补齐缺失的扩展属性
      （已有值与 enabled 优先），多余的新条目追加到末尾；
    - 补齐缺失内置项时，若同互斥组已有用户启用的项，则新补默认项以 enabled=False 插入，不抢占用户选择。
    """

    entries = {item["id"]: item for item in DAILY_ROUTINE_ITEMS}
    normalized: list[dict[str, Any]] = []
    seen_known: set[str] = set()
    indices_by_id: dict[str, list[int]] = {}

    if isinstance(raw_items, list):
        for raw_item in raw_items:
            if not isinstance(raw_item, dict):
                continue
            task_id = raw_item.get("id")
            if not isinstance(task_id, str) or not task_id:
                continue
            if task_id in entries:
                if task_id in seen_known:
                    continue
                item_copy = deepcopy(raw_item)
                item_copy["id"] = task_id
                item_copy["enabled"] = bool(raw_item.get("enabled", False))
                indices_by_id.setdefault(task_id, []).append(len(normalized))
                normalized.append(item_copy)
                seen_known.add(task_id)
            else:
                item_copy = deepcopy(raw_item)
                item_copy["id"] = task_id
                item_copy["enabled"] = bool(raw_item.get("enabled", False))
                indices_by_id.setdefault(task_id, []).append(len(normalized))
                normalized.append(item_copy)

    if isinstance(extra_items, list):
        consumed_by_id: dict[str, int] = {}
        for raw_extra in extra_items:
            if not isinstance(raw_extra, dict):
                continue
            task_id = raw_extra.get("id")
            if not isinstance(task_id, str) or not task_id:
                continue
            extra_copy = deepcopy(raw_extra)
            extra_copy["id"] = task_id
            extra_copy["enabled"] = bool(raw_extra.get("enabled", False))
            bucket = indices_by_id.get(task_id)
            occ = consumed_by_id.get(task_id, 0)
            if bucket is not None and occ < len(bucket):
                idx = bucket[occ]
                consumed_by_id[task_id] = occ + 1
                merged_item = _deep_merge_config(extra_copy, normalized[idx])
                merged_item["id"] = task_id
                merged_item["enabled"] = bool(normalized[idx].get("enabled", False))
                normalized[idx] = merged_item
            elif task_id in entries and task_id in seen_known:
                continue
            else:
                consumed_by_id[task_id] = occ + 1
                indices_by_id.setdefault(task_id, []).append(len(normalized))
                normalized.append(extra_copy)
                if task_id in entries:
                    seen_known.add(task_id)

    # 先收集已有项中已启用的互斥组，避免补齐缺失内置默认项时把用户已有互斥选择覆盖关闭
    active_exclusive_groups = {
        entries[item["id"]]["exclusiveGroup"]
        for item in normalized
        if item["id"] in entries
        and entries[item["id"]].get("exclusiveGroup")
        and item["enabled"]
    }

    insert_at = 0
    for item in DAILY_ROUTINE_ITEMS:
        if item["id"] in seen_known:
            insert_at = next(
                index + 1
                for index, current in enumerate(normalized)
                if current["id"] == item["id"]
            )
            continue
        group = item.get("exclusiveGroup")
        default_enabled = bool(item["enabled"]) and (
            not group or group not in active_exclusive_groups
        )
        normalized.insert(insert_at, {"id": item["id"], "enabled": default_enabled})
        if default_enabled and group:
            active_exclusive_groups.add(group)
        seen_known.add(item["id"])
        insert_at += 1

    enabled_groups: set[str] = set()
    for item in normalized:
        exclusive_group = entries.get(item["id"], {}).get("exclusiveGroup")
        if not exclusive_group or not item["enabled"]:
            continue
        if exclusive_group in enabled_groups:
            item["enabled"] = False
        else:
            enabled_groups.add(exclusive_group)

    return normalized


def _read_json_object(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}

    data = json.loads(path.read_text(encoding="utf-8").removeprefix("\ufeff"))
    if not isinstance(data, dict):
        raise ValueError(f"OK-NTE 配置文件必须是 JSON 对象: {path}")
    return data


def _write_oknte_config_data(path: Path, data: dict[str, Any]) -> None:
    native_target = Path(update_files.native_path(path, force=True))
    native_target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=native_target.parent,
            prefix=f".{native_target.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_path = Path(tmp_file.name)
            json.dump(data, tmp_file, ensure_ascii=False, indent=4)
        for retry in range(5):
            try:
                tmp_path.replace(native_target)
                break
            except PermissionError:
                if retry == 4:
                    raise
                sleep(0.02 * (retry + 1))
    finally:
        if tmp_path and tmp_path.exists():
            tmp_path.unlink()


def write_oknte_config_data(path: Path, data: dict[str, Any]) -> None:
    """原子写入 OK-NTE JSON 配置。"""

    with _OKNTE_CONFIG_WRITE_LOCK:
        _write_oknte_config_data(path, data)


def validate_routine_task_file(path: Path) -> dict[str, Any] | None:
    """校验 DailyRoutineTask.json（若存在）为合法对象且 Routine Items 为列表。"""
    native_target = Path(update_files.native_path(path, force=True))
    if not native_target.is_file() or _is_unsafe_path(native_target):
        return None
    data = _read_json_object(native_target)
    if "Routine Items" in data and not isinstance(data["Routine Items"], list):
        raise ValueError(f"OK-NTE 日常任务配置 Routine Items 必须是列表: {path}")
    return data


def update_oknte_config_data(
    path: Path,
    update_data: dict[str, Any],
    *,
    preserve_routine_extras: bool = False,
) -> dict[str, Any]:
    """在同一写锁内读取、深合并并保存 OK-NTE 配置。"""

    native_path = Path(update_files.native_path(path, force=True))
    with _OKNTE_CONFIG_WRITE_LOCK:
        existing_data = _read_json_object(native_path)
        patch = update_data
        if preserve_routine_extras and isinstance(update_data, dict):
            if "Routine Items" in update_data and not isinstance(
                update_data["Routine Items"], list
            ):
                raise ValueError(
                    f"OK-NTE 日常任务配置 Routine Items 必须是列表: {path}"
                )
            if isinstance(update_data.get("Routine Items"), list):
                existing_items = existing_data.get("Routine Items")
                if "Routine Items" in existing_data and not isinstance(
                    existing_items, list
                ):
                    raise ValueError(
                        f"OK-NTE 日常任务配置 Routine Items 必须是列表: {path}"
                    )
                patch = {
                    **update_data,
                    "Routine Items": _normalize_daily_routine_items(
                        update_data["Routine Items"],
                        extra_items=existing_items
                        if isinstance(existing_items, list)
                        else None,
                    ),
                }
        merged_data = merge_oknte_config_data(existing_data, patch)
        _write_oknte_config_data(native_path, merged_data)
    return merged_data


def _daily_routine_items_from_legacy(legacy: dict[str, Any]) -> list[dict[str, Any]]:
    items = _normalize_daily_routine_items(
        DEFAULT_CONFIG_DATA[DAILY_ROUTINE_TASK_FILE]["Routine Items"]
    )
    item_by_id = {item["id"]: item for item in items}

    if "副本类型" in legacy:
        item_by_id["daily_anomaly"]["enabled"] = legacy["副本类型"] != "不执行"
    elif "完成每日活跃度" in legacy:
        item_by_id["daily_anomaly"]["enabled"] = bool(legacy["完成每日活跃度"])

    claim_keys = ("领取邮件", "领取活跃度奖励", "领取环期任务奖励")
    if any(key in legacy for key in claim_keys):
        item_by_id["daily_claim"]["enabled"] = any(
            bool(legacy.get(key, True)) for key in claim_keys
        )

    coffee_mode = legacy.get("一咖舍任务", "不执行")
    item_by_id["coffee"]["enabled"] = coffee_mode != "不执行"
    item_by_id["cinema_date"]["enabled"] = bool(legacy.get("影院约会", False))
    item_by_id["fountain"]["enabled"] = legacy.get("喷泉签到", "不执行") != "不执行"
    item_by_id["furniture"]["enabled"] = bool(legacy.get("异象家具", False))
    item_by_id["gift"]["enabled"] = bool(legacy.get("羁遇赠礼", False))

    return _normalize_daily_routine_items(items)


def _daily_routine_configs_from_legacy(legacy: dict[str, Any]) -> dict[str, Any]:
    configs = deepcopy(DEFAULT_CONFIG_DATA[DAILY_ROUTINE_CONFIGS_FILE])

    for key in (
        "任务类型",
        "具体奖励目标",
        "异能材料序号",
        "弧盘材料序号",
        "空幕序号",
        "目标消耗体力",
        "循环模式",
        "循环序列",
    ):
        if key in legacy:
            configs["daily_anomaly"][key] = deepcopy(legacy[key])

    if "循环模式" not in legacy and "自动循环项目" in legacy:
        configs["daily_anomaly"]["循环模式"] = (
            "自动循环序号/目标" if legacy["自动循环项目"] else "停用"
        )

    coffee_mode = legacy.get("一咖舍任务")
    if coffee_mode == "运行一咖舍自动化":
        configs["coffee"]["模式"] = "自动化"
    elif coffee_mode == "领取/补货一咖舍":
        configs["coffee"]["模式"] = "领取/补货"

    legacy_claim_map = {
        "邮件": "领取邮件",
        "活跃度奖励": "领取活跃度奖励",
        "环期任务奖励": "领取环期任务奖励",
    }
    for new_key, old_key in legacy_claim_map.items():
        if old_key in legacy:
            configs["daily_claim"][new_key] = bool(legacy[old_key])

    if "约会目标" in legacy:
        configs["cinema_date"]["约会目标"] = legacy["约会目标"]
    fountain_mode = legacy.get("喷泉签到")
    if fountain_mode and fountain_mode != "不执行":
        configs["fountain"]["签到方式"] = fountain_mode

    return configs


def _read_native_routine_items(
    native_config_dir: Path | None,
    *,
    target_dir: Path,
    allowed_names: frozenset[str] | None = None,
) -> list[Any] | None:
    """安全读取原生 DailyRoutineTask.json 中的 Routine Items，供合并新增插件日常项。"""
    if native_config_dir is None or _is_unsafe_path(native_config_dir):
        return None
    if (
        allowed_names is not None
        and DAILY_ROUTINE_TASK_FILE.casefold() not in allowed_names
    ):
        return None
    try:
        if native_config_dir.resolve() == target_dir.resolve():
            return None
    except OSError:
        return None
    native_routine_path = Path(
        update_files.native_path(
            native_config_dir / DAILY_ROUTINE_TASK_FILE, force=True
        )
    )
    if not native_routine_path.is_file() or _is_unsafe_path(native_routine_path):
        return None
    try:
        native_data = _read_json_object(native_routine_path)
    except Exception as exc:
        logger.warning(
            f"跳过合并原生 OK-NTE 日常任务项，文件无法读取: {native_routine_path} ({exc})"
        )
        return None
    raw_items = native_data.get("Routine Items")
    return raw_items if isinstance(raw_items, list) else None


def _read_native_plugin_subconfigs(
    native_config_dir: Path | None,
    *,
    target_dir: Path,
    allowed_names: frozenset[str] | None = None,
) -> dict[str, Any]:
    """读取原生 DailyRoutineTaskConfigs.json 中属于未知/插件子任务的配置子树。"""
    if native_config_dir is None or _is_unsafe_path(native_config_dir):
        return {}
    if (
        allowed_names is not None
        and DAILY_ROUTINE_CONFIGS_FILE.casefold() not in allowed_names
    ):
        return {}
    try:
        if native_config_dir.resolve() == target_dir.resolve():
            return {}
    except OSError:
        return {}
    native_path = Path(
        update_files.native_path(
            native_config_dir / DAILY_ROUTINE_CONFIGS_FILE, force=True
        )
    )
    if not native_path.is_file() or _is_unsafe_path(native_path):
        return {}
    try:
        native_data = _read_json_object(native_path)
    except Exception as exc:
        logger.warning(
            f"跳过合并原生 OK-NTE 插件日常子配置，文件无法读取: {native_path} ({exc})"
        )
        return {}
    return {
        key: deepcopy(value)
        for key, value in native_data.items()
        if isinstance(key, str)
        and not key.startswith("_")
        and key not in _KNOWN_ROUTINE_IDS
    }


def append_missing_plugin_routine_items(
    current_items: list[Any], extra_items: list[Any]
) -> list[Any]:
    """仅补齐 extra_items 中尚未出现在 current_items 的插件/未知项，不改写已有项或内置开关。"""
    result = deepcopy(current_items)
    indices_by_id: dict[str, list[int]] = {}
    for idx, item in enumerate(result):
        if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"]:
            indices_by_id.setdefault(item["id"], []).append(idx)

    consumed_by_id: dict[str, int] = {}
    for raw_extra in extra_items:
        if not isinstance(raw_extra, dict):
            continue
        task_id = raw_extra.get("id")
        if not isinstance(task_id, str) or not task_id or task_id in _KNOWN_ROUTINE_IDS:
            continue
        extra_copy = deepcopy(raw_extra)
        extra_copy["id"] = task_id
        extra_copy["enabled"] = bool(raw_extra.get("enabled", False))
        bucket = indices_by_id.get(task_id)
        occ = consumed_by_id.get(task_id, 0)
        if bucket is not None and occ < len(bucket):
            idx = bucket[occ]
            consumed_by_id[task_id] = occ + 1
            merged = _deep_merge_config(extra_copy, result[idx])
            merged["id"] = task_id
            merged["enabled"] = bool(result[idx].get("enabled", False))
            result[idx] = merged
        else:
            consumed_by_id[task_id] = occ + 1
            indices_by_id.setdefault(task_id, []).append(len(result))
            result.append(extra_copy)
    return result


def merge_missing_routine_items(
    target_routine_path: Path, native_routine_path: Path
) -> bool:
    """将原生 DailyRoutineTask.json 中尚未出现在目标文件的插件日常项合并进去。

    保留目标文件已有的项顺序、内置开关与扩展键，不对已有项做全量重写；
    目标文件损坏时抛错阻断，原生文件损坏时告警跳过。
    """
    target_native = Path(update_files.native_path(target_routine_path, force=True))
    if not target_native.is_file() or _is_unsafe_path(target_native):
        return False
    # 先校验目标文件自身是否完好，避免原生缺失/损坏时掩盖目标损坏
    target_data = _read_json_object(target_native)
    if "Routine Items" in target_data and not isinstance(
        target_data["Routine Items"], list
    ):
        raise ValueError(
            f"OK-NTE 日常任务配置 Routine Items 必须是列表: {target_routine_path}"
        )
    current_items = target_data.get("Routine Items")
    if not isinstance(current_items, list):
        return False

    native_file = Path(update_files.native_path(native_routine_path, force=True))
    if not native_file.is_file() or _is_unsafe_path(native_file):
        return False
    try:
        native_data = _read_json_object(native_file)
    except Exception as exc:
        logger.warning(
            f"跳过合并原生 OK-NTE 日常任务项，文件无法读取: {native_routine_path} ({exc})"
        )
        return False
    native_items = native_data.get("Routine Items")
    if not isinstance(native_items, list) or not native_items:
        return False

    merged_items = append_missing_plugin_routine_items(current_items, native_items)
    if merged_items == current_items:
        return False

    updated = {**target_data, "Routine Items": merged_items}
    write_oknte_config_data(target_native, updated)
    return True


def merge_missing_plugin_subconfigs(
    target_configs_path: Path, source_configs_path: Path
) -> bool:
    """将来源 DailyRoutineTaskConfigs.json 中缺失的未知/插件子任务配置补入目标文件。"""
    target_native = Path(update_files.native_path(target_configs_path, force=True))
    if not target_native.is_file() or _is_unsafe_path(target_native):
        return False
    target_data = _read_json_object(target_native)

    source_native = Path(update_files.native_path(source_configs_path, force=True))
    if not source_native.is_file() or _is_unsafe_path(source_native):
        return False
    try:
        source_data = _read_json_object(source_native)
    except Exception as exc:
        logger.warning(
            f"跳过合并 OK-NTE 插件日常子配置，文件无法读取: {source_configs_path} ({exc})"
        )
        return False

    updated = deepcopy(target_data)
    changed = False
    for key, value in source_data.items():
        if (
            isinstance(key, str)
            and not key.startswith("_")
            and key not in _KNOWN_ROUTINE_IDS
            and key not in updated
        ):
            updated[key] = deepcopy(value)
            changed = True
    if not changed:
        return False
    write_oknte_config_data(target_native, updated)
    return True


def ensure_oknte_daily_routine_configs(
    config_dir: Path,
    *,
    native_config_dir: Path | None = None,
    allowed_native_names: frozenset[str] | None = None,
) -> None:
    """补齐新版 ok-nte DailyRoutine 配置，并从旧 DailyTask 配置迁移初值。"""

    legacy_data = _read_json_object(config_dir / LEGACY_DAILY_TASK_FILE)
    routine_path = config_dir / DAILY_ROUTINE_TASK_FILE
    routine_configs_path = config_dir / DAILY_ROUTINE_CONFIGS_FILE
    native_extra_items = _read_native_routine_items(
        native_config_dir, target_dir=config_dir, allowed_names=allowed_native_names
    )
    native_plugin_subconfigs = _read_native_plugin_subconfigs(
        native_config_dir, target_dir=config_dir, allowed_names=allowed_native_names
    )

    routine_default = deepcopy(DEFAULT_CONFIG_DATA[DAILY_ROUTINE_TASK_FILE])
    if legacy_data and not routine_path.is_file():
        routine_default["Routine Items"] = _daily_routine_items_from_legacy(legacy_data)
    current_routine_data = _read_json_object(routine_path)
    if "Routine Items" in current_routine_data and not isinstance(
        current_routine_data["Routine Items"], list
    ):
        raise ValueError(
            f"OK-NTE 日常任务配置 Routine Items 必须是列表: {routine_path}"
        )
    routine_data = _deep_merge_config(routine_default, current_routine_data)
    routine_data["Routine Items"] = _normalize_daily_routine_items(
        routine_data.get("Routine Items"),
        extra_items=native_extra_items,
    )
    if routine_data != current_routine_data:
        write_oknte_config_data(routine_path, routine_data)

    routine_configs_default = deepcopy(DEFAULT_CONFIG_DATA[DAILY_ROUTINE_CONFIGS_FILE])
    if legacy_data and not routine_configs_path.is_file():
        routine_configs_default = _daily_routine_configs_from_legacy(legacy_data)
    if native_plugin_subconfigs:
        routine_configs_default = _deep_merge_config(
            native_plugin_subconfigs, routine_configs_default
        )
    current_routine_configs_data = _read_json_object(routine_configs_path)
    routine_configs_data = _deep_merge_config(
        routine_configs_default,
        current_routine_configs_data,
    )
    if routine_configs_data != current_routine_configs_data:
        write_oknte_config_data(routine_configs_path, routine_configs_data)

    for filename, default_data in DEFAULT_CONFIG_DATA.items():
        if filename in (DAILY_ROUTINE_TASK_FILE, DAILY_ROUTINE_CONFIGS_FILE):
            continue
        path = config_dir / filename
        current_data = _read_json_object(path)
        merged_data = _deep_merge_config(default_data, current_data)
        if merged_data != current_data:
            write_oknte_config_data(path, merged_data)


# ─── 手工维护：下拉 / 多选的可选项列表 ───────────────────────────────────
#
# OK-NTE 打包后源码不可读，JSON 配置文件只存当前值不存侯选列表，
# 因此下拉 / 多选字段的选项必须在这里声明。
# 布尔、整数、文本字段无需声明——自动从 JSON 值推断类型。

SELECT_OPTIONS: dict[str, dict[str, list[str]]] = {
    # ── 任务配置 ──
    DAILY_ROUTINE_CONFIGS_FILE: {
        "每周开始运行日": ["周一", "周二", "周三", "周四", "周五", "周六", "周日"],
        "目标": [
            "Dress Sleeves of Vanity",
            "Eternal Memory",
            "Good Boy Stamp",
            "Hollowflower Seeds",
        ],
        "任务类型": ["经验与甲硬币", "异能升级材料", "弧盘突破材料", "空幕"],
        "具体奖励目标": ["角色经验", "弧盘经验", "甲硬币"],
        "循环模式": ["停用", "自动循环序号/目标", "自定义循环"],
        "循环序列": [
            "角色经验",
            "弧盘经验",
            "甲硬币",
            "异能升级材料: 1",
            "异能升级材料: 2",
            "异能升级材料: 3",
            "异能升级材料: 4",
            "异能升级材料: 5",
            "弧盘突破材料: 1",
            "弧盘突破材料: 2",
            "弧盘突破材料: 3",
            "弧盘突破材料: 4",
            "弧盘突破材料: 5",
            "空幕: 1",
            "空幕: 2",
            "空幕: 3",
            "空幕: 4",
            "空幕: 5",
            "空幕: 6",
        ],
        "追猎目标": [
            "音霸魔王",
            "无首铁驭",
            "塞润尼缇",
            "黑之书",
            "海囚",
            "围巢鸟",
            "斑蝶",
        ],
        "模式": ["领取/补货", "自动化"],
        "补货时长": ["auto", "2小时", "4小时", "8小时", "24小时"],
        "商品位数量": ["auto", "1", "2", "3", "4", "5"],
        "价格表": ["auto", "disabled"],
        "签到方式": ["签到", "捞币"],
    },
    "DailyTask.json": {
        "任务类型": ["经验与甲硬币", "异能升级材料", "弧盘突破材料", "空幕"],
        "具体奖励目标": ["角色经验", "弧盘经验", "甲硬币"],
        "一咖舍任务": ["不执行", "领取/补货一咖舍", "运行一咖舍自动化"],
        "喷泉签到": ["不执行", "签到", "捞币"],
    },
    "AnomalyTask.json": {
        "任务类型": ["经验与甲硬币", "异能升级材料", "弧盘突破材料", "空幕"],
        "具体奖励目标": ["角色经验", "弧盘经验", "甲硬币"],
    },
    "CoffeeTask.json": {
        "模式": ["领取/补货", "自动化"],
        "补货时长": ["auto", "2小时", "4小时", "8小时", "24小时"],
        "商品位数量": ["auto", "1", "2", "3", "4", "5"],
        "价格表": ["auto", "disabled"],
    },
    "FishingTask.json": {
        "控条模式": ["长按", "点按"],
    },
    "AutoHeistTask.json": {
        "路径": [
            "路径1(路线参考自B站UP: 早柚大魔王丶)",
            "路径2(在路径1基础上优化了大厅到办公层的路线)",
        ],
        "战斗角色": ["1", "2", "3", "4"],
        "跑图角色": ["1", "2", "3", "4"],
        "避战角色": ["1", "2", "3", "4"],
        "避战方法": ["长按shift", "长按攻击"],
    },
    # ── 全局配置 ──
    "Basic Options.json": {
        "Use DirectML": ["Auto", "Yes", "No"],
        "Start/Stop": ["None", "F9", "F10", "F11", "F12"],
        "Blur Algorithm": ["Blur", "Inpaint"],
    },
}


def _get_select_options(filename: str, field_name: str) -> list[str] | None:
    """获取指定字段的下拉 / 多选选项列表。"""
    return SELECT_OPTIONS.get(filename, {}).get(field_name)


# ─── 文件注册表 ───────────────────────────────────────────────────────────

CONFIG_GROUPS = {
    "任务配置": [
        DAILY_ROUTINE_TASK_FILE,
        DAILY_ROUTINE_CONFIGS_FILE,
    ],
    "触发配置": [
        "AutoCombatTask.json",
    ],
    "全局配置": [
        "Game Hotkey Config.json",
        "Monthly Card Config.json",
        "Sound Trigger Config.json",
        "Basic Options.json",
    ],
}

CONFIG_DISPLAY_NAMES: dict[str, str] = {
    "LauncherTask.json": "启动游戏",
    DAILY_ROUTINE_TASK_FILE: "日常任务流程",
    DAILY_ROUTINE_CONFIGS_FILE: "日常子任务配置",
    LEGACY_DAILY_TASK_FILE: "旧版日常任务",
    "CoffeeTask.json": "一咖舍",
    "FishingTask.json": "自动钓鱼",
    "AnomalyTask.json": "异象界域",
    "AnomalyHunter.json": "异象追猎",
    "RhythmTask.json": "自动音游",
    "OwnerSelectionTask.json": "店长特供",
    "AutoHeistTask.json": "自动粉爪大劫案",
    "BagelAITools.json": "呗果智能体",
    "WhirlwindTask.json": "自动小旋风",
    "DSDFarmTask.json": "九百九十九夜",
    "CombatDetectionTestTask.json": "自动战斗检测诊断",
    "DarkTask.json": "暗域任务",
    "DiagnosisTask.json": "诊断",
    "DailyClaimTask.json": "日常领取",
    "GiftTask.json": "羁遇赠礼",
    "FountainTask.json": "喷泉签到",
    "FurnitureTask.json": "异象家具",
    "CinemaDateTask.json": "影院约会",
    "AutoCombatTask.json": "自动战斗触发",
    "AutoLoginTask.json": "自动登录触发",
    "FastTravelTask.json": "快速传送触发",
    "HeistTask.json": "粉爪大劫案触发",
    "SkipDialogTask.json": "跳过对话触发",
    "SoundTriggerTask.json": "声音触发",
    "Game Hotkey Config.json": "游戏快捷键",
    "Monthly Card Config.json": "小月卡设置",
    "Sound Trigger Config.json": "声音触发设置",
    "Basic Options.json": "基本设置",
}

TASK_INDEX_MAP: dict[str, int] = {
    "LauncherTask.json": 1,
    DAILY_ROUTINE_TASK_FILE: 2,
    "FishingTask.json": 3,
    "AnomalyTask.json": 4,
    "AnomalyHunter.json": 5,
    "RhythmTask.json": 6,
    "OwnerSelectionTask.json": 7,
    "AutoHeistTask.json": 8,
    "BagelAITools.json": 9,
    "WhirlwindTask.json": 10,
    "DSDFarmTask.json": 11,
    "CombatDetectionTestTask.json": 12,
    "DiagnosisTask.json": 13,
    "DailyClaimTask.json": 14,
    "GiftTask.json": 15,
    "CoffeeTask.json": 16,
    "FountainTask.json": 17,
    "FurnitureTask.json": 18,
    "CinemaDateTask.json": 19,
}

# 所有已知 OK-NTE 内置配置文件名（casefold 键），含面板外内置任务与旧版日常文件，
# 用于将独立第三方插件 JSON 与内置配置文件区分开。
KNOWN_BUILTIN_CONFIG_FILES: frozenset[str] = frozenset(
    name.casefold()
    for name in (
        *CONFIG_DISPLAY_NAMES,
        *TASK_INDEX_MAP,
        *(filename for files in CONFIG_GROUPS.values() for filename in files),
        LEGACY_DAILY_TASK_FILE,
    )
)


# ─── JSON 字段自动发现 ────────────────────────────────────────────────────


def _infer_field_type(value: Any) -> str:
    """从 JSON 值推断前端字段类型。"""
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, list):
        return "list"
    if isinstance(value, dict):
        return "object"
    return "string"


def _translate(key: str, labels: dict[str, str]) -> str:
    """查找翻译：OK-NTE 标签 > 兜底标签 > 原始 key。"""
    if key in labels:
        return labels[key]
    if key in _FALLBACK_LABELS:
        return _FALLBACK_LABELS[key]
    return key


_KNOWN_ROUTINE_IDS: set[str] = {item["id"] for item in DAILY_ROUTINE_ITEMS}


def build_fields_for_config(
    filename: str,
    json_data: dict[str, Any],
    option_labels: dict[str, str],
) -> list[dict[str, Any]]:
    """从 JSON 数据 + 选项映射 + 翻译标签构建前端字段列表。

    逻辑：
    1. 遍历 JSON 中的字段 → 根据值推断类型
    2. 若字段在 SELECT_OPTIONS 中有定义 → 设为 select / list 并附选项
    3. 若字段在翻译中有映射 → 用翻译作为 label
    4. SELECT_OPTIONS 中定义但 JSON 中没有的字段 → 也加入（新字段，值为 None）
    """
    if filename == DAILY_ROUTINE_CONFIGS_FILE:
        json_data = _deep_merge_config(
            DEFAULT_CONFIG_DATA[DAILY_ROUTINE_CONFIGS_FILE],
            json_data,
        )
        fields: list[dict[str, Any]] = []
        known = {item["id"]: item["label"] for item in DAILY_ROUTINE_ITEMS}
        for task_id, value in json_data.items():
            if task_id.startswith("_"):
                continue
            child_fields = build_fields_for_config(
                f"{DAILY_ROUTINE_CONFIGS_FILE}::{task_id}",
                value if isinstance(value, dict) else {},
                option_labels,
            )
            if not child_fields:
                continue
            fields.append(
                {
                    "name": task_id,
                    "type": "object",
                    "label": known.get(task_id, _translate(task_id, option_labels)),
                    "description": "",
                    "value": value,
                    "options": None,
                    "children": child_fields,
                    "itemDefinitions": None,
                    "min": None,
                    "max": None,
                    "step": None,
                }
            )
        return fields

    seen: set[str] = set()
    default_data = DEFAULT_CONFIG_DATA.get(filename, {})

    def _is_internal(name: str) -> bool:
        """OK-NTE 框架内部字段（_enabled 等），不暴露给 MAS 账号编辑。"""
        return name.startswith("_")

    def make_field(name: str, raw_value: Any) -> dict[str, Any]:
        seen.add(name)
        real_filename, _sep, nested_group = filename.partition("::")
        # 日常子任务里，未知/插件子任务不能误套用内置子任务的 SELECT_OPTIONS
        if (
            real_filename == DAILY_ROUTINE_CONFIGS_FILE
            and nested_group
            and nested_group.split("::")[0] not in _KNOWN_ROUTINE_IDS
        ):
            opts = None
        else:
            opts = _get_select_options(real_filename, name)
        description = (
            PILGRIMAGE_DESCRIPTIONS.get(name, "")
            if filename == f"{DAILY_ROUTINE_CONFIGS_FILE}::anomaly_pilgrimage"
            else ""
        )

        if real_filename == DAILY_ROUTINE_TASK_FILE and name == "Routine Items":
            value = _normalize_daily_routine_items(raw_value)
            definitions = list(DAILY_ROUTINE_ITEM_DEFINITIONS)
            known_ids = {item["id"] for item in definitions}
            for item in raw_value if isinstance(raw_value, list) else []:
                if (
                    isinstance(item, dict)
                    and isinstance(item.get("id"), str)
                    and item["id"] not in known_ids
                ):
                    definitions.append(
                        {
                            "id": item["id"],
                            "label": _translate(item["id"], option_labels),
                        }
                    )
                    known_ids.add(item["id"])
            return {
                "name": name,
                "type": "routine_items",
                "label": _translate(name, option_labels),
                "description": "",
                "value": value,
                "options": None,
                "children": None,
                "itemDefinitions": definitions,
                "min": None,
                "max": None,
                "step": None,
            }

        if opts is not None:
            # 下拉或多选
            field_type = "list" if isinstance(raw_value, list) else "select"
            return {
                "name": name,
                "type": field_type,
                "label": _translate(name, option_labels),
                "description": description,
                "value": raw_value,
                "options": opts,
                "children": None,
                "itemDefinitions": None,
                "min": None,
                "max": None,
                "step": None,
            }

        # 普通字段：从 JSON 值推断类型
        field_type = _infer_field_type(raw_value)
        return {
            "name": name,
            "type": field_type,
            "label": _translate(name, option_labels),
            "description": description,
            "value": raw_value,
            "options": None,
            "children": build_fields_for_config(
                f"{filename}::{name}", raw_value, option_labels
            )
            if isinstance(raw_value, dict)
            else None,
            "itemDefinitions": None,
            "min": None,
            "max": None,
            "step": None,
        }

    json_data = _deep_merge_config(default_data, json_data)
    fields = [
        make_field(k, v)
        for k, v in json_data.items()
        if not _is_internal(k)  # 屏蔽 _enabled 等 OK-NTE 框架内部字段
    ]

    # 补充：SELECT_OPTIONS 中有定义但 JSON 中没有的字段（OK-NTE 新增配置项）
    known_options = {} if "::" in filename else SELECT_OPTIONS.get(filename, {})
    for name in known_options:
        if name not in seen and not _is_internal(name):
            fields.append(make_field(name, default_data.get(name)))

    return fields


# ─── API 辅助函数 ─────────────────────────────────────────────────────────


def get_all_config_info() -> list[dict[str, Any]]:
    """获取所有配置文件的元信息（用于前端列表展示）。"""
    result = []
    for group_name, filenames in CONFIG_GROUPS.items():
        for filename in filenames:
            # 字段数量 = JSON 中已有的 + SELECT_OPTIONS 中新增的
            field_count = max(
                len(DEFAULT_CONFIG_DATA.get(filename, {})),
                len(SELECT_OPTIONS.get(filename, {})),
            )
            result.append(
                {
                    "filename": filename,
                    "displayName": CONFIG_DISPLAY_NAMES.get(filename, filename),
                    "group": group_name,
                    "taskIndex": TASK_INDEX_MAP.get(filename),
                    "fieldCount": max(field_count, 1),  # 至少 1，避免显示 0
                }
            )
    return result
