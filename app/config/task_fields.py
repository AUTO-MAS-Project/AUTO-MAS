"""宿主自动任务的配置字段语义；不授予锁票据，也不是公开 SDK。"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, time
from decimal import Decimal
from functools import lru_cache
from typing import TYPE_CHECKING, Any, get_args

from pydantic import BaseModel

from .fields import (
    LegacyMarker,
    UiVisibility,
    unwrap_ann,
)
from .fields.exposure import _has_opaque_type, _is_secret_type, is_secret_field
from .task_roles import TaskField as _TaskField

if TYPE_CHECKING:
    from pydantic.fields import FieldInfo

    from .core.collection import ConfigCollection
    from .core.entry import ConfigEntry
    from .core.group import ConfigGroup
    from .core.node import ConfigNode


@dataclass
class _TaskWrites:
    root: ConfigNode
    read_only: bool = False
    active: bool = True

    @contextmanager
    def bind(self) -> Iterator[None]:
        """切换当前执行者的写入上下文，生命周期由任务或租约持有者管理。"""
        token = _writes.set((*_writes.get(), self))
        try:
            yield
        finally:
            _writes.reset(token)


_writes: ContextVar[tuple[_TaskWrites, ...]] = ContextVar(
    "config_task_writes", default=()
)


@contextmanager
def _task_writes(root: ConfigEntry, *, read_only: bool = False) -> Iterator[None]:
    stack = _writes.get()
    if stack:
        current = stack[-1]
        if current.active and current.root is root and current.read_only == read_only:
            yield
            return
    scope = _TaskWrites(root, read_only=read_only)
    try:
        with scope.bind():
            yield
    finally:
        scope.active = False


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


def _check_task_access(node: ConfigNode) -> None:
    """候选能力查询不应修改配置。正式任务没有阶段或字段用途限制。"""
    if any(scope.read_only for scope in _matching_task_writes(node)):
        raise ValueError("执行前检查只读取任务配置")


def _typed_key(value: Any) -> tuple[type, Any]:
    """仅用于本身可哈希的键/集合成员；成员里的类型同样有意义。"""
    if isinstance(value, tuple):
        return type(value), tuple(map(_typed_key, value))
    if isinstance(value, frozenset):
        return type(value), frozenset(map(_typed_key, value))
    if isinstance(value, (datetime, time)):
        return type(value), (value.isoformat(), value.fold, value.tzinfo)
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
    if isinstance(left, deque) and left.maxlen != right.maxlen:
        return False
    if isinstance(left, (list, tuple, deque)):
        return len(left) == len(right) and all(
            _same_task_value(a, b) for a, b in zip(left, right, strict=True)
        )
    if isinstance(left, dict):
        # 仅调整映射顺序也是插件可观察的变更。
        return len(left) == len(right) and all(
            _typed_key(k) == _typed_key(other) and _same_task_value(v, raw)
            for (k, v), (other, raw) in zip(left.items(), right.items(), strict=True)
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
    return frozenset(role for spec in _group_specs(cls, group) for role in _roles(spec))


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


def _contains_private_member(annotation: object, parents=()) -> bool:
    """含宿主私有或受保护声明的整字段不在普通任务权限内。"""
    if annotation in parents:
        return False
    base, extra = unwrap_ann(annotation)
    if _TaskField.HOST in extra:
        return True
    lineage = (*parents, annotation)
    if isinstance(base, type) and issubclass(base, BaseModel):
        return any(
            _TaskField.HOST in field.metadata
            or is_secret_field(field)
            or _contains_private_member(field.annotation, lineage)
            for model in base.__mro__
            for field in getattr(model, "model_fields", {}).values()
        )
    return any(_contains_private_member(arg, lineage) for arg in get_args(base))


def _blocked(excluded: dict[str, Any], group: str, name: str | None = None) -> bool:
    rule = excluded.get(group)
    return rule is True or (isinstance(rule, set) and name in rule)


def _private_task_inputs(entry: ConfigEntry, *, masked: bool = False) -> dict[str, Any]:
    """统一依据宿主模型声明计算不可访问的组、集合与字段。"""
    cls = type(entry)
    excluded: dict[str, Any] = {}
    for group in (*cls._cfg_group_fields, *cls._cfg_collection_fields):
        if (
            _TaskField.HOST in _group_roles(cls, group)
            or group in cls._cfg_group_fields
            and any(is_secret_field(spec) for spec in _group_specs(cls, group))
        ):
            excluded[group] = True
        elif group in cls._cfg_group_fields:
            model = type(entry.__dict__[group])
            names = {
                name
                for name, field in model.model_fields.items()
                if _TaskField.HOST in _field_roles(cls, model, group, name)
                or _contains_private_member(field.annotation)
                or (
                    masked
                    or _has_opaque_type(field.annotation)
                    or (group, name) in cls._cfg_ref_specs
                )
                and (
                    any(
                        is_secret_field(spec)
                        for spec in _field_specs(cls, model, group, name)
                    )
                    or entry._ui_visibility(group, name) == UiVisibility.MASKED
                )
            }
            if names:
                excluded[group] = names
    for (group, name), targets in _legacy_aliases(cls).items():
        if (
            any(_blocked(excluded, g, n) for g, n in targets)
            and excluded.get(group) is not True
        ):
            excluded.setdefault(group, set()).add(name)
    return excluded


def authorized_fields(
    entry: ConfigEntry,
    *,
    allowed: Mapping[str, Any] | None = None,
) -> dict[str, dict[str, FieldInfo]]:
    """宿主的唯一字段权限判定入口。"""
    excluded = _private_task_inputs(entry, masked=True)
    fields: dict[str, dict[str, FieldInfo]] = {}
    for group in type(entry)._cfg_group_fields:
        if _blocked(excluded, group):
            continue
        model = entry.__dict__[group]
        group_allowed = allowed.get(group) if allowed is not None else None
        fields[group] = {
            key: spec
            for key, spec in type(model).model_fields.items()
            if not _blocked(excluded, group, key)
            and (
                allowed is None or (group_allowed is not None and key in group_allowed)
            )
        }
    return fields


def authorized_collections(
    entry: ConfigEntry,
    *,
    allowed: Mapping[str, Any] | None = None,
) -> dict[str, ConfigCollection]:
    """宿主的唯一嵌套集合权限判定入口。"""
    excluded = _private_task_inputs(entry, masked=True)
    return {
        name: entry.__dict__[name]
        for name in type(entry)._cfg_collection_fields
        if not _blocked(excluded, name) and (allowed is None or name in allowed)
    }


def can_read_credential(entry: ConfigEntry, group: str, name: str) -> bool:
    """仅允许账号/设备根租约按需只读运行凭据；凭据不进入导出或写权限。"""
    spec = type(entry.__dict__[group]).model_fields[name]
    return (
        is_secret_field(spec)
        and not _is_secret_type(spec.annotation)
        and not _has_opaque_type(spec.annotation)
        and not _blocked(_private_task_inputs(entry), group, name)
    )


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
    changed = {}
    for group, (fields, extras) in before.items():
        model = effective.__dict__[group]
        if not _same_task_value(extras, model.model_extra or {}):
            raise ValueError(f"自动任务不能修改未声明配置字段：{group}")
        for name, value in fields.items():
            if _same_task_value(model.__dict__.get(name), value):
                continue
            changed[group, name] = value
    return changed
