"""每个子执行器独占一条有序双向通道。帧长为网络字节序，正文为 UTF-8 JSON。"""

import asyncio
import json
import struct
from typing import Any, BinaryIO, Protocol

from .errors import SessionUnavailable

VERSION = 1
_HEADER = struct.Struct("!I")
_MAX_FRAME = 32 * 1024 * 1024
type Frame = dict[str, Any]


def _size(header: bytes) -> int:
    size = _HEADER.unpack(header)[0]
    if not 0 < size <= _MAX_FRAME:
        raise SessionUnavailable("无效的执行会话帧长度")
    return size


def encode(frame: Frame) -> bytes:
    body = json.dumps(
        frame, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).encode()
    if len(body) > _MAX_FRAME:
        raise SessionUnavailable("执行会话帧过大")
    return _HEADER.pack(len(body)) + body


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


async def receive(reader: Reader) -> Frame:
    header = await reader.readexactly(_HEADER.size)
    return decode(await reader.readexactly(_size(header)))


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
