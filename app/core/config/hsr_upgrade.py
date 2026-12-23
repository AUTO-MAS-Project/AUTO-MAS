"""将原 HSR 的账号和队列分配给独立的 SRA、三月七托管。"""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from app.plugin.runtime.legacy_game_config import collection_entries, legacy_users
from app.utils import io, normalize_base_source

type Document = dict[str, Any]
type Targets = dict[str, dict[str, str]]
_ENGINES = ("SRA", "M7A")
_DEFAULTS = {
    "Daily": True,
    "ReceiveRewards": True,
    "DivergentUniverse": False,
    "CurrencyWars": False,
}


def _yaml_collection(entries: Document) -> Document:
    """把早期 JSON 内嵌集合转换成具备相同 ID 的 YAML 集合。"""
    result: Document = {"order": [], "data": {}}
    for uid, kind, body in collection_entries(entries):
        if uid in result["data"]:
            raise ValueError("星铁旧集合身份重复")
        result["order"].append({"uid": uid, "type": kind})
        result["data"][uid] = deepcopy(body)
    return result


def hsr_json_payload(script: Document) -> Document:
    """只整理集合结构，插件就绪前不把旧字段交给新模型。"""
    result = dict(script)
    users = _yaml_collection(legacy_users(script))
    result.pop("SubConfigsInfo", None)
    result["UserData"] = users
    for user in users["data"].values():
        nested = user.pop("SubConfigsInfo", {})
        hooks = nested.get("Notify_CustomWebhooks", user.get("Notify_CustomWebhooks"))
        if hooks is not None:
            user["Notify_CustomWebhooks"] = _yaml_collection(hooks)
    return result


def _engines(script: Document, user: Document) -> set[str]:
    """还原旧版的计划归属、模块开关、账号覆盖和单安装回退。"""
    info = user.get("Info", {})
    source = normalize_base_source(info.get("Base", info.get("Mode")))
    cloud = script.get("Game", {}).get("Platform") == "Cloud"
    installed = {k for k in _ENGINES if script.get("Info", {}).get(k + "Path")}
    if source == "native":
        selected = {k for k in _ENGINES if user.get("Control", {}).get(k)}
        return {"M7A"} if cloud else selected or installed

    plan = user if source == "independent" else script
    overrides = plan.get("Managed", {}).get("TaskMapping", {})
    if isinstance(overrides, str):
        try:
            overrides = json.loads(overrides)
        except json.JSONDecodeError:
            overrides = {}
    enabled = plan.get("TaskSwitch", {})
    result = set()
    for key, default in _DEFAULTS.items():
        if not enabled.get(key, default):
            continue
        if cloud:
            return {"M7A"}
        engine = overrides.get(key) if isinstance(overrides, dict) else None
        if engine not in _ENGINES:
            engine = script.get("TaskMapping", {}).get(key)
        if engine not in _ENGINES:
            engine = "SRA"
        if installed and engine not in installed:
            engine = next(iter(installed))
        result.add(engine)
    return result


def _extra_uid(uid: str, target: str) -> str:
    """重试时使用相同的拆分身份，原始历史记录不重复入账。"""
    return str(uuid5(NAMESPACE_URL, f"auto-mas/hsr/{uid}/{target}"))


def _script(script: Document, engine: str, *, split: bool) -> Document:
    info = script.get("Info", {})
    name = info.get("Name", "HSR")
    run = script.get("Run", {})
    timeout = max(run.get("DailyTimeLimit", 20), run.get("WeeklyTimeLimit", 60))
    item: Document = {
        "info": {"name": f"{name} ({engine})" if split else name},
        "users": {"order": [], "data": {}},
        "run": {},
    }
    for group in ("run", "Run"):
        if "failure_replay_enabled" in script.get(group, {}):
            item["run"]["failure_replay_enabled"] = script[group][
                "failure_replay_enabled"
            ]
            break
    if engine == "SRA":
        root = info.get("SRAPath")
        item["instance"] = {
            "exe_path": str(Path(root) / "SRA-cli.exe") if root else "",
            "run_timeout": min(1440, timeout),
        }
    else:
        item["info"]["path"] = info.get("M7APath") or None
        item["run"].update(
            run_time_limit=timeout,
            run_times_limit=run.get("RunTimesLimit", 3),
            hard_time_limit=max(120, timeout),
        )
        update = script.get("Update", {})
        item["updates"] = {
            "auto_update_mode": "Off"
            if update.get("AutoUpdateMode") == "Off"
            else "BeforeRun",
            "source": update.get("M7ASource", "GitHub"),
            "channel": update.get("Channel", "stable"),
            "mirror_chyan_cdk": update.get("MirrorChyanCDK", ""),
        }
    return item


def _rewrite_queue(items: Document, targets: dict[str, Targets]) -> None:
    """保持星期、顺序和账号范围。显式子集不能因拆分后为空而变成全部。"""
    order = []
    data = items["data"]
    for ref in items["order"]:
        uid = ref["uid"]
        original = data[uid]
        info = original.get("Info", {})
        branches = targets.get(info.get("ScriptId", "-"))
        if branches is None:
            order.append(ref)
            continue
        selected = info.get("UserIds")
        del data[uid]
        first = True
        for script_uid, users in branches.items():
            ids = (
                [users[u] for u in selected if u in users]
                if selected is not None
                else None
            )
            if ids == []:
                continue
            new_uid = uid if first else _extra_uid(uid, script_uid)
            if new_uid in data:
                raise ValueError("星铁拆分后的队列项身份重复")
            first = False
            item = deepcopy(original)
            item["Info"]["ScriptId"] = script_uid
            if ids is not None:
                item["Info"]["UserIds"] = ids
            data[new_uid] = item
            order.append({**ref, "uid": new_uid})
    items["order"] = order


