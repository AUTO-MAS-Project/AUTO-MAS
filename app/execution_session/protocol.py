"""每个子执行器独占一条有序双向通道。帧长为网络字节序，正文为 UTF-8 JSON。"""

import base64
import json
import struct
from typing import Any, BinaryIO, Protocol

from .errors import SessionUnavailable

VERSION = 2
_HEADER = struct.Struct("!I")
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


def encode(frame: Frame) -> bytes:
    body = json.dumps(
        _pack(frame), ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).encode()
    if len(body) > _MAX_FRAME:
        raise SessionUnavailable("执行会话帧过大")
    return _HEADER.pack(len(body)) + body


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


async def receive(reader: Reader) -> Frame:
    header = await reader.readexactly(_HEADER.size)
    return decode(await reader.readexactly(_size(header)))
