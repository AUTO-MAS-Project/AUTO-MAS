"""配置 RPC 的值编码。标签与用户字典分开，解码不接受模块名或可执行对象。"""

from __future__ import annotations

import math
import sys
from collections import deque
from collections.abc import Callable, Mapping
from enum import Enum
from pathlib import Path
from types import UnionType
from typing import TYPE_CHECKING, Annotated, Any, Literal, Union, get_args, get_origin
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

from app.config import ConfigCollection, ConfigEntry
from app.config.core.collection import CollectionOrderItem
from app.config.core.group import ConfigGroup
from app.config.core.manager import TriggerChangePending, TriggerUnavailable
from app.config.core.node import ExportContext
from app.config.errors import (
    ConfigAggregateError,
    ConfigError,
    ConfigPersistenceError,
    ConfigRemoveRejected,
    DeletedNodeError,
)
from app.config.fields import is_reactive_model_field
from app.config.fields.ann import unwrap_ann
from app.config.fields.exposure import is_secret_field
from app.config.fields.ref import NestedCollectionMarker
from app.config.signals import (
    CollectionAddArguments,
    CollectionChangeEvent,
    ConfigEvent,
    FieldChangeEvent,
)
from app.config.task_fields import _same_task_value
from app.config.task_roles import TaskField
from app.config.task_values import TEXT_TYPES
from app.execution_session.errors import SessionUnavailable
from app.execution_session.protocol import (
    SCALAR_TYPES,
    Frame,
    decode_scalar,
    encode_scalar,
)
from app.plugin.base.emulator import EmulatorExpect

if TYPE_CHECKING:
    from app.config.core.node import ConfigNode

    from .config_view import Lease


_SEQUENCES = {"list": list, "tuple": tuple, "set": set, "frozenset": frozenset}
_SCALARS: dict[str, Callable[..., Any]] = {
    **{cls.__name__: cls for cls in TEXT_TYPES},
    "path": Path,
    "float": float,
}


def type_key(cls: type) -> str:
    return f"{cls.__module__}.{cls.__qualname__}"


def register_entry(cls: type, registry: dict[str, type]) -> str:
    """只登记声明，不实例化成员。类订阅可早于账号授权，事件可见范围仍由实际租约决定。"""

    identity = type_key(cls)
    if identity not in registry and issubclass(cls, ConfigEntry):
        registry[identity] = cls
        for name in cls._cfg_collection_fields:
            for marker in cls.model_fields[name].metadata:
                if isinstance(marker, NestedCollectionMarker):
                    registry[type_key(marker.collection_type)] = marker.collection_type
                    for child in marker.entry_types:
                        register_entry(child, registry)
    return identity


def find_entry(
    identity: str, root: ConfigNode, registry: dict[str, type]
) -> type | None:
    """仅从本端已加载的配置声明查找新类型。对端不能指定导入路径或任意属性。"""

    if identity in registry:
        return registry[identity]
    modules = {type(root).__module__, *(cls.__module__ for cls in registry.values())}
    cls = _local_class(identity, modules)
    if cls is None:
        # 专项可从另一模块导入集合成员。只认声明模块已实际绑定的类型，不按消息加载模块。
        cls = next(
            (
                value
                for name in modules
                if (module := sys.modules.get(name))
                for value in tuple(vars(module).values())
                if isinstance(value, type) and type_key(value) == identity
            ),
            None,
        )
    if cls is None or not issubclass(cls, ConfigEntry):
        return None
    register_entry(cls, registry)
    return cls


def _local_class(identity: str, modules: set[str]) -> type | None:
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
            if isinstance(value, type) and type_key(value) == identity:
                return value
    return None


def declared_entry(identity: str, root: ConfigNode, registry: dict[str, type]) -> type:
    cls = find_entry(identity, root, registry)
    if cls is None:
        raise SessionUnavailable("集合类型未在当前配置模块中声明")
    return cls


