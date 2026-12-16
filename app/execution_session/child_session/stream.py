"""双向管道使用消息模式避免部分写入。帧可能跨越多个管道消息。"""

import asyncio
from typing import Any

import win32pipe

from app.execution_session.child_session.launcher import read_chunk, write_chunk


class PipeStream:
    def __init__(self, pipe: Any):
        self.pipe = pipe
        win32pipe.SetNamedPipeHandleState(
            pipe, win32pipe.PIPE_READMODE_MESSAGE | win32pipe.PIPE_NOWAIT, None, None
        )
        self._received = bytearray()
        self._outgoing = bytearray()
        self._writing = asyncio.Lock()

    async def readexactly(self, size: int) -> bytes:
        while len(self._received) < size:
            if win32pipe.PeekNamedPipe(self.pipe, 0)[1]:
                self._received.extend(read_chunk(self.pipe))
            else:
                await asyncio.sleep(0.01)
        data = bytes(self._received[:size])
        del self._received[:size]
        return data

    def write(self, data: bytes) -> None:
        self._outgoing.extend(data)

    async def drain(self) -> None:
        async with self._writing:
            payload, self._outgoing = self._outgoing, bytearray()
            for pos in range(0, len(payload), 32768):
                chunk = bytes(payload[pos : pos + 32768])
                while not write_chunk(self.pipe, chunk):
                    await asyncio.sleep(0.01)

    def close(self) -> None:
        self.pipe.Close()
