"""执行器启动视图。受管配置的修改通过宿主原生操作提交。"""

from collections import deque
from collections.abc import Collection
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from ipaddress import (
    IPv4Address,
    IPv4Interface,
    IPv4Network,
    IPv6Address,
    IPv6Interface,
    IPv6Network,
)
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import get_args
from uuid import UUID

from pydantic import AnyHttpUrl, AnyUrl, BaseModel, HttpUrl

from app.config.fields.exposure import _has_opaque_type, can_project_field

# 内建有规范文本表示且按固定构造器复原的值。不从消息导入类型。
TEXT_TYPES = (
    AnyUrl,
    AnyHttpUrl,
    HttpUrl,
    PurePosixPath,
    PureWindowsPath,
    IPv4Address,
    IPv6Address,
    IPv4Network,
    IPv6Network,
    IPv4Interface,
    IPv6Interface,
)


def _declares(annotation: object, cls: type) -> bool:
    return annotation is cls or any(_declares(arg, cls) for arg in get_args(annotation))


def _plain_data(value: object, annotation: object) -> bool:
    # 动态值不能借容器携带未声明的模型、配置节点或秘密包装。键和值遵循同一约束。
    if isinstance(value, (BaseModel, Enum)):
        return _declares(annotation, type(value))
    if type(value) in (list, tuple, set, frozenset, deque):
        return all(_plain_data(item, annotation) for item in value)
    if type(value) is dict:
        return all(
            _plain_data(k, annotation) and _plain_data(v, annotation)
            for k, v in value.items()
        )
    return (
        value is None
        or isinstance(value, Path)
        or type(value)
        in (
            *TEXT_TYPES,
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
        if _has_opaque_type(field.annotation) and not _plain_data(
            raw, field.annotation
        ):
            raise ValueError(f"动态输入包含未授权的类型：{type(model).__name__}.{name}")
        # 这里只记录授权。受管字段在读取时经配置代理按存储类型编码。
        payload[name] = raw
    return payload
