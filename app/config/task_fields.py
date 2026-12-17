"""宿主自动任务的配置字段语义；不授予锁票据，也不是公开 SDK。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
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
    active: bool = True


_writes: ContextVar[_TaskWrites | None] = ContextVar("config_task_writes", default=None)
_binding: ContextVar[ConfigEntry | None] = ContextVar(
    "config_task_binding", default=None
)


@contextmanager
def _task_writes(root: ConfigEntry) -> Iterator[None]:
    scope = _TaskWrites(root)
    token = _writes.set(scope)
    try:
        yield
    finally:
        scope.active = False
        _writes.reset(token)


@contextmanager
def _temporary_binding(entry: ConfigEntry) -> Iterator[None]:
    """设备拥有者只补当前分身快照的订阅绑定，不改变持久角色。"""
    token = _binding.set(entry)
    try:
        yield
    finally:
        _binding.reset(token)


def _under_task_writes(entry: ConfigEntry) -> bool:
    scope = _writes.get()
    node: ConfigNode | None = entry
    while scope is not None and node is not None:
        if node is scope.root:
            if not scope.active:
                raise ValueError("自动任务的配置写入作用域已结束")
            return True
        node = node.parent
    return False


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
def _group_roles(cls: type[ConfigEntry], group: str) -> frozenset[_TaskField]:
    # 覆写分组类型不能去掉原拥有者对该位置的声明。
    return frozenset(
        role
        for base in cls.__mro__
        for role in _roles(getattr(base, "model_fields", {}).get(group))
    )


@lru_cache(maxsize=4096)
def _field_roles(
    cls: type[ConfigEntry], model: type[BaseModel], group: str, name: str
) -> frozenset[_TaskField]:
    groups = {model}
    for base in cls.__mro__:
        declaration = getattr(base, "model_fields", {}).get(group)
        if declaration is not None and (source := _group_type(declaration.annotation)):
            groups.add(source)
    return frozenset(
        role
        for source in groups
        for base in source.__mro__
        for role in _roles(getattr(base, "model_fields", {}).get(name))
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
        or is_secret_field(field)
        or is_reactive_model_field(field)
        or field.exclude
        or field.frozen
        or entry._ui_visibility(group, name) == UiVisibility.MASKED
        or _contains_restricted_member(
            field.annotation, private=False, metadata=field.metadata
        )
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
        if excluded.get(group) is True or _TaskField.HOST in _group_roles(cls, group):
            excluded[group] = True
        elif group in cls._cfg_group_fields:
            model = type(entry.__dict__[group])
            names = {
                name
                for name, field in model.model_fields.items()
                if _TaskField.HOST in _field_roles(cls, model, group, name)
                or _contains_restricted_member(field.annotation, private=True)
                or masked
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


def _capture_task_values(entry: ConfigEntry) -> dict[str, dict[str, Any]]:
    """覆盖热校验关联写入，不把原地修改可变值变成受支持的写法。"""
    effective = entry.effective
    return {
        group: {name: model.__dict__.get(name) for name in type(model).model_fields}
        for group in type(entry)._cfg_group_fields
        if (model := effective.__dict__.get(group)) is not None
    }


def _check_task_values(entry: ConfigEntry, before: dict[str, dict[str, Any]]) -> None:
    effective = entry.effective
    for group, fields in before.items():
        after = effective.__dict__[group].__dict__
        for name, value in fields.items():
            stored = after.get(name)
            if type(stored) is type(value) and stored == value:
                continue
            role = _task_field(entry, group, name)
            if role in (_TaskField.RESULT, _TaskField.LEGACY_RESULT) or (
                role is _TaskField.BINDING and _binding.get() is entry
            ):
                continue
            raise ValueError(f"此项不是自动任务结果：{group}.{name}")
