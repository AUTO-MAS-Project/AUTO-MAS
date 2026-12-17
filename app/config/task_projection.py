"""按实际配置声明筛选既有导出；不改变插件序列化器收到的输入形状。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

from .core.collection import ConfigCollection
from .core.entry import ConfigEntry
from .fields import LegacyMarker
from .task_fields import _legacy_aliases, _private_task_inputs

if TYPE_CHECKING:
    from collections.abc import Collection


def _blocked(excluded: dict[str, Any], group: str, name: str | None = None) -> bool:
    rule = excluded.get(group)
    return rule is True or isinstance(rule, set) and name in rule


def _collection_input(collection: ConfigCollection, payload: dict) -> dict:
    raw = payload.get("data")
    if not isinstance(raw, dict):
        return {"order": [], "data": {}}
    order = []
    data = {}
    # 只保留实际声明的成员、类型及顺序，绝不接受序列化器添上的陌生节点。
    for row in collection.order:
        uid = str(row.uid)
        value = raw.get(uid)
        item = collection.data.get(row.uid)
        if (
            isinstance(value, dict)
            and isinstance(item, ConfigEntry)
            and not item.deleted
        ):
            order.append({"uid": uid, "type": row.type})
            data[uid] = _projected_input(item, value)
    return {"order": order, "data": data}


def _projected_input(
    entry: ConfigEntry, payload: dict, extra_groups: Collection[str] = ()
) -> dict:
    cls = type(entry)
    excluded = _private_task_inputs(entry)
    excluded.update(dict.fromkeys(extra_groups, True))
    aliases = _legacy_aliases(cls)
    groups = {
        group: set(type(entry.__dict__[group]).model_fields)
        for group in cls._cfg_group_fields
    }
    for group, name in aliases:
        groups.setdefault(group, set()).add(name)
    collections = dict.fromkeys(cls._cfg_collection_fields)
    for name in cls._cfg_collection_fields:
        collections[name] = name
        for marker in cls.model_fields[name].metadata:
            if isinstance(marker, LegacyMarker) and marker.group == "":
                collections[marker.name] = name

    result = {}
    for group, value in payload.items():
        if _blocked(excluded, group) or not isinstance(value, dict):
            continue
        if (canonical := collections.get(group)) is not None:
            if not _blocked(excluded, canonical):
                result[group] = _collection_input(entry.__dict__[canonical], value)
        elif (fields := groups.get(group)) is not None:
            result[group] = {
                key: field_value
                for key, field_value in value.items()
                if key in fields
                and not _blocked(excluded, group, key)
                and not any(
                    _blocked(excluded, g, n) for g, n in aliases.get((group, key), ())
                )
            }
    return result


def _export_task_input(
    entry: ConfigEntry,
    *,
    audience: Literal["export", "persist"] = "export",
    extra_groups: Collection[str] = (),
) -> dict:
    """保持专项自定义导出契约，按真实组、列和已声明旧键筛选后才进消息。"""
    return _projected_input(
        entry,
        entry.model_dump(mode="json", context={"audience": audience}),
        extra_groups,
    )


def _has_projected_reference(
    entry: ConfigEntry, payload: dict, group: str, field: str, key: UUID
) -> bool:
    """只有确实投影了当前引用才查询额外资源；不再猜测权限或暴露私有 UUID。"""
    canonical = group, field
    locations = [
        canonical,
        *(
            alias
            for alias, targets in _legacy_aliases(type(entry)).items()
            if canonical in targets
        ),
    ]
    for name, column in locations:
        row = payload.get(name)
        if isinstance(row, dict) and isinstance(value := row.get(column), str):
            try:
                if UUID(value) == key:
                    return True
            except ValueError:
                pass
    return False