def _assignments(script: Document) -> dict[str, list[tuple[str, Document]]]:
    """空托管和没有任何生效模块的账号按双引擎保留。"""
    result: dict[str, list[tuple[str, Document]]] = {k: [] for k in _ENGINES}
    accounts = legacy_users(script)
    for uid, _, user in collection_entries(accounts):
        engines = _engines(script, user)
        for key in _ENGINES:
            if not engines or key in engines:
                result[key].append((uid, user))
    return {key: users for key, users in result.items() if users} or result


def target_types(script: Document) -> list[str]:
    return [engine + "Config" for engine in _assignments(script)]


def _account(script: Document, user: Document, engine: str) -> Document:
    old = user["Info"]
    notify = user.get("Notify", {})
    result: Document = {
        "info": {
            "name": old.get("Name", "新账号"),
            "enabled": False,
            "notes": old.get("Notes", "无"),
            "remained_day": old.get("RemainedDay", -1),
        },
        "notify": {
            field: notify[key]
            for key, field in (
                ("Enabled", "enabled"),
                ("IfSendMail", "if_send_mail"),
                ("ToAddress", "to_address"),
                ("IfServerChan", "if_server_chan"),
                ("ServerChanKey", "server_chan_key"),
                ("IfSendStatistic", "if_send_statistic"),
            )
            if key in notify
        },
    }
    if "Notify_CustomWebhooks" in user:
        result["custom_webhooks"] = deepcopy(user["Notify_CustomWebhooks"])
    if engine == "SRA":
        result["account"] = {"plan_name": script.get("Info", {}).get("SRAProfile", "")}
    else:
        # MAS 登录名并非上游 UID；main 会执行完整任务，不能当作旧模块的等价任务。
        result["info"].update(task="", account="")
    return result


def _split(scripts: Document) -> dict[str, Targets]:
    targets: dict[str, Targets] = {}
    data = scripts["data"]
    order = []
    for ref in scripts["order"]:
        if ref["type"] != "HSRConfig":
            order.append(ref)
            continue
        uid = ref["uid"]
        script = data.pop(uid)
        assignments = _assignments(script)
        targets[uid] = {}
        seen = set()
        for index, (engine, accounts) in enumerate(assignments.items()):
            sid = uid if index == 0 else _extra_uid(uid, engine)
            if sid in data:
                raise ValueError("旧 HSR 托管拆分身份重复")
            item = _script(script, engine, split=len(assignments) > 1)
            users = item["users"]
            mapping: dict[str, str] = {}
            for old_id, account in accounts:
                user_id = _extra_uid(old_id, sid) if old_id in seen else old_id
                seen.add(old_id)
                mapping[old_id] = user_id
                users["data"][user_id] = _account(script, account, engine)
                users["order"].append({"uid": user_id, "type": engine + "UserConfig"})
            order.append({"uid": sid, "type": engine + "Config"})
            data[sid] = item
            targets[uid][sid] = mapping
    scripts["order"] = order
    return targets


def migrate_hsr(root: Path, registered: set[str]) -> bool:
    """插件就绪后再拆分。先原子写队列，最后以托管类型切换标记完成。"""
    path = root / "scripts.yaml"
    if not path.is_file():
        return False
    scripts = io.read_dict_file(path, allow_empty=True)
    old = [ref for ref in scripts.get("order", []) if ref["type"] == "HSRConfig"]
    if not old:
        return False
    for ref in old:
        missing = set(target_types(scripts["data"][ref["uid"]])) - registered
        if missing:
            raise ValueError(f"迁移星铁托管所需的插件未就绪：{sorted(missing)}")
    targets = _split(scripts)
    queues_path = root / "queues.yaml"
    if queues_path.is_file():
        queues = io.read_dict_file(queues_path, allow_empty=True)
        # 中途退出时根据首次升级原件重建，避免重复展开同一条队列引用。
        original = root / "legacy-hsr-plugin" / "queues.yaml"
        if not original.is_file():
            # 聚合 JSON 先按旧类转为 YAML，这份原件也用于中断恢复。
            original.parent.mkdir(exist_ok=True)
            io.atomic_write(original, queues_path.read_bytes())
        before = io.read_dict_file(original, allow_empty=True)
        updated = deepcopy(before)
        for _, _, queue in collection_entries(updated):
            if "QueueItem" in queue:
                _rewrite_queue(queue["QueueItem"], targets)
        if updated != queues:
            if queues != before:
                raise ValueError("星铁迁移期间队列有其他改动，已保留当前队列")
            io.write_file(queues_path, updated)
    io.write_file(path, scripts)
    return True


def has_migrated_hsr(root: Path) -> bool:
    """只在插件接手的升级段核实拆分，正常启动不访问旧备份。"""
    archive = root / "legacy-hsr-plugin"
    current = root / "scripts.yaml"
    if not archive.is_dir() or not current.is_file():
        return False
    ids = {
        ref["uid"]
        for ref in io.read_dict_file(current, allow_empty=True).get("order", [])
        if ref["type"] in {"SRAConfig", "M7AConfig"}
    }
    for name in ("scripts.yaml", "ScriptConfig.json"):
        source = archive / name
        if not source.is_file():
            continue
        old = io.read_dict_file(source, allow_empty=True)
        if any(
            ref["type"] == "HSRConfig" and ref["uid"] in ids
            for ref in old.get("order", old.get("instances", []))
        ):
            return True
    return False
