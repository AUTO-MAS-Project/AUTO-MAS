"""已退役托管与旧计划表的一次性归档和移除。"""

from __future__ import annotations

import hashlib
import shutil
from collections.abc import Collection
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any
from uuid import UUID

from app.plugin.runtime.legacy_game_config import (
    collection_entries as _entries,
)
from app.plugin.runtime.legacy_game_config import (
    legacy_users as _users,
)
from app.utils import get_logger
from app.utils import io as _utils_io

if TYPE_CHECKING:
    pass

from .io_helpers import _read_collection, is_blank_file
from .plugins import backup_legacy_general_documents

logger = get_logger("数据升级")


def _prepare_active_documents(
    config_path: Path, *, backup_dir: Path, check_general: bool
) -> tuple[list[str], bool]:
    """共用退役检查所需的活动文档，首次接手前留存原件，普通启动不额外读取。"""
    scripts = _read_collection(config_path / "scripts.yaml")
    plans = _read_collection(config_path / "plans.yaml")
    # 这里只保留原件。已采用插件框架的存档由启动时的统一检查汇总缺包和停用项。
    if check_general:
        backup_legacy_general_documents(
            config_path, backup_dir=backup_dir, active_yaml=(scripts, plans)
        )
    retire_baah_plans(config_path, backup_dir=backup_dir, document=plans)
    retired_hsr = retire_legacy_hsr_configs(
        config_path, backup_dir=backup_dir, scripts=scripts
    )
    return retired_hsr, any(
        kind == "UniversalPlanConfig" for _, kind, _ in _entries(plans)
    )


def retire_general_plans(
    config_path: Path,
    *,
    registered_plan_types: Collection[str],
    data_path: Path,
    backup_dir: Path,
    legacy_json: bool = False,
) -> None:
    """一次性拆分旧周计划。先复制文件，再提交账号，最后移除旧索引，重试不覆盖已保存的配置。"""
    from app.models.config.script import restore_staged_script_data

    plan_path = config_path / ("PlanConfig.json" if legacy_json else "plans.yaml")
    plans = _read_collection(plan_path)
    retired = {
        uid: body
        for uid, kind, body in _entries(plans)
        if kind == "UniversalPlanConfig"
    }
    if not retired:
        return
    # 旧开发包仍注册计划类型，激活账号时会丢弃 weekly。保留原档等待配套插件。
    if "UniversalPlanConfig" in registered_plan_types:
        raise RuntimeError("当前通用脚本插件仍使用计划表，请更新插件后重试周轮换迁移")

    scripts_path = config_path / (
        "ScriptConfig.json" if legacy_json else "scripts.yaml"
    )
    scripts = _read_collection(scripts_path)
    for path in (plan_path, scripts_path):
        target = backup_dir / "legacy-general-plugin" / path.name
        if path.is_file() and not target.exists():
            _utils_io.atomic_write(target, path.read_bytes())

    changed = False
    for sid, kind, script in _entries(scripts):
        if kind != "GeneralConfig":
            continue
        # 退役早于托管集合激活。上次删除若在索引提交前中断，原计划仍在暂存目录。
        restore_staged_script_data(data_path, UUID(sid))
        for uid, _, account in _entries(_users(script)):
            info = account.get("info", account.get("Info", {}))
            pid = info.pop("plan_id", info.pop("PlanMode", None))
            if pid in (None, "-", "Fixed"):
                continue
            changed = True
            body = retired.get(str(pid), {})
            plan = body.get("info", body.get("Info", {}))
            if (
                plan.get("mode", plan.get("Mode", "Weekly")) != "Weekly"
                or plan.get("script_id", plan.get("ScriptId")) != sid
            ):
                continue
            root = data_path / str(UUID(sid))
            source = root / "Plans" / str(UUID(str(pid)))
            weekly = root / str(UUID(uid)) / "Weekly"
            for day in (
                "Monday",
                "Tuesday",
                "Wednesday",
                "Thursday",
                "Friday",
                "Saturday",
                "Sunday",
            ):
                original = source / day / "ConfigFile"
                destination = weekly / day / "ConfigFile"
                if not original.is_dir() or destination.exists():
                    continue
                destination.parent.mkdir(parents=True, exist_ok=True)
                with TemporaryDirectory(dir=destination.parent) as temp:
                    staged = Path(temp) / "ConfigFile"
                    shutil.copytree(original, staged)
                    staged.rename(destination)
            account["weekly"] = {
                "enabled": True,
                "reset_hour": plan.get("reset_hour", plan.get("ResetHour", 4)),
                "reset_minute": plan.get("reset_minute", plan.get("ResetMinute", 0)),
            }
    if changed:
        _utils_io.write_file(scripts_path, scripts)
    order = "order" if "order" in plans else "instances"
    plans[order] = [item for item in plans[order] if str(item["uid"]) not in retired]
    for pid in retired:
        plans.get("data", plans).pop(pid)
    _utils_io.write_file(plan_path, plans)


def retire_baah_plans(
    config_path: Path,
    *,
    backup_dir: Path | None = None,
    document: dict[str, Any] | None = None,
) -> None:
    """归档并移除已停用的 MAS 计划，不接触 BAAH 原生配置。"""
    backup_dir = backup_dir or config_path.parent / "backup/migrations"
    path = config_path / "plans.yaml"
    if document is None:
        document = _read_collection(path)
    order = document.get("order", [])
    retired = {item["uid"] for item in order if item["type"] == "BAAHPlanConfig"}
    if not retired:
        return

    # 先保留完整原文件；备份失败就不改有效配置，重试也不覆盖已有备份。
    original = path.read_bytes()
    backup = backup_dir / "retired-baah-plans" / hashlib.sha256(original).hexdigest()
    target = backup / path.name
    if not target.exists():
        _utils_io.atomic_write(target, original)
    document["order"] = [item for item in order if item["uid"] not in retired]
    for uid in retired:
        document["data"].pop(uid, None)
    _utils_io.write_file(path, document)


