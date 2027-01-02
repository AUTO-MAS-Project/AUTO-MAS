"""每个子执行器独占一条有序双向通道。帧长为网络字节序，正文为 UTF-8 JSON。"""

import json
import math
import struct
from base64 import b64decode, b64encode
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, BinaryIO, Protocol
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic_core import TzInfo

from .errors import SessionUnavailable

VERSION = 4
STOP_GRACE_SECONDS = 15
_HEADER = struct.Struct("!I")
_MAX_MESSAGE = 256 * 1024 * 1024
_MAX_FRAME = 32 * 1024 * 1024
type Frame = dict[str, Any]


def _size(header: bytes) -> int:
    size = _HEADER.unpack(header)[0]
    if not 0 < size <= _MAX_FRAME:
        raise SessionUnavailable("无效的执行会话帧长度")
    return size


# JSON 对象只能表达字符串键。仅在必要时包装，保留原始键类型并转义同名用户数据。
_TAG = "$mas.frame"


# 两种协议共用同一份封闭标量契约，配置值另外按声明还原模型与枚举。
SCALAR_TYPES = (UUID, date, datetime, time, timedelta, Decimal, bytes)


def encode_scalar(value: Any) -> tuple[str, Any]:
    if type(value) is UUID:
        return "uuid", value.hex
    if type(value) is date:
        return "date", value.isoformat()
    if type(value) in (time, datetime):
        zone = value.tzinfo
        if zone is None:
            identity = None
        elif type(zone) is ZoneInfo and zone.key:
            identity = ["iana", zone.key]
        elif type(zone) is TzInfo:
            identity = ["offset", value.tzname()]
        elif type(zone) is timezone:
            identity = ["fixed", value.tzname()]
        else:
            raise SessionUnavailable("无法无损传输未登记的时区类型")
        return type(value).__name__, [value.isoformat(), value.fold, identity]
    if type(value) is timedelta:
        return "timedelta", [value.days, value.seconds, value.microseconds]
    if type(value) is Decimal:
        if not value.is_finite():
            raise SessionUnavailable("无效的十进制数")
        return "decimal", str(value)
    if type(value) is bytes:
        return "bytes", b64encode(value).decode("ascii")
    raise SessionUnavailable("不支持的执行会话标量")


def decode_scalar(tag: str, data: Any) -> Any:
    try:
        if tag == "uuid" and isinstance(data, str):
            return UUID(hex=data)
        if tag == "date" and isinstance(data, str):
            return date.fromisoformat(data)
        if tag in ("time", "datetime") and type(data) is list:
            iso, fold, zone = data
            if type(iso) is not str or type(fold) is not int:
                raise ValueError
            cls = time if tag == "time" else datetime
            result = cls.fromisoformat(iso).replace(fold=fold)
            if zone is not None:
                if type(zone) is not list or len(zone) != 2 or type(zone[1]) is not str:
                    raise ValueError
                kind, name = zone
                if kind == "iana":
                    result = result.replace(tzinfo=ZoneInfo(name))
                elif kind == "offset" and (offset := result.utcoffset()) is not None:
                    result = result.replace(tzinfo=TzInfo(int(offset.total_seconds())))
                elif kind == "fixed" and (offset := result.utcoffset()) is not None:
                    if result.tzname() != name:
                        result = result.replace(tzinfo=timezone(offset, name))
                else:
                    raise ValueError
            elif result.tzinfo is not None:
                raise ValueError
            if result.isoformat() != iso:
                raise SessionUnavailable("执行器与宿主的时区偏移不一致")
            return result
        if (
            tag == "timedelta"
            and isinstance(data, list)
            and len(data) == 3
            and all(type(i) is int for i in data)
        ):
            return timedelta(*data)
        if tag == "decimal" and isinstance(data, str):
            number = Decimal(data)
            if number.is_finite() and str(number) == data:
                return number
        if tag == "bytes" and isinstance(data, str):
            return b64decode(data, validate=True)
    except (ValueError, OverflowError, InvalidOperation, ZoneInfoNotFoundError) as exc:
        raise SessionUnavailable("无效的执行会话标量") from exc
    raise SessionUnavailable("无效的执行会话标量")


