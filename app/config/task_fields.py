"""宿主自动任务的配置字段语义；不授予锁票据，也不是公开 SDK。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum, auto
from functools import lru_cache
from typing import TYPE_CHECKING, Any, get_args

from pydantic import BaseModel

from .fields import (
    LegacyMarker,
    RefField,
    UiVisibility,
    is_reactive_model_field,
    unwrap_ann,
)
from .fields.exposure import _has_opaque_type, is_secret_field

if TYPE_CHECKING:
    from pydantic.fields import FieldInfo

    from .core.entry import ConfigEntry
    from .core.group import ConfigGroup
    from .core.node import ConfigNode


class _TaskField(Enum):
    """由配置拥有者声明用途；任何声明都不能放宽既有锁与对象约束。"""

    INPUT = auto()
    RESULT = auto()
    PREPARED = auto()
    HOST = auto()
    BINDING = auto()
    LEGACY_RESULT = auto()  # 仅保留迁移前的 JSON 字符串记录。


@dataclass
class _TaskWrites:
    root: ConfigEntry
    accounts: ConfigNode | None = None
    read_only: bool = False
    active: bool = True


_writes: ContextVar[tuple[_TaskWrites, ...]] = ContextVar(
    "config_task_writes", default=()
)
_binding: ContextVar[ConfigEntry | None] = ContextVar(
    "config_task_binding", default=None
)


@contextmanager
def _task_writes(
    root: ConfigEntry, *, accounts: ConfigNode | None = None, read_only: bool = False
) -> Iterator[None]:
    stack = _writes.get()
    if stack:
        current = stack[-1]
        if (
            current.active
            and current.root is root
            and current.accounts is accounts
            and current.read_only == read_only
        ):
            yield
            return
    scope = _TaskWrites(root, accounts, read_only)
    token = _writes.set((*stack, scope))
    try:
        yield
    finally:
        scope.active = False
        _writes.reset(token)


@contextmanager
def _temporary_binding(entry: ConfigEntry) -> Iterator[None]:
    """设备拥有者只补当前分身快照的订阅绑定，不改变持久角色。"""
    with _task_writes(entry):
        token = _binding.set(entry)
        try:
            yield
        finally:
            _binding.reset(token)


def _in_temporary_binding() -> bool:
    return _binding.get() is not None


def _matching_task_writes(entry: ConfigNode) -> tuple[_TaskWrites, ...]:
    scopes = _writes.get()
    if not scopes:
        return ()
    node: ConfigNode | None = entry
    ancestors = set()
    while node is not None:
        ancestors.add(id(node))
        node = node.parent
    matches = tuple(scope for scope in scopes if id(scope.root) in ancestors)
    if any(not scope.active for scope in matches):
        raise ValueError("自动任务的配置写入作用域已结束")
    return matches


def _under_task_writes(entry: ConfigNode) -> bool:
    return bool(_matching_task_writes(entry))


def _require_task_result_entry(entry: ConfigEntry) -> None:
    # 账号 RPC 的窄作用域不覆盖宿主原托管的规则；信号跨节点仍复核两层。
    for scope in _matching_task_writes(entry):
        if scope.read_only:
            raise ValueError("执行前检查只读取任务配置")
        if entry is not scope.root and (
            scope.accounts is None or entry.parent is not scope.accounts
        ):
            raise ValueError("自动任务不能修改嵌套配置")


def _typed_key(value: Any) -> tuple[type, Any]:
    """仅用于本身可哈希的键/集合成员；成员里的类型同样有意义。"""
    if isinstance(value, tuple):
        return type(value), tuple(map(_typed_key, value))
    if isinstance(value, frozenset):
        return type(value), frozenset(map(_typed_key, value))
    if isinstance(value, Decimal):
        return type(value), value.as_tuple()
    if isinstance(value, float):
        return type(value), value.hex()
    return type(value), value


def _same_task_value(left: Any, right: Any) -> bool:
    """自动任务的发布与所有者保护匹配真实类型，而非 Python 数值相等。"""
    if left is right:
        return True
    if type(left) is not type(right):
        return False
    if isinstance(left, (list, tuple)):
        return len(left) == len(right) and all(
            _same_task_value(a, b) for a, b in zip(left, right, strict=True)
        )
    if isinstance(left, dict):
        right_values = {_typed_key(key): value for key, value in right.items()}
        return len(left) == len(right) and all(
            (key_type := _typed_key(key)) in right_values
            and _same_task_value(value, right_values[key_type])
            for key, value in left.items()
        )
    if isinstance(left, (set, frozenset)):
        return set(map(_typed_key, left)) == set(map(_typed_key, right))
    if isinstance(left, BaseModel):
        return all(
            _same_task_value(left.__dict__.get(name), right.__dict__.get(name))
            for name in type(left).model_fields
        ) and _same_task_value(left.model_extra, right.model_extra)
    return bool(_typed_key(left) == _typed_key(right))


def _group_type(annotation: object) -> type[ConfigGroup] | None:
    from .core.group import ConfigGroup

    cls, _ = unwrap_ann(annotation)
    return cls if isinstance(cls, type) and issubclass(cls, ConfigGroup) else None


def _roles(field: FieldInfo | None) -> set[_TaskField]:
    if field is None:
        return set()
    _, metadata = unwrap_ann(field.annotation)
    return {
        flag for flag in (*field.metadata, *metadata) if isinstance(flag, _TaskField)
    }


@lru_cache(maxsize=512)
def _group_specs(cls: type[ConfigEntry], group: str) -> tuple[FieldInfo, ...]:
    return tuple(
        field
        for base in cls.__mro__
        if (field := getattr(base, "model_fields", {}).get(group)) is not None
    )


def _group_roles(cls: type[ConfigEntry], group: str) -> frozenset[_TaskField]:
    roles = {role for spec in _group_specs(cls, group) for role in _roles(spec)}
    # 专项用只读字段投影设备时，其持久化来源同样不允许作为任务结果回写。
    if group in getattr(cls, "game_binding_groups", ()):
        roles.add(_TaskField.BINDING)
    return frozenset(roles)


@lru_cache(maxsize=4096)
def _field_specs(
    cls: type[ConfigEntry], model: type[BaseModel], group: str, name: str
) -> tuple[FieldInfo, ...]:
    # 重声明字段或分组不能抹掉原型中的所有权、秘密、引用和冻结声明。
    groups = {model}
    for spec in _group_specs(cls, group):
        if source := _group_type(spec.annotation):
            groups.add(source)
    return tuple(
        field
        for source in groups
        for base in source.__mro__
        if (field := getattr(base, "model_fields", {}).get(name)) is not None
    )


def _field_roles(
    cls: type[ConfigEntry], model: type[BaseModel], group: str, name: str
) -> frozenset[_TaskField]:
    return frozenset(
        role for spec in _field_specs(cls, model, group, name) for role in _roles(spec)
    )


@lru_cache(maxsize=512)
def _legacy_aliases(
    cls: type[ConfigEntry],
) -> dict[tuple[str, str], tuple[tuple[str, str], ...]]:
    aliases: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for group in cls._cfg_group_fields:
        model = _group_type(cls.model_fields[group].annotation)
        if model is not None:
            for name, field in model.model_fields.items():
                for marker in field.metadata:
                    if isinstance(marker, LegacyMarker):
                        key = marker.group, marker.name
                        if key != (group, name):
                            aliases.setdefault(key, []).append((group, name))
    return {key: tuple(targets) for key, targets in aliases.items()}


def _contains_restricted_member(
    annotation: object, *, private: bool, metadata=(), parents=()
) -> bool:
    """文档按字段替换：嵌入私有列不下发，含受限列不能整列写回。"""
    from .fields.encrypted import EncryptedMarker
    from .types import PathPolicy

    if annotation in parents:
        return False
    base, extra = unwrap_ann(annotation)
    for marker in (*metadata, *extra):
        if (
            marker is _TaskField.HOST
            or not private
            and (
                isinstance(marker, (PathPolicy, RefField, EncryptedMarker))
                or isinstance(marker, _TaskField)
                and marker is not _TaskField.RESULT
            )
        ):
            return True
    if not private and _has_opaque_type(base):
        return True
    lineage = (*parents, annotation)
    if isinstance(base, type) and issubclass(base, BaseModel):
        return any(
            (
                not private
                and (
                    is_secret_field(field)
                    or is_reactive_model_field(field)
                    or field.exclude
                    or field.frozen
                )
            )
            or _contains_restricted_member(
                field.annotation,
                private=private,
                metadata=field.metadata,
                parents=lineage,
            )
            for model in base.__mro__
            for field in getattr(model, "model_fields", {}).values()
        )
    return any(
        _contains_restricted_member(arg, private=private, parents=lineage)
        for arg in get_args(base)
    )


def _has_legacy_json_codec(field: FieldInfo) -> bool:
    from .types import JsonDictString, JsonListString

    markers = (*get_args(JsonDictString)[1:], *get_args(JsonListString)[1:])
    return any(marker in markers for marker in field.metadata)


def _task_field(entry: ConfigEntry, group: str, name: str) -> _TaskField:
    cls = type(entry)
    model = type(entry.__dict__[group])
    field = model.model_fields[name]
    if group in cls._task_host_private_groups:
        return _TaskField.HOST
    roles = _group_roles(cls, group) | _field_roles(cls, model, group, name)
    for role in (
        _TaskField.HOST,
        _TaskField.PREPARED,
        _TaskField.INPUT,
        _TaskField.BINDING,
    ):
        if role in roles:
            return role
    if (
        (group, name) in _legacy_aliases(cls)
        or any(
            spec.exclude or spec.frozen or is_secret_field(spec)
            for spec in _group_specs(cls, group)
        )
        or any(
            is_secret_field(spec)
            or is_reactive_model_field(spec)
            or spec.exclude
            or spec.frozen
            or _contains_restricted_member(
                spec.annotation, private=False, metadata=spec.metadata
            )
            for spec in _field_specs(cls, model, group, name)
        )
        or entry._ui_visibility(group, name) == UiVisibility.MASKED
    ):
        return _TaskField.INPUT
    if _TaskField.RESULT not in roles and _has_legacy_json_codec(field):
        return (
            _TaskField.LEGACY_RESULT
            if entry._legacy_task_json_result(model)
            else _TaskField.PREPARED
        )
    return _TaskField.RESULT


def _is_task_result(entry: ConfigEntry, group: str, name: str) -> bool:
    return _task_field(entry, group, name) in (
        _TaskField.RESULT,
        _TaskField.LEGACY_RESULT,
    )


def _private_task_inputs(entry: ConfigEntry, *, masked: bool = False) -> dict[str, Any]:
    """明确宿主私有的值不下发；其它已租用账号输入沿用原读取方式。"""
    cls = type(entry)
    excluded: dict[str, Any] = dict.fromkeys(cls._task_host_private_groups, True)
    for group in (*cls._cfg_group_fields, *cls._cfg_collection_fields):
        if (
            excluded.get(group) is True
            or _TaskField.HOST in _group_roles(cls, group)
            or group in cls._cfg_group_fields
            and any(
                spec.exclude or is_secret_field(spec)
                for spec in _group_specs(cls, group)
            )
        ):
            excluded[group] = True
        elif group in cls._cfg_group_fields:
            model = type(entry.__dict__[group])
            names = {
                name
                for name, field in model.model_fields.items()
                if _TaskField.HOST in _field_roles(cls, model, group, name)
                or _contains_restricted_member(field.annotation, private=True)
                or (group, name) in cls._cfg_ref_specs
                and any(
                    spec.exclude or is_secret_field(spec)
                    for spec in _field_specs(cls, model, group, name)
                )
                or (masked or (group, name) in cls._cfg_ref_specs)
                and entry._ui_visibility(group, name) == UiVisibility.MASKED
            }
            if names:
                excluded[group] = names
    for (group, name), targets in _legacy_aliases(cls).items():
        if (
            any(
                (rule := excluded.get(g)) is True or isinstance(rule, set) and n in rule
                for g, n in targets
            )
            and excluded.get(group) is not True
        ):
            excluded.setdefault(group, set()).add(name)
    return excluded


type _TaskValues = dict[str, tuple[dict[str, Any], dict[str, Any]]]


def _capture_task_values(entry: ConfigEntry) -> _TaskValues:
    """覆盖热校验关联写入；框架仍只支持整字段赋值。"""
    effective = entry.effective
    return {
        group: (
            {name: model.__dict__.get(name) for name in type(model).model_fields},
            dict(model.model_extra or {}),
        )
        for group in type(entry)._cfg_group_fields
        if (model := effective.__dict__.get(group)) is not None
    }


def _checked_task_changes(
    entry: ConfigEntry, before: _TaskValues
) -> dict[tuple[str, str], Any]:
    """返回整个本次操作真实修改的已声明字段及旧值；提供给事务信号。"""
    effective = entry.effective
    binding = _binding.get()
    changed = {}
    for group, (fields, extras) in before.items():
        model = effective.__dict__[group]
        if not _same_task_value(extras, model.model_extra or {}):
            raise ValueError(f"自动任务不能修改未声明配置字段：{group}")
        for name, value in fields.items():
            if _same_task_value(model.__dict__.get(name), value):
                continue
            role = _task_field(entry, group, name)
            if binding is not None:
                if entry is not binding or role is not _TaskField.BINDING:
                    raise ValueError(f"临时设备绑定不能修改其它配置：{group}.{name}")
            elif role not in (_TaskField.RESULT, _TaskField.LEGACY_RESULT):
                raise ValueError(f"此项不是自动任务结果：{group}.{name}")
            changed[group, name] = value
    return changed
