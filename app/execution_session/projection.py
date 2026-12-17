"""执行器的配置投影。回写只能取本次实际下发、可完整往返的持久字段。"""

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from pathlib import PurePath
from types import UnionType
from typing import TYPE_CHECKING, Any, Literal, Union, get_args, get_origin
from uuid import UUID

from pydantic import BaseModel, SecretBytes, SecretStr
from pydantic.fields import FieldInfo
from pydantic_core import to_jsonable_python

from .errors import SessionUnavailable
from .protocol import Frame

if TYPE_CHECKING:
    from app.models.config import ScriptEntry, UserEntry

EXCLUDED_NOTIFICATION_GROUPS = ("Notify", "custom_webhooks", "Notify_CustomWebhooks")
_UNPROJECTABLE = object()
type RuntimePaths = frozenset[tuple[str, str]]


def _is_secret_type(annotation: object) -> bool:
    if isinstance(annotation, type) and issubclass(
        annotation, (SecretStr, SecretBytes)
    ):
        return True
    return any(_is_secret_type(arg) for arg in get_args(annotation))


def is_secret_field(field_info: object) -> bool:
    from app.config.fields import (
        UiHintMarker,
        UiVisibility,
        is_encrypted_model_field,
    )

    if is_encrypted_model_field(field_info):
        return True
    if _is_secret_type(getattr(field_info, "annotation", None)):
        return True
    return any(
        isinstance(meta, UiHintMarker)
        and (meta.secret or meta.visibility == UiVisibility.MASKED)
        for meta in getattr(field_info, "metadata", ())
    )


def _worker_value(value, *, complete: bool = False):
    """Wire values without invoking plugin-owned Pydantic serialization hooks."""
    from app.config import ConfigCollection, ConfigEntry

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
        return _UNPROJECTABLE if any(x is _UNPROJECTABLE for x in values) else values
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


def runtime_value(value):
    """冻结本次信号的线值；不允许用带缺口的子投影覆盖整个字段。"""
    result = _worker_value(value, complete=True)
    if result is _UNPROJECTABLE:
        raise SessionUnavailable("运行状态字段无法完整投影")
    return result


def _has_opaque_type(annotation) -> bool:
    return (
        annotation is Any
        or annotation is object
        or (annotation in (dict, list, tuple, set, frozenset))
        or (
            get_origin(annotation) is not None
            and any(_has_opaque_type(arg) for arg in get_args(annotation))
        )
    )


def _projectable(field: FieldInfo) -> bool:
    from app.config.fields import is_reactive_model_field

    return not (
        field.exclude
        or _has_opaque_type(field.annotation)
        or is_secret_field(field)
        or is_reactive_model_field(field)
    )


def worker_fields(
    model: BaseModel, *, only: frozenset[str] | None = None, complete: bool = False
) -> Frame:
    payload = {}
    values = object.__getattribute__(model, "__dict__")
    for name, field in type(model).model_fields.items():
        if (
            name not in values
            or (only is not None and name not in only)
            or not _projectable(field)
        ):
            continue
        value = _worker_value(values[name], complete=complete)
        if value is not _UNPROJECTABLE:
            payload[name] = value
    return payload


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
                _projectable(field)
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


def runtime_paths(
    entry: "ScriptEntry | UserEntry", payload: Frame, *, mounted: bool = False
) -> RuntimePaths:
    """只保存租约投影中的键，不保留账号快照，也不接受对端自报写权限。"""
    from app.config import LegacyMarker, UiVisibility
    from app.models.config.plugin_script import _task_owns_field

    aliases = {
        (marker.group, marker.name)
        for group in type(entry)._cfg_group_fields
        for name, field in type(entry.__dict__[group]).model_fields.items()
        for marker in field.metadata
        if isinstance(marker, LegacyMarker)
        and (marker.group, marker.name) != (group, name)
    }
    paths = set()
    for group in type(entry)._cfg_group_fields:
        projected = payload.get(group)
        if (
            not isinstance(projected, dict)
            or group in ("ui", "notify", *EXCLUDED_NOTIFICATION_GROUPS)
            or not _projectable(type(entry).model_fields[group])
        ):
            continue
        model = entry.__dict__[group]
        for name, field in type(model).model_fields.items():
            if (
                name in projected
                and (group, name) not in aliases
                and _task_owns_field(entry, group, name)
                and _projectable(field)
                and not field.frozen
                and _round_trips(field.annotation, field.metadata)
                and entry._ui_visibility(group, name) != UiVisibility.MASKED
                # 宿主在下发时验证完整性。分身重新挂载后集合迭代顺序可不同。
                and (
                    mounted
                    or _worker_value(model.__dict__[name], complete=True)
                    == projected[name]
                )
            ):
                paths.add((group, name))
    return frozenset(paths)
