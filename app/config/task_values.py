"""执行器启动视图。受管配置的修改通过宿主原生操作提交。"""

import math
from collections.abc import Collection
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from pathlib import PurePath
from uuid import UUID

from pydantic import AnyUrl, BaseModel, RootModel, SecretBytes, SecretStr
from pydantic_core import to_jsonable_python

from app.config.fields.exposure import _has_opaque_type, can_project_field

_UNPROJECTABLE = object()


def _worker_value(value, *, data_input: bool = False):
    """Wire values without invoking plugin-owned Pydantic serialization hooks."""
    from app.config import ConfigCollection, ConfigEntry

    if type(value) is float and not math.isfinite(value):
        return _UNPROJECTABLE
    if type(value) is Decimal:
        return value if value.is_finite() else _UNPROJECTABLE
    if value is None or type(value) in (bool, int, float, str):
        return value
    if isinstance(value, bytes):
        return value
    if type(value) in (UUID, date, datetime, time, timedelta):
        return value
    if isinstance(value, (PurePath, AnyUrl)):
        return str(value)
    if isinstance(value, Enum):
        return _worker_value(value.value)
    if isinstance(value, (ConfigEntry, ConfigCollection, SecretStr, SecretBytes)):
        return _UNPROJECTABLE
    if type(value) in (list, tuple, set, frozenset):
        values = [_worker_value(item, data_input=data_input) for item in value]
        if any(x is _UNPROJECTABLE for x in values):
            return _UNPROJECTABLE
        if type(value) in (set, frozenset):
            # 输入可以包含非 UTF-8 字节串，不能用 JSON 文本给它们排序。
            return sorted(values, key=repr)
        return values
    if type(value) is dict:
        out = {}
        for key, item in value.items():
            k = to_jsonable_python(key) if isinstance(key, UUID) else _worker_value(key)
            v = _worker_value(item, data_input=data_input)
            if type(k) not in (str, int) or v is _UNPROJECTABLE or k in out:
                return _UNPROJECTABLE
            out[k] = v
        return out
    if isinstance(value, RootModel):
        return worker_fields(value, data_input=data_input).get("root", _UNPROJECTABLE)
    if isinstance(value, BaseModel):
        fields = worker_fields(value, data_input=data_input)
        return fields
    return _UNPROJECTABLE


def _plain_data(value: object) -> bool:
    # 动态分支没有逐字段声明，禁止借它序列化任意对象、配置节点和秘密包装类型。
    if type(value) is list:
        return all(_plain_data(item) for item in value)
    if type(value) is dict:
        return all(
            type(key) in (str, int) and _plain_data(item) for key, item in value.items()
        )
    return value is None or type(value) in (
        str,
        bool,
        int,
        float,
        bytes,
        Decimal,
        UUID,
        date,
        datetime,
        time,
        timedelta,
    )


def worker_fields(
    model: BaseModel,
    *,
    excluded: Collection[str] = (),
    data_input: bool = False,
) -> dict:
    payload = {}
    values = object.__getattribute__(model, "__dict__")
    for name, field in type(model).model_fields.items():
        if (
            name in excluded
            or name not in values
            or not can_project_field(field, data_input=data_input)
        ):
            continue
        raw = values[name]
        if _has_opaque_type(field.annotation) and not _plain_data(raw):
            raise ValueError(f"动态输入包含未授权的类型：{type(model).__name__}.{name}")
        value = _worker_value(raw, data_input=data_input)
        if value is _UNPROJECTABLE:
            raise ValueError(f"任务字段无法无损传输：{type(model).__name__}.{name}")
        payload[name] = value
    return payload
