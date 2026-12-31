"""按实际配置声明筛选既有导出；不改变插件序列化器收到的输入形状。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence, Set
from types import UnionType
from typing import TYPE_CHECKING, Any, Literal, Union, get_args, get_origin
from uuid import UUID

from pydantic import BaseModel, RootModel
from pydantic_core import to_jsonable_python

from .core.collection import ConfigCollection
from .core.entry import ConfigEntry
from .fields import LegacyMarker, unwrap_ann
from .fields.exposure import can_project_field
from .fields.hints import legacy_aliases
from .task_fields import _private_task_inputs

if TYPE_CHECKING:
    from collections.abc import Collection


def _blocked(excluded: dict[str, Any], group: str, name: str | None = None) -> bool:
    rule = excluded.get(group)
    return rule is True or isinstance(rule, set) and name in rule


def _selection(options: dict | None, key: Any) -> dict:
    """只下传容器的筛选参数。成员是否入选交给原生序列化器。"""
    if not options:
        return {}
    return {
        name: rule[key]
        for name in ("include", "exclude")
        if isinstance(rule := options.get(name), dict)
        and isinstance(rule.get(key), (set, dict))
    }


def _project_model(
    value: dict,
    source: BaseModel | None,
    *,
    models: Collection[type[BaseModel]] = (),
    selection: dict | None = None,
    by_alias: bool | None = None,
    allowed: Collection[str] | None = None,
) -> dict:
    """按序列化后的实际键名保留公开值。若别名冲突，任一受保护声明都优先。"""
    result: dict[str, Any] = {}
    blocked = set()
    if source is not None:
        models = (type(source),)
    for model in models:
        aliases = (
            model.model_config.get("serialize_by_alias", False)
            if by_alias is None
            else by_alias
        )
        for name, spec in model.model_fields.items():
            key = (
                spec.serialization_alias
                if aliases and spec.serialization_alias is not None
                else name
            )
            if key not in value or key in blocked:
                continue
            public = can_project_field(spec) if allowed is None else name in allowed
            if not public:
                blocked.add(key)
                result.pop(key, None)
                continue
            result[key] = _project_nested(
                result.get(key, value[key]),
                spec.annotation,
                by_alias,
                source=source.__dict__.get(name) if source is not None else None,
                selection=_selection(selection, name),
            )
    return {key: result[key] for key in value if key in result}


def _project_nested(
    value: Any,
    annotation: Any,
    by_alias: bool | None = None,
    *,
    source: Any = None,
    selection: dict | None = None,
) -> Any:
    """序列化会把模型与映射都变成字典。以宿主实际存储值选分支，不重跑输入校验。"""
    if isinstance(source, RootModel):
        # RootModel 直接序列化根值，筛选参数也作用于该值，不额外包一层 "root"。
        field = type(source).model_fields["root"]
        if not can_project_field(field):
            return None
        return _project_nested(
            value, field.annotation, by_alias, source=source.root, selection=selection
        )
    if not isinstance(value, (dict, list, tuple)):
        return value
    base, _ = unwrap_ann(annotation)
    origin, args = get_origin(base), get_args(base)
    if isinstance(value, dict):
        if isinstance(source, BaseModel):
            return _project_model(value, source, by_alias=by_alias, selection=selection)
        branches = args if origin in (Union, UnionType) else (base,)
        models = []
        for branch in branches:
            kind, _ = unwrap_ann(branch)
            if isinstance(kind, type) and issubclass(kind, BaseModel):
                models.append(kind)
            container = get_origin(kind)
            if (
                isinstance(container, type)
                and issubclass(container, Mapping)
                and len(get_args(kind)) == 2
                and (isinstance(source, Mapping) or kind is base)
            ):
                return _project_mapping(
                    value, source, get_args(kind)[1], by_alias, selection
                )
        # 自定义序列化可能重排或改名，不能定位原值时按声明保守裁剪。
        if models:
            return _project_model(
                value, None, models=models, by_alias=by_alias, selection=selection
            )
    if origin in (Union, UnionType):
        for choice in args:
            value = _project_nested(
                value, choice, by_alias, source=source, selection=selection
            )
    elif (
        isinstance(value, (list, tuple))
        and args
        and isinstance(origin, type)
        and issubclass(origin, (Sequence, Set))
    ):
        fixed = origin is tuple and args[-1] is not Ellipsis
        # 只序列化下标，避免 include / exclude 改变位置后按错误的联合分支筛选。
        indices = range(len(value))
        aligned = isinstance(source, (list, tuple))
        if aligned and len(value) != len(source):
            selected = to_jsonable_python(list(range(len(source))), **(selection or {}))
            aligned = len(selected) == len(value)
            if aligned:
                indices = selected
        return type(value)(
            _project_nested(
                item,
                args[i] if fixed else args[0],
                by_alias,
                source=source[i] if aligned else None,
                selection=_selection(selection, i),
            )
            for i, item in zip(indices, value, strict=True)
        )
    return value


def _project_mapping(
    value: dict,
    source: Any,
    item_type: Any,
    by_alias: bool | None,
    selection: dict | None,
) -> dict:
    original = source if isinstance(source, Mapping) else {}
    keys = {}
    if original and not value.keys() <= original.keys():
        # JSON 会将整数、UUID 等映射键转为字符串。仍由原生编码器决定键名。
        names = list(original)
        encoded = to_jsonable_python({key: i for i, key in enumerate(names)})
        keys = {name: names[i] for name, i in encoded.items()}
    result = {}
    for key, item in value.items():
        raw_key = keys.get(key, key)
        result[key] = _project_nested(
            item,
            item_type,
            by_alias,
            source=original.get(raw_key),
            selection=_selection(selection, raw_key),
        )
    return result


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
    aliases = legacy_aliases(cls)
    groups = {
        group: dict(type(entry.__dict__[group]).model_fields)
        for group in cls._cfg_group_fields
    }
    for (group, name), targets in aliases.items():
        source, field = targets[0]
        groups.setdefault(group, {}).setdefault(name, groups[source][field])
    collections = dict.fromkeys(cls._cfg_collection_fields)
    for name in cls._cfg_collection_fields:
        collections[name] = name
        for marker in cls.model_fields[name].metadata:
            if isinstance(marker, LegacyMarker) and marker.group == "":
                collections[marker.name] = name

    def original(group: str, key: str) -> Any:
        if targets := aliases.get((group, key)):
            group, key = targets[0]
        return entry.__dict__[group].__dict__.get(key)

    result = {}
    for group, value in payload.items():
        if _blocked(excluded, group) or not isinstance(value, dict):
            continue
        if (canonical := collections.get(group)) is not None:
            if not _blocked(excluded, canonical):
                result[group] = _collection_input(entry.__dict__[canonical], value)
        elif (fields := groups.get(group)) is not None:
            result[group] = {
                key: _project_nested(
                    field_value, fields[key].annotation, source=original(group, key)
                )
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
            for alias, targets in legacy_aliases(type(entry)).items()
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