def pack_event(
    event: ConfigEvent, *, member: Frame | None = None, include_payload: bool = True
) -> Frame:
    """订阅通知和显式派发共用同一份事件格式。成员只传引用。"""
    if isinstance(event, FieldChangeEvent):
        return {
            "kind": event.kind,
            "group": event.group,
            "field": event.field,
            "values": pack((event.old_value, event.value)),
        }
    addition = None
    if (args := event.add_arguments) is not None:
        addition = {
            "payload": pack(args.payload) if include_payload else None,
            "by_name": isinstance(args.entry_type, str),
            "uid": pack(args.uid),
            "source_uid": pack(args.source_uid),
            "regenerate_uuids": args.regenerate_uuids,
        }
    return {
        "addition": addition,
        "kind": event.kind,
        "uid": str(event.uid) if event.uid else None,
        "member": member,
        "type": type_key(event.entry_type) if event.entry_type else None,
        "orders": pack((event.old_order, event.order)),
        "reloaded": pack(event.reloaded_uids),
    }


def unpack_event(
    node: ConfigNode,
    item: Frame,
    *,
    root: ConfigNode,
    registry: dict[str, type],
    member: Callable[[Frame], ConfigNode],
    trusted: bool = False,
) -> ConfigEvent:
    if isinstance(node, ConfigEntry):
        group, name = item["group"], item["field"]
        spec = type(node.__dict__[group]).model_fields[name]
        old, new = unpack(item["values"], spec.annotation, trusted=trusted)
        return FieldChangeEvent(
            kind=item["kind"],
            node=node,
            group=group,
            field=name,
            value=new,
            old_value=old,
        )

    assert isinstance(node, ConfigCollection)
    entry_type = (
        declared_entry(item["type"], root, registry)
        if item["type"] is not None
        else None
    )
    arguments = None
    if (args := item.get("addition")) is not None:
        assert entry_type is not None
        arguments = CollectionAddArguments(
            entry_type=entry_type.__name__ if args["by_name"] else entry_type,
            uid=unpack(args["uid"]),
            payload=unpack(args["payload"], entry_type, trusted=trusted),
            regenerate_uuids=args["regenerate_uuids"],
            source_uid=unpack(args["source_uid"]),
        )
    old_order, order = unpack(item["orders"], CollectionOrderItem, trusted=trusted)
    return CollectionChangeEvent(
        kind=item["kind"],
        collection=node,
        uid=UUID(item["uid"]) if item["uid"] else None,
        entry=member(item["member"]) if item["member"] else None,
        add_arguments=arguments,
        entry_type=entry_type,
        old_order=old_order,
        order=order,
        reloaded_uids=unpack(item["reloaded"]),
    )


def pack(value: Any, *, static_default: bool = False) -> Any:
    if value is None or type(value) in (bool, int, str):
        return value
    if value is Ellipsis:
        return ["ellipsis", None]
    if type(value) in TEXT_TYPES:
        return [type(value).__name__, str(value)]
    if type(value) is float:
        return value if math.isfinite(value) else ["float", str(value)]
    if isinstance(value, Enum):
        return ["enum", type_key(type(value)), pack(value.value)]
    if type(value) in SCALAR_TYPES:
        return ["scalar", *encode_scalar(value)]
    if isinstance(value, Path):
        return ["path", str(value)]
    if type(value) is deque:
        return ["deque", [pack(v) for v in value], value.maxlen]
    if type(value) in (list, tuple, set, frozenset):
        return [type(value).__name__, [pack(v) for v in value]]
    if type(value) is dict:
        return ["dict", [[pack(k), pack(v)] for k, v in value.items()]]
    if type(value) is ExportContext:
        return ["export_context", pack(vars(value))]
    if type(value) is EmulatorExpect:
        return ["emulator_expect", pack(vars(value))]
    if isinstance(value, ConfigGroup):
        # 现场代理没有受管字段的副本。作为方法参数时由宿主解析原分组。
        entry = value.__dict__.get("_entry")
        if entry is not None and entry._remote is not None:
            return [
                "group",
                entry._remote.group_reference(entry, value.__dict__["_group"]),
            ]
    if isinstance(value, BaseModel):
        fields = _model_fields(type(value), static_default=static_default)
        content = {name: pack(value.__dict__[name]) for name in fields}
        return [
            "model",
            type_key(type(value)),
            content,
            sorted(value.model_fields_set),
            pack(value.model_extra),
        ]
    raise TypeError(f"配置值不支持跨会话传输：{type(value).__name__}")


