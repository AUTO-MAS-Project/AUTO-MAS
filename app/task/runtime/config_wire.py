"""配置 RPC 的值编码。标签与用户字典分开，解码不接受模块名或可执行对象。"""

from __future__ import annotations

import math
import sys
from base64 import b64decode, b64encode
from collections.abc import Callable, Mapping
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
from types import UnionType
from typing import TYPE_CHECKING, Annotated, Any, Union, get_args, get_origin
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    InstanceOf,
    PlainValidator,
    TypeAdapter,
    ValidationError,
    WrapValidator,
)

from app.config.core.manager import TriggerChangePending, TriggerUnavailable
from app.config.errors import (
    ConfigAggregateError,
    ConfigError,
    ConfigPersistenceError,
    ConfigRemoveRejected,
    DeletedNodeError,
)
from app.config.fields import is_reactive_model_field
from app.config.fields.exposure import is_secret_field
from app.config.task_fields import _same_task_value
from app.execution_session.errors import SessionUnavailable
from app.execution_session.protocol import Frame

if TYPE_CHECKING:
    from app.config import ConfigEntry


_SEQUENCES = {"list": list, "tuple": tuple, "set": set, "frozenset": frozenset}
_SCALARS: dict[str, Callable[..., Any]] = {
    "uuid": UUID,
    "decimal": Decimal,
    "date": date.fromisoformat,
    "path": Path,
    "posix": PurePosixPath,
    "windows": PureWindowsPath,
    "float": float,
}


def type_key(cls: type) -> str:
    return f"{cls.__module__}.{cls.__qualname__}"


def declared_entry(identity: str, root: ConfigEntry, registry: dict[str, type]) -> type:
    """仅从本端已加载的配置声明查找新类型。对端不能指定导入路径或任意属性。"""
    from app.config import ConfigEntry

    if identity in registry:
        return registry[identity]
    modules = {type(root).__module__, *(cls.__module__ for cls in registry.values())}
    for name in modules:
        module = sys.modules.get(name)
        if module is None or not identity.startswith(name + "."):
            continue
        # 只在本地声明的命名空间逐层取类，不触发描述符或模块的 __getattr__。
        namespace: Mapping[str, Any] = vars(module)
        for part in identity[len(name) + 1 :].split("."):
            value = namespace.get(part)
            if not isinstance(value, type) or value.__module__ != name:
                break
            namespace = vars(value)
        else:
            if (
                isinstance(value, type)
                and issubclass(value, ConfigEntry)
                and type_key(value) == identity
            ):
                registry[identity] = value
                return value
    raise SessionUnavailable("集合类型未在当前配置模块中声明")


def pack(value: Any) -> Any:
    if value is None or type(value) in (bool, int, str):
        return value
    if type(value) is float:
        return value if math.isfinite(value) else ["float", str(value)]
    if isinstance(value, Enum):
        return ["enum", type_key(type(value)), pack(value.value)]
    if isinstance(value, (UUID, Decimal)):
        return [type(value).__name__.lower(), str(value)]
    if isinstance(value, PurePath):
        tag = (
            "path"
            if isinstance(value, Path)
            else "windows"
            if isinstance(value, PureWindowsPath)
            else "posix"
        )
        return [tag, str(value)]
    if type(value) in (datetime, time):
        return [type(value).__name__, value.isoformat(), value.fold]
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
            type_key(type(value)),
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


def _stored_type(annotation: Any) -> Any:
    """校验已构造模型的存储类型和声明约束，输入转换只在原生构造时执行。"""
    origin = get_origin(annotation)
    if origin is Annotated:
        base, *metadata = get_args(annotation)
        constraints = [
            item
            for item in metadata
            if not isinstance(
                item, (BeforeValidator, AfterValidator, PlainValidator, WrapValidator)
            )
        ]
        value = _stored_type(base)
        return Annotated[value, *constraints] if constraints else value
    if origin in (list, tuple, dict, set, frozenset, UnionType, Union):
        container = Union if origin is UnionType else origin
        return container[tuple(map(_stored_type, get_args(annotation)))]
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        # 子模型在解包时已逐字段核验，不能再次运行其模型校验器。
        return InstanceOf[annotation]
    return annotation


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
    allow_extra = cls.model_config.get("extra") == "allow"
    if not trusted:
        fields = _model_fields(cls)
        if (
            values.keys() != fields.keys()
            or (extra and not allow_extra)
            or not supplied.issubset(values.keys() | extra.keys())
        ):
            raise TypeError("嵌套模型字段与声明不符")
        for name, spec in fields.items():
            adapter = TypeAdapter(_stored_type(spec.rebuild_annotation()))
            values[name] = adapter.validate_python(values[name], strict=True)
    # 只用本地模型初始化派生的私有缓存。规范字段已转换过，不能让 post_init
    # 对它们做第二次单位换算，也不能从对端接受任意私有状态。
    private = None
    if cls.__private_attributes__:
        from copy import deepcopy

        initialized = cls.model_construct(
            _fields_set=supplied.copy(), **deepcopy(values)
        )
        private = initialized.__pydantic_private__
    model = object.__new__(cls)
    BaseModel.__setstate__(
        model,
        {
            "__dict__": values,
            "__pydantic_fields_set__": supplied,
            "__pydantic_extra__": extra if allow_extra else None,
            "__pydantic_private__": private,
        },
    )
    return model


