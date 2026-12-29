"""配置 RPC 的值编码。标签与用户字典分开，解码不接受模块名或可执行对象。"""

from __future__ import annotations

import math
from base64 import b64decode, b64encode
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from pathlib import Path, PurePath
from typing import TYPE_CHECKING, Any, get_args
from uuid import UUID

from pydantic import BaseModel, TypeAdapter, ValidationError

from app.config.errors import (
    ConfigAggregateError,
    ConfigError,
    ConfigPersistenceError,
    ConfigRemoveRejected,
    DeletedNodeError,
)
from app.config.fields import is_trigger_model_field, is_virtual_model_field
from app.config.fields.exposure import is_secret_field

from .errors import SessionUnavailable
from .protocol import Frame

if TYPE_CHECKING:
    from app.config import ConfigEntry


_SEQUENCES = {"list": list, "tuple": tuple, "set": set, "frozenset": frozenset}
_SCALARS: dict[str, Callable[..., Any]] = {
    "uuid": UUID,
    "decimal": Decimal,
    "datetime": datetime.fromisoformat,
    "date": date.fromisoformat,
    "time": time.fromisoformat,
    "path": Path,
    "float": float,
}


def pack(value: Any) -> Any:
    if value is None or type(value) in (bool, int, str):
        return value
    if type(value) is float:
        return value if math.isfinite(value) else ["float", str(value)]
    if isinstance(value, Enum):
        return ["enum", type(value).__name__, pack(value.value)]
    if isinstance(value, (UUID, Decimal)):
        return [type(value).__name__.lower(), str(value)]
    if isinstance(value, PurePath):
        return ["path", str(value)]
    if isinstance(value, (datetime, date, time)):
        return [type(value).__name__, value.isoformat()]
    if isinstance(value, timedelta):
        return ["duration", value.days, value.seconds, value.microseconds]
    if isinstance(value, bytes):
        return ["bytes", b64encode(value).decode("ascii")]
    if type(value) in (list, tuple, set, frozenset):
        return [type(value).__name__, [pack(v) for v in value]]
    if type(value) is dict:
        return ["dict", [[pack(k), pack(v)] for k, v in value.items()]]
    if isinstance(value, BaseModel):
        fields = _model_fields(type(value))
        content = {name: pack(value.__dict__[name]) for name in fields}
        return [
            "model",
            type(value).__name__,
            content,
            sorted(value.model_fields_set),
            pack(value.model_extra),
        ]
    raise TypeError(f"配置值不支持跨会话传输：{type(value).__name__}")


def _model_fields(cls: type[BaseModel]) -> dict:
    fields = cls.model_fields
    if any(is_secret_field(f) or f.exclude for f in fields.values()):
        raise TypeError("嵌套模型包含受保护字段")
    return fields


def _restore_model(
    cls: type[BaseModel],
    values: dict,
    supplied: set[str],
    extra: dict,
    *,
    trusted: bool,
) -> BaseModel:
    # model 标签表示已构造的模型，原始字典仍走原生输入校验。按声明检查规范字段值，
    # 避免把嵌套对象再次当作带输入别名和单位转换的表单解析。
    if not trusted:
        fields = _model_fields(cls)
        if (
            values.keys() != fields.keys()
            or extra
            and cls.model_config.get("extra") != "allow"
        ):
            raise TypeError("嵌套模型字段与声明不符")
        for name, spec in fields.items():
            adapter = TypeAdapter(spec.rebuild_annotation())
            values[name] = adapter.validate_python(values[name], strict=True)
    return cls.model_construct(_fields_set=supplied, **values, **extra)


def _declared_types(annotation: Any, types: dict[str, type]) -> None:
    if isinstance(annotation, type) and issubclass(annotation, (BaseModel, Enum)):
        if annotation.__name__ in types:
            return
        types[annotation.__name__] = annotation
        if issubclass(annotation, BaseModel):
            for spec in annotation.model_fields.values():
                _declared_types(spec.annotation, types)
    else:
        for arg in get_args(annotation):
            _declared_types(arg, types)


def unpack(raw: Any, annotation: Any = None, *, trusted: bool = False) -> Any:
    """类型只从调用字段的声明解析。宿主始终校验执行器发来的模型。"""
    types: dict[str, type] = {}

    def decode(item: Any) -> Any:
        if item is None or type(item) in (bool, int, float, str):
            return item
        if not isinstance(item, list) or len(item) < 2:
            raise TypeError("配置传输值无效")
        tag, value, *rest = item
        if tag in _SCALARS:
            return _SCALARS[tag](value)
        if tag == "bytes":
            return b64decode(value, validate=True)
        if tag == "duration":
            return timedelta(days=value, seconds=rest[0], microseconds=rest[1])
        if tag in _SEQUENCES:
            return _SEQUENCES[tag](decode(x) for x in value)
        if tag == "dict":
            return {decode(k): decode(v) for k, v in value}
        if tag in ("enum", "model"):
            if not types:
                _declared_types(annotation, types)
            cls = types.get(value)
            if tag == "enum":
                val = decode(rest[0])
                return cls(val) if cls and issubclass(cls, Enum) else val
            data = {k: decode(v) for k, v in rest[0].items()}
            extra = decode(rest[2]) or {}
            if cls is None or not issubclass(cls, BaseModel):
                return data | extra
            return _restore_model(cls, data, set(rest[1]), extra, trusted=trusted)
        raise TypeError("未知配置传输类型")

    return decode(raw)


