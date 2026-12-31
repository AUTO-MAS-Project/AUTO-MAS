"""每个子执行器独占一条有序双向通道。帧长为网络字节序，正文为 UTF-8 JSON。"""

import base64
import json
import struct
from base64 import b64decode, b64encode
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, BinaryIO, Protocol
from uuid import UUID

from .errors import SessionUnavailable

VERSION = 5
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


def _pack(value: Any) -> Any:
    # 白名单内的标量在插件模型装配前恢复，不能把联合类型一律折成字符串。
    if type(value) is UUID:
        return {_TAG: "uuid", "data": value.hex}
    if type(value) is date:
        return {_TAG: "date", "data": value.isoformat()}
    if type(value) in (time, datetime):
        return {
            _TAG: "time" if type(value) is time else "datetime",
            "data": [value.isoformat(), value.fold],
        }
    if type(value) is timedelta:
        return {
            _TAG: "timedelta",
            "data": [value.days, value.seconds, value.microseconds],
        }
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise SessionUnavailable("无效的十进制数")
        return {_TAG: "decimal", "data": str(value)}
    if isinstance(value, bytes):
        return {_TAG: "bytes", "data": base64.b64encode(value).decode("ascii")}
    if isinstance(value, (list, tuple)):
        return [_pack(item) for item in value]
    if isinstance(value, dict):
        if _TAG in value or any(type(key) is not str for key in value):
            if any(type(key) not in (str, int) for key in value):
                raise SessionUnavailable("无法传输的映射键")
            return {
                _TAG: "map",
                "data": [[key, _pack(item)] for key, item in value.items()],
            }
        return {key: _pack(item) for key, item in value.items()}
    return value


def _unpack(value: dict) -> Any:
    if _TAG not in value:
        return value
    data = value.get("data")
    if value.keys() == {_TAG, "data"}:
        tag = value[_TAG]
        try:
            if tag == "uuid" and isinstance(data, str):
                return UUID(hex=data)
            if tag == "date" and isinstance(data, str):
                return date.fromisoformat(data)
            if (
                tag in ("time", "datetime")
                and isinstance(data, list)
                and len(data) == 2
                and type(data[0]) is str
                and type(data[1]) is int
            ):
                cls = time if tag == "time" else datetime
                return cls.fromisoformat(data[0]).replace(fold=data[1])
            if (
                tag == "timedelta"
                and isinstance(data, list)
                and len(data) == 3
                and all(type(i) is int for i in data)
            ):
                return timedelta(*data)
        except (ValueError, OverflowError) as exc:
            raise SessionUnavailable("无效的执行会话标量") from exc
        if tag == "decimal" and isinstance(data, str):
            try:
                number = Decimal(data)
            except InvalidOperation as exc:
                raise SessionUnavailable("无效的十进制数") from exc
            if not number.is_finite() or str(number) != data:
                raise SessionUnavailable("无效的十进制数")
            return number
        if value[_TAG] == "bytes" and isinstance(data, str):
            return base64.b64decode(data, validate=True)
        if value[_TAG] == "map" and isinstance(data, list):
            result = {}
            for pair in data:
                if (
                    not isinstance(pair, list)
                    or len(pair) != 2
                    or type(pair[0]) not in (int, str)
                    or pair[0] in result
                ):
                    raise SessionUnavailable("无效或重复的映射键")
                result[pair[0]] = pair[1]
            return result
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


def decode(body: bytes) -> Frame:
    frame = json.loads(body, object_hook=_unpack)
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