def _declared_types(annotation: Any, types: dict[str, type]) -> None:
    if isinstance(annotation, type) and issubclass(annotation, (BaseModel, Enum)):
        identity = type_key(annotation)
        if identity in types:
            if types[identity] is not annotation:
                raise TypeError("字段声明存在同名配置类型")
            return
        types[identity] = annotation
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
        if tag in ("datetime", "time"):
            if len(rest) != 1 or type(rest[0]) is not int or rest[0] not in (0, 1):
                raise TypeError("无效的时间标记")
            cls_time = datetime if tag == "datetime" else time
            return cls_time.fromisoformat(value).replace(fold=rest[0])
        if tag in _SCALARS:
            return _SCALARS[tag](value)
        if tag == "bytes":
            return b64decode(value, validate=True)
        if tag == "duration":
            return timedelta(days=value, seconds=rest[0], microseconds=rest[1])
        if tag in _SEQUENCES:
            return _SEQUENCES[tag](decode(x) for x in value)
        if tag == "dict":
            mapping = {}
            for k, v in value:
                key = decode(k)
                if key in mapping:
                    raise TypeError("配置传输中出现重复的映射键")
                mapping[key] = decode(v)
            return mapping
        if tag in ("enum", "model"):
            if not types:
                _declared_types(annotation, types)
            cls = types.get(value)
            if tag == "enum":
                val = decode(rest[0])
                if cls is None or not issubclass(cls, Enum):
                    raise TypeError("字段未声明该枚举类型")
                return cls(val)
            data = {k: decode(v) for k, v in rest[0].items()}
            extra = decode(rest[2]) or {}
            if cls is None or not issubclass(cls, BaseModel):
                raise TypeError("字段未声明该模型类型")
            return _restore_model(
                cls=cls,
                values=data,
                supplied=set(rest[1]),
                extra=extra,
                trusted=trusted,
            )
        raise TypeError("未知配置传输类型")

    return decode(raw)


def encode_fields(entry: ConfigEntry, fields: dict, *, cold: bool = False) -> Frame:
    result = {}
    for group, names in fields.items():
        obj = entry.effective.__dict__[group]
        row = {}
        for key in names:
            spec = type(obj).model_fields[key]
            # 热态响应式字段按需读取。冷态只携带输入本身，保留原生 fields_set，
            # 不求值虚拟属性，是否写入由宿主的 ConfigEntry.update 决定。
            if is_reactive_model_field(spec) and not (
                cold and key in obj.model_fields_set
            ):
                continue
            value = obj.__dict__.get(key)
            row[key] = pack(value)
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


def changed_fields(fields: Frame, baseline: Frame) -> Frame:
    """按传输类型比较已编码的字段。只发送相对同一节点上一份视图的变化。"""
    result = {}
    for group, row in fields.items():
        original = baseline.get(group, {})
        changes = {
            name: value
            for name, value in row.items()
            if name not in original or not _same_task_value(value, original[name])
        }
        if changes:
            result[group] = changes
    return result


def encode_update(
    entry: ConfigEntry, visible: dict, *, baseline: Frame | None = None
) -> Frame:
    """冷态值包含校验所需的上下文，只有显式赋值的字段才参与更新。"""
    fields = encode_fields(entry, visible, cold=True)
    supplied = {
        name: list(entry.__dict__[name].model_fields_set)
        for name in type(entry)._cfg_group_fields
        if name in entry.model_fields_set
    }
    _require_fields(supplied, fields)
    # 复用同节点校验结果时，未修改的值留在宿主。显式字段集仍然完整传递，
    # 即使调用者将某字段显式设成了校验时的补全值。
    if baseline is not None:
        fields = changed_fields(fields, baseline)
    return {"fields": fields, "supplied": supplied}


def restore_update(entry: ConfigEntry, data: Frame, *, allowed: dict | None) -> None:
    """按字段名还原已构造的值，避免再次应用输入别名和冷态转换。"""
    fields, supplied = data["fields"], data["supplied"]
    if allowed is not None:
        _require_fields(fields, allowed)
        _require_fields(supplied, allowed if data.get("ref") is not None else fields)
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

_TRIGGER_REASONS = {
    "trigger_target_not_found",
    "trigger_field_not_found",
    "trigger_requires_committed_configuration",
    "trigger_target_unavailable",
    "trigger_cannot_cancel_itself",
    "trigger_unavailable",
    "trigger_target_locked",
    "trigger_owner_stopping",
    "trigger_not_editable",
    "trigger_target_changed",
    "trigger_busy",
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
    if isinstance(error, TriggerChangePending):
        return {"kind": "TriggerChangePending"}
    if isinstance(error, TriggerUnavailable):
        reason = str(error)
        return {
            "kind": "TriggerUnavailable",
            "reason": reason if reason in _TRIGGER_REASONS else "trigger_unavailable",
        }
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
    if kind == "TriggerChangePending":
        return TriggerChangePending()
    if kind == "TriggerUnavailable":
        return TriggerUnavailable(data["reason"])
    if kind == "ConfigPersistenceError":
        return ConfigPersistenceError(
            path=Path("<host>"), phase=data["phase"], cause=ConfigError("保存失败")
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
