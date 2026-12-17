"""执行器的配置投影。回写只能取本次实际下发、可完整往返的持久字段。"""

import json
import math
from collections.abc import Collection
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from pathlib import PurePath
from types import UnionType
from typing import TYPE_CHECKING, Literal, Union, get_args, get_origin
from uuid import UUID

from pydantic import BaseModel, SecretBytes, SecretStr, TypeAdapter
from pydantic.fields import FieldInfo
from pydantic_core import to_jsonable_python

from app.config.fields.exposure import can_project_field
from app.config.task_fields import _is_task_result

from .errors import SessionUnavailable
from .protocol import Frame

if TYPE_CHECKING:
    from app.models.config import ScriptEntry, UserEntry

_UNPROJECTABLE = object()
type RuntimePaths = frozenset[tuple[str, str]]


def _worker_value(value, *, complete: bool = False):
    """Wire values without invoking plugin-owned Pydantic serialization hooks."""
    from app.config import ConfigCollection, ConfigEntry

    if type(value) is float and not math.isfinite(value):
        return _UNPROJECTABLE
    if isinstance(value, Decimal) and not value.is_finite():
        return _UNPROJECTABLE
    if value is None or type(value) in (bool, int, float, str):
        return value
    if isinstance(value, (UUID, PurePath, date, datetime, time, timedelta, Decimal)):
        return to_jsonable_python(value)
    if isinstance(value, Enum):
        return _worker_value(value.value, complete=complete)
    if isinstance(value, (ConfigEntry, ConfigCollection, SecretStr, SecretBytes)):
        return _UNPROJECTABLE
    if type(value) in (list, tuple, set, frozenset):
        values = [_worker_value(item, complete=complete) for item in value]
        if any(x is _UNPROJECTABLE for x in values):
            return _UNPROJECTABLE
        return sorted(values, key=_dump) if type(value) in (set, frozenset) else values
    if type(value) is dict:
        out = {}
        for key, item in value.items():
            k = _worker_value(key, complete=complete)
            v = _worker_value(item, complete=complete)
            if type(k) not in (str, int) or v is _UNPROJECTABLE or str(k) in out:
                return _UNPROJECTABLE
            out[str(k)] = v
        return out
    if isinstance(value, BaseModel):
        fields = worker_fields(value, complete=complete)
        if complete and fields.keys() != type(value).model_fields.keys():
            return _UNPROJECTABLE
        return fields
    return _UNPROJECTABLE


def worker_fields(
    model: BaseModel, *, complete: bool = False, excluded: Collection[str] = ()
) -> Frame:
    payload = {}
    values = object.__getattribute__(model, "__dict__")
    for name, field in type(model).model_fields.items():
        if name in excluded or name not in values or not can_project_field(field):
            continue
        value = _worker_value(values[name], complete=complete)
        if value is not _UNPROJECTABLE:
            payload[name] = value
    return payload


def _dump(value: object) -> str:
    return json.dumps(value, sort_keys=True, allow_nan=False, ensure_ascii=False)


def _stored_shape(value: object) -> tuple[type, object]:
    """防止两种可比较为相等的实际类型混在一起，如 int/float 或联合类型。"""
    cls = type(value)
    if isinstance(value, BaseModel):
        return cls, tuple(
            (name, _stored_shape(value.__dict__[name])) for name in cls.model_fields
        )
    if isinstance(value, dict):
        return cls, frozenset(
            (_stored_shape(key), _stored_shape(item)) for key, item in value.items()
        )
    if isinstance(value, (list, tuple)):
        return cls, tuple(_stored_shape(item) for item in value)
    if isinstance(value, (set, frozenset)):
        return cls, frozenset(_stored_shape(item) for item in value)
    return cls, _worker_value(value, complete=True)


def _wire_matches(value: object, wire: object) -> bool:
    if isinstance(value, (list, tuple)):
        return (
            isinstance(wire, list)
            and len(value) == len(wire)
            and all(
                _wire_matches(item, raw) for item, raw in zip(value, wire, strict=True)
            )
        )
    if isinstance(value, dict):
        return (
            isinstance(wire, dict)
            and {str(key) for key in value} == wire.keys()
            and all(_wire_matches(item, wire[str(key)]) for key, item in value.items())
        )
    if isinstance(value, BaseModel):
        fields = type(value).model_fields.keys()
        return (
            isinstance(wire, dict)
            and fields == wire.keys()
            and fields == value.model_fields_set
            and all(_wire_matches(value.__dict__[name], wire[name]) for name in fields)
        )
    encoded = _worker_value(value, complete=True)
    if isinstance(value, (set, frozenset)):
        return (
            isinstance(wire, list)
            and isinstance(encoded, list)
            and sorted(map(_dump, wire)) == sorted(map(_dump, encoded))
        )
    return type(encoded) is type(wire) and encoded == wire