class _ProtectedModel(TypeError):
    pass


def _model_fields(cls: type[BaseModel], *, static_default: bool = False) -> dict:
    fields = cls.model_fields
    if any(
        is_secret_field(f)
        or f.exclude
        or (not static_default and TaskField.HOST in f.metadata)
        for f in fields.values()
    ):
        raise _ProtectedModel("嵌套模型包含受保护字段")
    return fields


def _stored_type(annotation: Any, enum_values: bool) -> Any:
    """校验已构造模型的存储类型和声明约束，输入转换只在原生构造时执行。"""
    origin = get_origin(annotation)
    if origin is Annotated:
        base, *metadata = get_args(annotation)
        constraints: list[Any] = []
        for item in metadata:
            # 已构造的值可能已换算单位。转换前的约束只适用于输入，保留其后的存储约束。
            if isinstance(item, (AfterValidator, PlainValidator, WrapValidator)):
                constraints.clear()
            elif not isinstance(item, BeforeValidator):
                constraints.append(item)
        value = _stored_type(base, enum_values)
        return Annotated[value, *constraints] if constraints else value
    if origin in (list, tuple, dict, set, frozenset, UnionType, Union):
        container = Union if origin is UnionType else origin
        return container[
            tuple(_stored_type(arg, enum_values) for arg in get_args(annotation))
        ]
    if enum_values and isinstance(annotation, type) and issubclass(annotation, Enum):
        # use_enum_values 存放枚举原值。未开启默认值校验时，静态默认仍可能是枚举成员。
        values = tuple(item.value for item in annotation)
        return Annotated[annotation, InstanceOf()] | Literal[values]
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        # 子模型在解包时已逐字段核验，不能再次运行其模型校验器。
        return Annotated[annotation, InstanceOf()]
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
        enum_values = cls.model_config.get("use_enum_values", False)
        # 装饰器声明的转换位于 Annotated 元数据之后。其输入约束同样不适用于转换后的值。
        converted = {
            name
            for validator in cls.__pydantic_decorators__.field_validators.values()
            if validator.info.mode != "before"
            for name in validator.info.fields
        }
        for name, spec in fields.items():
            annotation = (
                spec.annotation
                if name in converted or "*" in converted
                else spec.rebuild_annotation()
            )
            adapter = TypeAdapter(_stored_type(annotation, enum_values))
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
    return assembled_model(
        cls, values, supplied, extra=extra if allow_extra else None, private=private
    )


def assembled_model[T: BaseModel](
    cls: type[T],
    values: dict,
    supplied: set[str],
    *,
    extra: dict | None = None,
    private: dict | None = None,
) -> T:
    """按已有状态装配实例，不再运行默认工厂、输入校验和专项初始化。"""
    model = object.__new__(cls)
    BaseModel.__setstate__(
        model,
        {
            "__dict__": values,
            "__pydantic_fields_set__": supplied,
            "__pydantic_extra__": extra,
            "__pydantic_private__": private,
        },
    )
    return model


def _declared_types(
    annotation: Any, types: dict[str, type], parents: tuple = ()
) -> None:
    # 展开参数化别名时只走当前类型路径一次，兼容递归 JSON 声明。
    annotation, _ = unwrap_ann(annotation)
    # Literal[Mode.AUTO, ...] 的参数是枚举成员。回调和读值须保留成员身份。
    if isinstance(annotation, Enum):
        annotation = type(annotation)
    if annotation in parents:
        return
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
            _declared_types(arg, types, (*parents, annotation))


