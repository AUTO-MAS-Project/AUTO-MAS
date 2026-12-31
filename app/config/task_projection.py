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
from .fields import unwrap_ann
from .fields.exposure import can_project_field

if TYPE_CHECKING:
    from collections.abc import Collection


from .fields.exposure import _has_opaque_type, _is_secret_type, is_secret_field
from .task_fields import _legacy_aliases, _private_task_inputs, _same_task_value
from .task_values import worker_fields

type Scope = Literal["script", "account", "plan", "service", "device", "global"]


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


def member_snapshot(root: ConfigEntry, entry: ConfigEntry, scope: Scope) -> dict:
    """新成员也须经过根条目的导出裁剪，包含事务中刚加入的成员。"""
    path = []
    current = entry
    projected = entry.effective
    if projected.deleted:
        # 工作区已删的实例仍可出现在已发布 data 中。仅在导出副本上还原其可见性。
        projected = projected.model_copy()
        projected._deleted = False
    while current is not root:
        collection = current.parent
        if not isinstance(collection, ConfigCollection) or not isinstance(
            owner := collection.parent, ConfigEntry
        ):
            raise ValueError("成员不在租用的配置树内")
        name = next(
            key
            for key in type(owner)._cfg_collection_fields
            if owner.__dict__[key] is collection
        )
        path.append((name, str(current.uid)))
        # 父条目可能仍指向已发布集合。只替换导出路径，不修改原生配置或工作区。
        items = collection.effective
        shadow = items.model_copy(
            update={"data": {**items.data, current.uid: projected}}
        )
        projected = owner.effective.model_copy(update={name: shadow})
        current = owner
    payload = projected.model_dump(mode="python", context={"audience": "export"})
    for name, uid in reversed(path):
        payload = payload.get(name, {}).get("data", {}).get(uid)
        if not isinstance(payload, dict):
            raise ValueError("成员不在租约的授权导出内")
    return _snapshot(entry.effective, scope, frozenset(), payload)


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
    return any(
        isinstance(row := payload.get(name), dict) and row.get(column) == key
        for name, column in locations
    )


def _blocked(excluded: dict, group: str, name: str | None = None) -> bool:
    rule = excluded.get(group)
    return rule is True or (isinstance(rule, set) and name in rule)