def parse_runtime_value(field: FieldInfo, wire: object) -> object:
    """严格验证线型，拒绝未提供或多提供的嵌套列及被丢弃的元素。"""
    if not _round_trips(field.annotation, field.metadata):
        raise SessionUnavailable("运行结果字段没有可用的线型")
    value = TypeAdapter(field.annotation).validate_json(_dump(wire), strict=True)
    if not _wire_matches(value, wire):
        raise SessionUnavailable("运行结果字段无法无损同步")
    return value


def runtime_matches(field: FieldInfo, value: object, wire: object) -> bool:
    return _stored_shape(parse_runtime_value(field, wire)) == _stored_shape(value)


def same_wire(left: object, right: object) -> bool:
    """例如 false、0 与 0.0 不是同一种线值。"""
    return _dump(left) == _dump(right)


def runtime_value(field: FieldInfo, value: object):
    """冻结本次提交，并验证能重新装配成原存储类型。"""
    result = _worker_value(value, complete=True)
    try:
        if result is not _UNPROJECTABLE and runtime_matches(field, value, result):
            return result
    except (TypeError, ValueError):
        pass
    raise SessionUnavailable("运行结果字段无法无损同步")


def _round_trips(annotation, metadata=(), parents=()) -> bool:
    """整字段替换不能把局部投影写回去，嵌套模型和容器也须整棵可往返。"""
    from app.config import ConfigNode, EncryptedMarker, PathPolicy, RefField
    from app.config.fields import UiHintMarker, UiVisibility, unwrap_ann

    if annotation in parents:
        return False
    parents = (*parents, annotation)
    base, extra = unwrap_ann(annotation)
    if any(
        isinstance(marker, (PathPolicy, RefField, EncryptedMarker))
        or isinstance(marker, UiHintMarker)
        and (marker.secret or marker.visibility == UiVisibility.MASKED)
        for marker in (*metadata, *extra)
    ):
        return False
    if isinstance(base, type):
        if issubclass(base, ConfigNode):
            return False
        if issubclass(base, BaseModel):
            return base.model_config.get("extra") != "allow" and all(
                can_project_field(field)
                and not field.frozen
                and _round_trips(field.annotation, field.metadata, parents)
                for field in base.model_fields.values()
            )
        # 只接受上面确定有无损线型的叶子。未知类型没有子参数，不能靠 all(()) 放行。
        return base in (
            type(None),
            bool,
            int,
            float,
            str,
            UUID,
            date,
            datetime,
            time,
            timedelta,
            Decimal,
        ) or issubclass(base, Enum)
    origin, args = get_origin(base), get_args(base)
    if origin is Literal:
        return all(type(value) in (bool, int, str, type(None)) for value in args)
    if origin is dict:
        # 1 和 "1" 在 JSON 对象中是同一个键；禁止混合或不明的键域。
        return (
            len(args) == 2
            and args[0] in (str, int)
            and _round_trips(args[1], (), parents)
        )
    return (
        origin in (UnionType, Union, list, tuple, set, frozenset)
        and bool(args)
        and all(arg is Ellipsis or _round_trips(arg, (), parents) for arg in args)
    )


def runtime_paths(entry: "ScriptEntry | UserEntry", payload: Frame) -> RuntimePaths:
    """只留本次完整下发的结果键；具体字段用途由配置层解释。"""
    paths = set()
    for group in type(entry)._cfg_group_fields:
        projected = payload.get(group)
        if not isinstance(projected, dict):
            continue
        model = entry.__dict__[group]
        for name, field in type(model).model_fields.items():
            if name not in projected or not _is_task_result(entry, group, name):
                continue
            try:
                if runtime_matches(field, model.__dict__[name], projected[name]):
                    paths.add((group, name))
            except (TypeError, ValueError, SessionUnavailable):
                # 读取投影保留原路径；真正尝试持久化不完整结果时明确拒绝。
                continue
    return frozenset(paths)
