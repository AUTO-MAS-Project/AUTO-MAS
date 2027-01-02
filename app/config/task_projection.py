"""显式导出的宿主边界：在进入序列化前按单一权限来源完成物理隔离。"""

from __future__ import annotations

import weakref
from collections.abc import Callable
from typing import Any, Protocol

from pydantic import BaseModel
from pydantic.fields import FieldInfo

from .core.collection import ConfigCollection
from .core.entry import ConfigEntry
from .core.group import ConfigGroup
from .core.node import ConfigNode, ExportContext
from .fields.exposure import is_secret_field


def safe_placeholder(spec: FieldInfo) -> Any:
    """未授权字段的安全占位值；不读取宿主实例，不调用插件动态工厂。"""
    if spec.is_required() or is_secret_field(spec):
        return "" if spec.annotation is str else None
    factory = spec.default_factory
    if factory is not None:
        if isinstance(factory, type) and issubclass(factory, BaseModel):
            defaults = {
                key: field.get_default()
                for key, field in factory.model_fields.items()
                if not field.is_required() and field.default_factory is None
            }
            if len(defaults) != len(factory.model_fields):
                return None
            model = object.__new__(factory)
            BaseModel.__setstate__(
                model,
                {
                    "__dict__": defaults,
                    "__pydantic_fields_set__": set(),
                    "__pydantic_extra__": None,
                    "__pydantic_private__": None,
                },
            )
            return model
        if factory in (list, dict, set, tuple, frozenset):
            return factory()
        return "" if spec.annotation is str else None
    return spec.get_default()


class ExportAccess(Protocol):
    """宿主授权对象和字段名。配置框架负责原生导出。"""

    def fields(self, node: ConfigEntry) -> dict: ...
    def collections(self, node: ConfigEntry) -> dict[str, ConfigCollection]: ...


def _merge_exclude(requested: Any, blocked: set[str] | dict[str, Any]) -> Any:
    if requested is True or requested is ...:
        return True
    if not blocked:
        return requested
    if isinstance(requested, (set, frozenset)):
        result: dict[str, Any] = dict.fromkeys(requested, True)
    elif isinstance(requested, dict):
        result = dict(requested)
    else:
        result = {}
    if isinstance(blocked, set):
        for key in blocked:
            result[key] = True
    else:
        for key, value in blocked.items():
            if value is True:
                result[key] = True
            elif result.get(key) not in (True, ...):
                result[key] = _merge_exclude(result.get(key), value)
    return result or None


def _bind_excluded_dump(
    target: ConfigEntry | ConfigGroup, blocked: set[str] | dict[str, Any]
) -> None:
    if not blocked:
        return
    raw_dump = target.model_dump
    raw_dump_json = target.model_dump_json

    def model_dump(**kwargs: Any) -> Any:
        kwargs["exclude"] = _merge_exclude(kwargs.get("exclude"), blocked)
        return raw_dump(**kwargs)

    def model_dump_json(**kwargs: Any) -> Any:
        kwargs["exclude"] = _merge_exclude(kwargs.get("exclude"), blocked)
        return raw_dump_json(**kwargs)

    object.__setattr__(target, "model_dump", model_dump)
    object.__setattr__(target, "model_dump_json", model_dump_json)


def _blank_group(group: ConfigGroup, owner: ConfigEntry, name: str) -> ConfigGroup:
    """用静态占位替换整个未授权分组，防止任何自定义序列化器触达宿主私有值。"""
    cls = type(group)
    blank = object.__new__(cls)
    BaseModel.__setstate__(
        blank,
        {
            "__dict__": {
                key: safe_placeholder(spec) for key, spec in cls.model_fields.items()
            },
            "__pydantic_fields_set__": set(),
            "__pydantic_extra__": None,
            "__pydantic_private__": None,
        },
    )
    ConfigGroup.model_post_init(blank, None)
    object.__setattr__(blank, "_entry", owner)
    object.__setattr__(blank, "_group", name)
    return blank


def _populate_authorized_groups(
    current: ConfigEntry,
    actual: ConfigEntry,
    policy: ExportAccess,
    safe_entry: ConfigEntry,
) -> dict[str, Any]:
    allowed_groups = policy.fields(current)
    blocked_entry: dict[str, Any] = {}
    for gname in type(current)._cfg_group_fields:
        orig_group = actual.__dict__[gname]
        if gname not in allowed_groups:
            object.__setattr__(
                safe_entry, gname, _blank_group(orig_group, safe_entry, gname)
            )
            blocked_entry[gname] = True
            continue
        allowed = allowed_groups[gname]
        model_fields = type(orig_group).model_fields
        blocked = model_fields.keys() - allowed.keys()
        safe_group = orig_group.model_copy()
        object.__setattr__(safe_group, "_entry", safe_entry)
        if blocked:
            for fname in blocked:
                safe_group.__dict__[fname] = safe_placeholder(model_fields[fname])
            _bind_excluded_dump(safe_group, blocked)
            blocked_entry[gname] = blocked
        object.__setattr__(safe_entry, gname, safe_group)
    return blocked_entry


def _empty_collection_copy(
    orig_col: ConfigCollection, owner: ConfigEntry
) -> ConfigCollection:
    empty_col = orig_col.model_copy()
    empty_col._parent_ref = weakref.ref(owner)
    empty_col.__dict__["data"] = {}
    empty_col.__dict__["order"] = []
    return empty_col


