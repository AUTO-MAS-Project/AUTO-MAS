"""子进程通道，只负责消息关联、断连与取消。"""

import asyncio
from collections.abc import Callable, Coroutine
from itertools import count
from typing import Any

from .errors import SessionUnavailable
from .protocol import Frame, Reader, Writer, encode, receive


class Bridge:
    def __init__(self, reader: Reader, writer: Writer):
        self.reader = reader
        self.writer = writer
        self.stop = asyncio.Event()
        self.disconnected = False
        self._pending: dict[int, asyncio.Future] = {}
        self._ids = count(1)
        self.outbox: asyncio.Queue[bytes] = asyncio.Queue()

    async def serve(self, run: Callable[[], Coroutine[Any, Any, None]]) -> None:
        """断连时先通知所有挂起的调用，再取消正在执行的工作。"""
        reader = asyncio.create_task(self.read())
        writer = asyncio.create_task(self.write())
        job = asyncio.create_task(run())
        try:
            done, _ = await asyncio.wait(
                [reader, writer, job], return_when=asyncio.FIRST_COMPLETED
            )
            if job in done:
                job.result()
            else:
                self.disconnect()
        finally:
            for task in (reader, writer, job):
                task.cancel()
            await asyncio.gather(reader, writer, job, return_exceptions=True)

    def disconnect(self) -> None:
        self.disconnected = True
        self.stop.set()
        for pending in self._pending.values():
            if not pending.done():
                pending.cancel()

    def emit(self, message: Frame) -> None:
        if self.disconnected:
            return
        self.outbox.put_nowait(encode(message))

    async def write(self) -> None:
        while True:
            data = await self.outbox.get()
            self.writer.write(data)
            await self.writer.drain()
            self.outbox.task_done()

    async def read(self) -> None:
        while True:
            msg = await receive(self.reader)
            match msg["type"]:
                case "stop_requested":
                    self.stop.set()
                case "ping":
                    self.emit({"type": "pong"})
                case "reply":
                    future = self._pending.get(msg["id"])
                    if future is not None and not future.done():
                        if "error" in msg:
                            future.set_exception(SessionUnavailable(msg["error"]))
                        else:
                            future.set_result(msg.get("value"))
                case _:
                    raise SessionUnavailable("未知宿主消息")

    async def call(self, method: str, **data: object) -> Any:
        if self.disconnected:
            raise SessionUnavailable("宿主已断开连接")
        uid = next(self._ids)
        future = self._pending[uid] = asyncio.get_running_loop().create_future()
        try:
            self.emit({"type": "call", "id": uid, "method": method, "data": data})
            return await future
        finally:
            self._pending.pop(uid, None)