def retire_legacy_hsr_configs(
    config_path: Path,
    *,
    backup_dir: Path | None = None,
    scripts: dict[str, Any] | None = None,
) -> list[str]:
    """归档并移除已退役的旧统一星铁托管及其队列引用。

    返回值是被移除或清理引用的托管名称；没有可移除项且无残留引用时返回空列表，
    不改写任何文件。原 ``scripts.yaml`` / ``queues.yaml`` 按字节归档到
    ``backup/migrations/retired-hsr-configs/<sha256>/``，备份失败时不修改活动配置。
    """
    backup_dir = backup_dir or config_path.parent / "backup/migrations"
    scripts_path = config_path / "scripts.yaml"
    queues_path = config_path / "queues.yaml"
    setting_path = config_path / "setting.yaml"
    if scripts is None:
        scripts = _read_collection(scripts_path)
    active = {str(item["uid"]) for item in scripts.get("order", [])}
    retired = {
        str(item["uid"]): scripts.get("data", {}).get(str(item["uid"]), {})
        for item in scripts.get("order", [])
        if item.get("type") == "HSRConfig"
    }
    # 历史 JSON 只用于补齐已不在活动配置里的旧 UID 的残留引用；
    # 已转换为 SRAConfig/M7AConfig 的同一 UID 仍在使用，不能按历史快照移除。
    bodies: dict[str, Any] = dict(retired)
    legacy_json = config_path / "legacy-json" / "ScriptConfig.json"
    if not legacy_json.is_file():
        legacy_json = backup_dir / "legacy-json/ScriptConfig.json"
    if legacy_json.is_file() and not is_blank_file(legacy_json):
        legacy = _utils_io.read_dict_file(legacy_json, allow_empty=True)
        for item in legacy.get("instances", []):
            if item.get("type") != "HSRConfig":
                continue
            uid = str(item["uid"])
            if uid in active:
                continue
            bodies.setdefault(uid, legacy.get(uid, {}))
    cleanup_ids = set(bodies)
    if not cleanup_ids:
        return []

    queues_update: dict[str, Any] | None = None
    if queues_path.is_file() and not is_blank_file(queues_path):
        queues = _utils_io.read_dict_file(queues_path, allow_empty=True)
        changed = False
        for _, _, queue in _entries(queues):
            items = queue.get("QueueItem")
            if not isinstance(items, dict):
                continue
            kept = []
            queue_changed = False
            for ref in items.get("order", []):
                uid = str(ref.get("uid"))
                body = items.get("data", {}).get(uid, {})
                script_id = str((body.get("Info") or {}).get("ScriptId", "-"))
                if script_id in cleanup_ids:
                    items.get("data", {}).pop(uid, None)
                    queue_changed = True
                    continue
                kept.append(ref)
            if queue_changed:
                items["order"] = kept
                changed = True
        if changed:
            queues_update = queues

    setting_update: dict[str, Any] | None = None
    if setting_path.is_file() and not is_blank_file(setting_path):
        setting = _utils_io.read_dict_file(setting_path, allow_empty=True)
        desktop = setting.get("DesktopSession")
        changed = False
        if isinstance(desktop, dict):
            for key in ("StartOnOpen", "Targets"):
                values = desktop.get(key)
                if isinstance(values, list):
                    kept = [v for v in values if str(v) not in cleanup_ids]
                    if kept != values:
                        desktop[key] = kept
                        changed = True
        if changed:
            setting_update = setting

    if not retired and queues_update is None and setting_update is None:
        return []

    original_scripts = (
        scripts_path.read_bytes()
        if scripts_path.is_file() and not is_blank_file(scripts_path)
        else None
    )
    original_queues = (
        queues_path.read_bytes()
        if queues_path.is_file() and not is_blank_file(queues_path)
        else None
    )
    digest = hashlib.sha256()
    digest.update(original_scripts or b"")
    digest.update(b"\0")
    digest.update(original_queues or b"")
    backup_dir = backup_dir / "retired-hsr-configs" / digest.hexdigest()

    def archive_if_needed(path: Path, data: bytes | None) -> None:
        if data is None:
            return
        target = backup_dir / path.name
        if not target.exists():
            _utils_io.atomic_write(target, data)

    archive_if_needed(scripts_path, original_scripts)
    archive_if_needed(queues_path, original_queues)

    # 先清引用、最后移除托管，中断后重启仍能凭 scripts.yaml 里的旧类型继续清理。
    if queues_update is not None:
        _utils_io.write_file(queues_path, queues_update)
    if setting_update is not None:
        _utils_io.write_file(setting_path, setting_update)
    if retired:
        scripts["order"] = [
            item
            for item in scripts.get("order", [])
            if str(item.get("uid")) not in retired
        ]
        for uid in retired:
            scripts.get("data", {}).pop(uid, None)
        _utils_io.write_file(scripts_path, scripts)

    return [
        str((body.get("Info") or {}).get("Name") or uid) for uid, body in bodies.items()
    ]