def encode_fields(entry: ConfigEntry, fields: dict, *, cold: bool = False) -> Frame:
    result = {}
    for group, names in fields.items():
        obj = entry.effective.__dict__[group]
        row = {}
        for key in names:
            spec = type(obj).model_fields[key]
            if is_virtual_model_field(spec) or (
                not cold and is_trigger_model_field(spec)
            ):
                continue
            value = obj.__dict__.get(key)
            try:
                row[key] = pack(value)
            except TypeError:
                # 非传输型依赖留在宿主，不能在反向更新时用空白副本替换。
                continue
        result[group] = row
    return result


def restore_fields(entry: ConfigEntry, fields: Frame, *, trusted: bool) -> None:
    for group, values in fields.items():
        model = entry.__dict__[group]
        for name, raw in values.items():
            spec = type(model).model_fields[name]
            model.__dict__[name] = unpack(raw, spec.annotation, trusted=trusted)


def _require_fields(fields: dict, available: dict) -> None:
    for group, names in fields.items():
        if group not in available or not set(names).issubset(available[group]):
            raise SessionUnavailable("不能访问该配置字段")


def encode_update(entry: ConfigEntry, visible: dict) -> Frame:
    """冷态值包含校验所需的上下文，只有显式赋值的字段才参与更新。"""
    fields = encode_fields(entry, visible, cold=True)
    supplied = {
        name: list(entry.__dict__[name].model_fields_set)
        for name in type(entry)._cfg_group_fields
        if name in entry.model_fields_set
    }
    _require_fields(supplied, fields)
    return {"fields": fields, "supplied": supplied}


def restore_update(entry: ConfigEntry, data: Frame, *, allowed: dict | None) -> None:
    """按字段名还原已构造的值，避免再次应用输入别名和冷态转换。"""
    fields, supplied = data["fields"], data["supplied"]
    if allowed is not None:
        _require_fields(fields, allowed)
        _require_fields(supplied, fields)
    restore_fields(entry, fields, trusted=allowed is None)
    entry.model_fields_set.clear()
    entry.model_fields_set.update(supplied)
    for name in type(entry)._cfg_group_fields:
        group = entry.__dict__[name]
        group.model_fields_set.clear()
        group.model_fields_set.update(supplied.get(name, ()))


_ERRORS = {
    cls.__name__: cls
    for cls in (
        ConfigError,
        ConfigRemoveRejected,
        ValueError,
        TypeError,
        RuntimeError,
        AttributeError,
        KeyError,
        SessionUnavailable,
    )
}


def pack_error(error: Exception) -> Frame:
    """异常只传分类与字段位置。校验输入、插件原文及宿主文件路径留在宿主。"""
    if isinstance(error, ConfigAggregateError):
        return {
            "kind": "ConfigAggregateError",
            "path": error.field_path,
            "errors": [pack_error(e) for e in error.errors],
        }
    if isinstance(error, DeletedNodeError):
        return {"kind": "DeletedNodeError", "uid": str(error.uid)}
    if isinstance(error, ConfigPersistenceError):
        return {"kind": "ConfigPersistenceError", "phase": error.phase}
    if isinstance(error, ValidationError):
        return {
            "kind": "ValidationError",
            "locations": [
                list(e["loc"])
                for e in error.errors(include_input=False, include_context=False)
            ],
        }
    return {
        "kind": type(error).__name__
        if type(error).__name__ in _ERRORS
        else "ConfigError"
    }


def unpack_error(data: Frame) -> Exception:
    kind = data["kind"]
    if kind == "ConfigAggregateError":
        return ConfigAggregateError(
            [unpack_error(e) for e in data["errors"]],
            field_path=tuple(data["path"]) if data["path"] else None,
        )
    if kind == "DeletedNodeError":
        return DeletedNodeError(data["uid"])
    if kind == "ConfigPersistenceError":
        return ConfigPersistenceError(
            Path("<host>"), data["phase"], ConfigError("保存失败")
        )
    if kind == "ValidationError":
        return ValidationError.from_exception_data(
            "配置",
            [
                {
                    "type": "value_error",
                    "loc": tuple(loc),
                    "input": None,
                    "ctx": {"error": ValueError("配置校验失败")},
                }
                for loc in data["locations"]
            ],
        )
    return _ERRORS[kind]("宿主拒绝配置操作")
