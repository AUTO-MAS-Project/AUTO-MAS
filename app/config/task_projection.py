"""自动任务只传声明内的配置值，权限由持有快照的宿主授予。"""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from .core.entry import ConfigEntry
from .fields.exposure import _has_opaque_type, _is_secret_type, is_secret_field
from .task_fields import _legacy_aliases, _private_task_inputs
from .task_values import worker_fields

type Scope = Literal["script", "account", "plan", "service", "device", "global"]


def task_snapshot(
    entry: ConfigEntry, scope: Scope, *, excluded_groups: frozenset[str] = frozenset()
) -> dict:
    """从已提交的声明字段取值。托管启动时绝不序列化账号集合。

    有租约的资源还要尊重拥有者在公开导出中主动省略的字段。
    只有账号和设备的授权导出可以携带其运行凭据。
    """
    exported = (
        entry.model_dump(mode="python", context={"audience": "export"})
        if scope in ("account", "plan", "device")
        else None
    )
    return _snapshot(entry, scope, excluded_groups, exported)


def _snapshot(
    entry: ConfigEntry, scope: Scope, denied: frozenset[str], exported: dict | None
) -> dict:
    cls = type(entry)
    credentials = scope in ("account", "device")
    excluded = _private_task_inputs(entry, masked=not credentials)
    storage = object.__getattribute__(entry, "__dict__")
    result = {}
    # 旧版自定义导出可以收窄授权，不能借改名增加列或用其它账号替换内容。
    aliases = _legacy_aliases(cls)
    for group in cls._cfg_group_fields:
        rule = excluded.get(group)
        if group in denied or rule is True:
            continue
        model = storage[group]
        values = worker_fields(model, excluded=rule or (), data_input=scope != "global")
        if exported is not None:
            raw = exported.get(group)
            raw = raw if isinstance(raw, dict) else {}
            visible = set(raw)
            for (old_group, old_name), targets in aliases.items():
                old = exported.get(old_group)
                if isinstance(old, dict) and old_name in old:
                    visible.update(name for g, name in targets if g == group)
            values = {name: value for name, value in values.items() if name in visible}
            if credentials:
                for name, field in type(model).model_fields.items():
                    if (
                        name in raw
                        and not field.exclude
                        and name not in (rule or ())
                        and is_secret_field(field)
                        and not _is_secret_type(field.annotation)
                        and not _has_opaque_type(field.annotation)
                    ):
                        values[name] = raw[name]
        result[group] = values

    for name in cls._cfg_collection_fields:
        if (
            (scope == "script" and name == "users")
            or name in denied
            or excluded.get(name) is True
        ):
            continue
        collection = storage[name]
        rows = None
        if exported is not None:
            raw = exported.get(name)
            if not isinstance(raw, dict) or not isinstance(raw.get("data"), dict):
                continue
            rows = raw["data"]
        order, data = [], {}
        for row in collection.order:
            uid = str(row.uid)
            item = collection.data.get(row.uid)
            payload = rows.get(uid) if rows is not None else None
            if (
                not isinstance(item, ConfigEntry)
                or item.deleted
                or rows is not None
                and not isinstance(payload, dict)
            ):
                continue
            order.append({"uid": uid, "type": row.type})
            data[uid] = _snapshot(item, scope, denied, payload)
        result[name] = {"order": order, "data": data}
    return result


def _has_projected_reference(payload: dict, group: str, field: str, key: UUID) -> bool:
    """仅给实际下发的引用预约计划。"""
    return payload.get(group, {}).get(field) == key