def _isolated_ancestor(
    entry: ConfigEntry, policy: ExportAccess, *, working: bool
) -> ConfigEntry:
    """为导出顶层节点构造物理隔离的父条目浅壳，保留已授权分组并切断更上层及兄弟集合。"""
    actual = entry.effective if working else entry
    safe_entry = actual.model_copy()
    safe_entry._parent_ref = None
    blocked_entry = _populate_authorized_groups(entry, actual, policy, safe_entry)
    for cname in type(entry)._cfg_collection_fields:
        orig_col = actual.__dict__[cname]
        object.__setattr__(
            safe_entry, cname, _empty_collection_copy(orig_col, safe_entry)
        )
        blocked_entry[cname] = True
    _bind_excluded_dump(safe_entry, blocked_entry)
    return safe_entry


def _authorized_entry[T: ExportAccess](
    current: ConfigEntry,
    value: ConfigEntry,
    policy: T,
    owners: Callable[[T, ConfigCollection], Callable[[ConfigNode], T | None]],
    *,
    working: bool,
    parent: ConfigCollection | None = None,
    ancestor: Callable[[ConfigEntry], T | None] | None = None,
    keepalive: list[ConfigNode] | None = None,
) -> ConfigEntry:
    """在进入任何序列化器前构造已授权浅视图，物理剔除未授权组、字段、成员及父链引用。"""
    actual = value.effective if working else value
    allowed_collections = policy.collections(current)

    safe_entry = actual.model_copy()
    if parent is not None:
        safe_entry._parent_ref = weakref.ref(parent)
    elif (
        isinstance(live_parent := current.parent, ConfigCollection)
        and isinstance(live_grand := live_parent.parent, ConfigEntry)
        and ancestor is not None
        and (grand_policy := ancestor(live_grand)) is not None
    ):
        safe_grand = _isolated_ancestor(live_grand, grand_policy, working=working)
        col_source = live_parent.effective if working else live_parent
        safe_col = col_source.model_copy()
        safe_col._parent_ref = weakref.ref(safe_grand)
        safe_col.__dict__["data"] = {actual.uid: safe_entry}
        safe_col.__dict__["order"] = [
            item for item in col_source.order if item.uid == actual.uid
        ]
        safe_entry._parent_ref = weakref.ref(safe_col)
        if keepalive is not None:
            keepalive.extend((safe_col, safe_grand))
    else:
        safe_entry._parent_ref = None

    blocked_entry = _populate_authorized_groups(current, actual, policy, safe_entry)

    for cname in type(current)._cfg_collection_fields:
        orig_col = actual.__dict__[cname]
        if cname not in allowed_collections:
            object.__setattr__(
                safe_entry, cname, _empty_collection_copy(orig_col, safe_entry)
            )
            blocked_entry[cname] = True
            continue
        safe_col = _authorized_collection(
            allowed_collections[cname],
            orig_col,
            policy,
            owners,
            working=working,
            parent=safe_entry,
        )
        object.__setattr__(safe_entry, cname, safe_col)

    _bind_excluded_dump(safe_entry, blocked_entry)
    return safe_entry


def _authorized_collection[T: ExportAccess](
    current: ConfigCollection,
    value: ConfigCollection,
    policy: T,
    owners: Callable[[T, ConfigCollection], Callable[[ConfigNode], T | None]],
    *,
    working: bool,
    parent: ConfigEntry | None = None,
    ancestor: Callable[[ConfigEntry], T | None] | None = None,
    keepalive: list[ConfigNode] | None = None,
) -> ConfigCollection:
    actual = value.effective if working else value
    owner_of = owners(policy, current)
    safe_col = actual.model_copy()
    if parent is not None:
        safe_col._parent_ref = weakref.ref(parent)
    elif (
        isinstance(live_parent := current.parent, ConfigEntry)
        and ancestor is not None
        and (parent_policy := ancestor(live_parent)) is not None
    ):
        safe_parent = _isolated_ancestor(live_parent, parent_policy, working=working)
        safe_col._parent_ref = weakref.ref(safe_parent)
        if keepalive is not None:
            keepalive.append(safe_parent)
    else:
        safe_col._parent_ref = None

    visible_data = {}
    for uid, entry in actual.data.items():
        if current._visible(entry) and (owner := owner_of(entry)) is not None:
            visible_data[uid] = _authorized_entry(
                entry, entry, owner, owners, working=working, parent=safe_col
            )
    safe_col.__dict__["data"] = visible_data
    safe_col.__dict__["order"] = [
        item for item in actual.order if item.uid in visible_data
    ]
    return safe_col


def dump_for_task[T: ExportAccess](
    node: ConfigNode,
    source: ConfigNode,
    *,
    group: str | None,
    access: T,
    owners: Callable[[T, ConfigCollection], Callable[[ConfigNode], T | None]],
    options: dict,
    as_json: bool,
    ancestor: Callable[[ConfigEntry], T | None] | None = None,
) -> Any:
    """先按租约构造物理隔离的已授权视图，再原样交给原生序列化器导出。"""
    working = ExportContext.from_dump(options.get("context")).use_workspace
    keepalive: list[ConfigNode] = []
    target: ConfigGroup | ConfigNode
    if isinstance(node, ConfigEntry):
        assert isinstance(source, ConfigEntry)
        safe_entry = _authorized_entry(
            node,
            source,
            access,
            owners,
            working=working,
            ancestor=ancestor,
            keepalive=keepalive,
        )
        target = safe_entry.__dict__[group] if group is not None else safe_entry
    else:
        assert isinstance(node, ConfigCollection) and isinstance(
            source, ConfigCollection
        )
        target = _authorized_collection(
            node,
            source,
            access,
            owners,
            working=working,
            ancestor=ancestor,
            keepalive=keepalive,
        )
    if as_json:
        return target.model_dump_json(**options)
    return target.model_dump(**options)
