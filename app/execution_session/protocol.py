"""每个子执行器独占一条有序双向通道。帧长为网络字节序，正文为 UTF-8 JSON。"""

import asyncio
import json
import struct
from base64 import b64decode, b64encode
from typing import Any, BinaryIO, Protocol

from .errors import SessionUnavailable

VERSION = 3
STOP_GRACE_SECONDS = 15
COLLECTION_METHODS = (
    "add",
    "remove",
    "set_order",
    "add_type",
    "remove_type",
    "reload_type",
    "replace_type",
)
TRANSACTION_SERVICES = frozenset(
    {
        "notice",
        "maintenance",
        "user_history",
        "record_history",
        "used_slots",
        "local_notice",
        "statistics",
        "notify",
        "proxy_result",
    }
)
_HEADER = struct.Struct("!I")
_MAX_FRAME = 32 * 1024 * 1024
_MAX_MESSAGE = 256 * 1024 * 1024
type Frame = dict[str, Any]


def _size(header: bytes) -> int:
    size = _HEADER.unpack(header)[0]
    if not 0 < size <= _MAX_FRAME:
        raise SessionUnavailable("无效的执行会话帧长度")
    return size


def _serialize(frame: Frame) -> bytes:
    return json.dumps(
        frame, ensure_ascii=False, allow_nan=False, separators=(",", ":")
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
    frame = json.loads(body)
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


def terminal(error: BaseException | None, cancelled: bool) -> Frame:
    from app.utils.common.fluxdown_cli import FluxdownCancelUnconfirmed

    if isinstance(error, FluxdownCancelUnconfirmed):
        code = "fluxdown_cancel_unconfirmed"
    elif error is not None:
        code = "error"
    else:
        code = "cancelled" if cancelled else "ok"
    return {"type": "terminal", "code": code, "message": str(error) if error else ""}


def check_terminal(frame: Frame) -> None:
    from app.utils.common.fluxdown_cli import FluxdownCancelUnconfirmed

    match frame["code"]:
        case "ok":
            return
        case "cancelled":
            raise asyncio.CancelledError
        case "fluxdown_cancel_unconfirmed":
            raise FluxdownCancelUnconfirmed(frame["message"])
        case _:
            raise SessionUnavailable(frame["message"] or "执行器异常退出")
