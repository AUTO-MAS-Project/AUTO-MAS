"""自动任务只传声明内的配置值，权限由持有快照的宿主授予。"""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from .core.entry import ConfigEntry
from .fields.exposure import _has_opaque_type, _is_secret_type, is_secret_field
from .task_fields import _legacy_aliases, _private_task_inputs, _same_task_value
from .task_values import worker_fields

type Scope = Literal["script", "account", "plan", "service", "device", "global"]


def _visible_data(value, exported):
    """动态输入只取原始树与导出树的交集，不信任导出方注入的新内容。"""
    if isinstance(value, dict) and isinstance(exported, dict):
        return {
            key: _visible_data(item, exported[key])
            for key, item in value.items()
            if key in exported
        }
    if (
        isinstance(value, list)
        and isinstance(exported, list)
        and len(value) == len(exported)
    ):
        return [
            _visible_data(item, public)
            for item, public in zip(value, exported, strict=True)
        ]
    if not _same_task_value(value, exported):
        raise ValueError("动态字段与授权导出不一致，无法安全传输")
    return value


def _check_shape(value, exported):
    # 有类型字段可被整体替换。缺少嵌套成员时不能授权原对象，更不能用局部值覆盖。
    if isinstance(value, dict):
        if not isinstance(exported, dict):
            raise ValueError("嵌套配置未完整授权，无法建立可写视图")
        # 启动视图把 UUID 键编码成文本，Python 导出仍可能保留 UUID 对象。
        visible = {
            str(key) if isinstance(key, UUID) else key: item
            for key, item in exported.items()
        }
        if len(visible) != len(exported) or not value.keys() <= visible.keys():
            raise ValueError("嵌套配置未完整授权，无法建立可写视图")
        for key, child in value.items():
            _check_shape(child, visible[key])
    elif isinstance(value, list) and isinstance(exported, (list, tuple)):
        if len(value) != len(exported):
            raise ValueError("嵌套配置未完整授权，无法建立可写视图")
        for item, raw in zip(value, exported, strict=True):
            _check_shape(item, raw)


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
            for name, value in values.items():
                if _has_opaque_type(type(model).model_fields[name].annotation):
                    if name not in raw:
                        raise ValueError("缺少动态字段的授权导出")
                    values[name] = _visible_data(value, raw[name])
                elif name in raw:
                    _check_shape(value, raw[name])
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


def _blocked(excluded: dict, group: str, name: str | None = None) -> bool:
    rule = excluded.get(group)
    return rule is True or (isinstance(rule, set) and name in rule)