def unpack(
    raw: Any,
    annotation: Any = None,
    *,
    trusted: bool = False,
    scope: list[Lease] | None = None,
) -> Any:
    """类型只从调用字段的声明解析。宿主始终校验执行器发来的模型。"""
    types: dict[str, type] = {}

    def decode(item: Any) -> Any:
        if item is None or type(item) in (bool, int, float, str):
            return item
        if not isinstance(item, list) or len(item) < 2:
            raise TypeError("配置传输值无效")
        tag, value, *rest = item
        if tag == "scalar" and len(rest) == 1:
            return decode_scalar(value, rest[0])
        if tag in _SCALARS:
            return _SCALARS[tag](value)
        if tag == "export_context":
            return ExportContext(**decode(value))
        if tag == "emulator_expect" and trusted:
            return EmulatorExpect(**decode(value))
        if tag == "group":
            if scope is not None:
                for lease in scope:
                    if lease.key == value["lease"]:
                        return lease.resolve_group(value, scope)
            raise SessionUnavailable("分组不在当前授权范围内")
        if tag == "ellipsis":
            return Ellipsis
        if tag == "deque":
            if (
                len(rest) != 1
                or not isinstance(value, list)
                or (
                    rest[0] is not None
                    and (type(rest[0]) is not int or rest[0] < len(value))
                )
            ):
                raise TypeError("无效的双端队列")
            return deque((decode(x) for x in value), maxlen=rest[0])
        if tag in _SEQUENCES:
            items = _SEQUENCES[tag](decode(x) for x in value)
            if len(items) != len(value):
                raise TypeError("配置传输中出现重复集合成员")
            return items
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
            if cls is None:
                # SerializeAsAny 等允许保存派生类。只从声明所在模块识别其本地子类，
                # 不能降为普通字典交给基类解析，否则会静默丢掉派生字段。
                bases = tuple(t for t in types.values() if issubclass(t, BaseModel))
                if bases:
                    cls = _local_class(value, {base.__module__ for base in bases})
                    if cls is None or not issubclass(cls, bases):
                        raise TypeError("无法还原声明范围内的嵌套模型")
                    _declared_types(cls, types)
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
            try:
                row[key] = pack(value)
            except _ProtectedModel:
                # 权限之外的成员不能通过冷态副本泄漏。
                continue
            except TypeError as exc:
                raise TypeError(
                    f"配置字段无法编码：{type(obj).__name__}.{key}"
                ) from exc
        result[group] = row
    return result


def restore_fields(entry: ConfigEntry, fields: Frame, *, trusted: bool) -> None:
    for group, values in fields.items():
        model = entry.__dict__[group]
        for name, raw in values.items():
            spec = type(model).model_fields[name]
            model.__dict__[name] = unpack(raw, spec.annotation, trusted=trusted)


def _require_fields(
    fields: dict, available: dict, *, groups: set[str] | None = None
) -> None:
    if (groups and not groups.issubset(available)) or any(
        group not in available or not set(names).issubset(available[group])
        for group, names in fields.items()
    ):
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
    # 给分组内的字段赋值不会自动选中父组。单独导出分组和更新整项需要各自的标记。
    groups = entry.model_fields_set.intersection(type(entry)._cfg_group_fields)
    supplied = {}
    for name, row in fields.items():
        marked = entry.__dict__[name].model_fields_set
        if name not in groups:
            marked = marked.intersection(row)
        if marked:
            supplied[name] = sorted(marked)
    _require_fields(supplied, fields, groups=groups)
    # 复用同节点校验结果时，未修改的值留在宿主。显式字段集仍然完整传递，
    # 即使调用者将某字段显式设成了校验时的补全值。
    if baseline is not None:
        fields = changed_fields(fields, baseline)
    return {"fields": fields, "groups": sorted(groups), "supplied": supplied}


def restore_update(entry: ConfigEntry, data: Frame, *, allowed: dict | None) -> None:
    """按字段名还原已构造的值，避免再次应用输入别名和冷态转换。"""
    fields, supplied = data["fields"], data["supplied"]
    groups = set(data["groups"])
    if allowed is not None:
        _require_fields(fields, allowed)
        available = allowed if data.get("ref") is not None else fields
        _require_fields(supplied, available, groups=groups)
    restore_fields(entry, fields, trusted=allowed is None)
    entry.model_fields_set.clear()
    entry.model_fields_set.update(groups)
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
        TimeoutError,
        PermissionError,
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
        return {"kind": "DeletedNodeError", "uid": pack(error.uid)}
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
        return DeletedNodeError(unpack(data["uid"]))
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
