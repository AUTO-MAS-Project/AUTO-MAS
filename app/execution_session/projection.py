"""执行器的配置投影。仅用于启动时下发的常规 JSON。"""

import json
import math
from collections.abc import Collection
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from pathlib import PurePath
from uuid import UUID

from pydantic import BaseModel, SecretBytes, SecretStr
from pydantic_core import to_jsonable_python

from app.config.fields.exposure import can_project_field

from .protocol import Frame

_UNPROJECTABLE = object()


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