def _pack(value: Any) -> Any:
    if type(value) in SCALAR_TYPES:
        tag, data = encode_scalar(value)
        return {_TAG: tag, "data": data}
    if type(value) in (tuple, set, frozenset):
        return {_TAG: type(value).__name__, "data": [_pack(item) for item in value]}
    if isinstance(value, list):
        return [_pack(item) for item in value]
    if isinstance(value, dict):
        if _TAG in value or any(type(key) is not str for key in value):
            return {
                _TAG: "map",
                "data": [[_pack(key), _pack(item)] for key, item in value.items()],
            }
        return {key: _pack(item) for key, item in value.items()}
    return value


def _unpack(value: dict) -> Any:
    if _TAG not in value:
        return value
    data = value.get("data")
    if value.keys() == {_TAG, "data"}:
        tag = value[_TAG]
        if not isinstance(tag, str):
            raise SessionUnavailable("无效的执行会话类型")
        try:
            if tag == "map" and isinstance(data, list):
                result = {}
                for pair in data:
                    if (
                        not isinstance(pair, list)
                        or len(pair) != 2
                        or pair[0] in result
                    ):
                        raise SessionUnavailable("无效或重复的映射键")
                    result[pair[0]] = pair[1]
                return result
            containers = {"tuple": tuple, "set": set, "frozenset": frozenset}
            if tag in containers and isinstance(data, list):
                items = containers[tag](data)
                if len(items) != len(data):
                    raise SessionUnavailable("重复的集合成员")
                return items
            return decode_scalar(tag, data)
        except TypeError as exc:
            raise SessionUnavailable("无效的执行会话容器") from exc
    raise SessionUnavailable("无效的执行会话数据")


def _serialize(frame: Frame) -> bytes:
    return json.dumps(
        _pack(frame), ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).encode()


def encode(frame: Frame) -> bytes:
    body = _serialize(frame)
    if len(body) > _MAX_FRAME:
        raise SessionUnavailable("执行会话帧过大")
    return _HEADER.pack(len(body)) + body


def packets(frame: Frame) -> tuple[bytes, ...]:
    """一组帧只承载一次调用，发送端须将整组顺序入队。"""
    body = _serialize(frame)
    if len(body) > _MAX_MESSAGE:
        raise SessionUnavailable("执行会话消息过大")
    if len(body) <= _MAX_FRAME:
        return (_HEADER.pack(len(body)) + body,)
    step = _MAX_FRAME // 2
    return tuple(
        encode(
            {
                "type": "chunk",
                "offset": start,
                "size": len(body),
                "data": b64encode(body[start : start + step]).decode("ascii"),
            }
        )
        for start in range(0, len(body), step)
    )


def _object(pairs: list[tuple[str, Any]]) -> Any:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise SessionUnavailable("执行会话消息存在重复键")
    return _unpack(obj)


def _finite(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise SessionUnavailable("执行会话消息包含非有限数值")
    return number


def decode(body: bytes) -> Frame:
    frame = json.loads(
        body, object_pairs_hook=_object, parse_constant=_finite, parse_float=_finite
    )
    if not isinstance(frame, dict) or not isinstance(frame.get("type"), str):
        raise SessionUnavailable("无法识别执行会话消息")
    return frame


def read_frame(stream: BinaryIO) -> Frame:
    header = stream.read(_HEADER.size)
    if len(header) != _HEADER.size:
        raise EOFError
    size = _size(header)
    data = stream.read(size)
    if len(data) != size:
        raise EOFError
    return decode(data)


class Reader(Protocol):
    async def readexactly(self, size: int, /) -> bytes: ...


class Writer(Protocol):
    def write(self, data: bytes, /) -> None: ...
    async def drain(self) -> None: ...
    def close(self) -> None: ...


async def _receive_one(reader: Reader) -> Frame:
    header = await reader.readexactly(_HEADER.size)
    return decode(await reader.readexactly(_size(header)))


async def receive(reader: Reader) -> Frame:
    frame = await _receive_one(reader)
    if frame["type"] != "chunk":
        return frame
    total = frame["size"]
    if type(total) is not int or not _MAX_FRAME < total <= _MAX_MESSAGE:
        raise SessionUnavailable("执行会话分块长度无效")
    body = bytearray()
    while True:
        if (
            frame["type"] != "chunk"
            or frame["size"] != total
            or frame["offset"] != len(body)
        ):
            raise SessionUnavailable("执行会话分块顺序错误")
        part = b64decode(frame["data"], validate=True)
        if len(part) != min(_MAX_FRAME // 2, total - len(body)):
            raise SessionUnavailable("执行会话分块大小不符")
        body.extend(part)
        if len(body) == total:
            return decode(bytes(body))
        frame = await _receive_one(reader)
