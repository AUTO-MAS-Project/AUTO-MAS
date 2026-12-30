"""子进程的宿主调用。读取循环独立于业务，停止信号不会排在 RPC 回执之后。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from concurrent.futures import Future
from itertools import count
from threading import Thread
from typing import Any

from .errors import SessionUnavailable
from .protocol import Frame, Reader, Writer, packets, receive


class Bridge:
    def __init__(self, reader: Reader, writer: Writer):
        self.reader = reader
        self.writer = writer
        self.stop = asyncio.Event()
        self.disconnected = False
        self.on_callback: Callable[[Frame], Coroutine[Any, Any, None]] | None = None
        self.on_change: Callable[[list[Frame]], None] | None = None
        self._pending: dict[int, asyncio.Future] = {}
        self._config_ids: set[int] = set()
        self._io: asyncio.AbstractEventLoop | None = None
        self._business: asyncio.AbstractEventLoop | None = None
        self._owner_loops: dict[str, asyncio.AbstractEventLoop] = {}
        self._ids = count(1)
        self.outbox: asyncio.Queue[bytes] = asyncio.Queue()

    def disconnect(self) -> None:
        self.disconnected = True
        self._signal_stop()
        for uid, pending in self._pending.items():
            if not pending.done():
                if uid in self._config_ids:
                    pending.set_exception(
                        SessionUnavailable("宿主已断开连接，配置操作结果未知")
                    )
                else:
                    pending.cancel()

    def emit(self, message: Frame) -> None:
        if self.disconnected:
            return
        batch = packets(message)

        def enqueue() -> None:
            for packet in batch:
                self.outbox.put_nowait(packet)

        if self._io is None:
            enqueue()
        else:
            self._io.call_soon_threadsafe(enqueue)

    def _signal_stop(self) -> None:
        if (business := self._business) is not None:
            business.call_soon_threadsafe(self.stop.set)
        else:
            self.stop.set()

    async def pump(self, run: Callable) -> None:
        """流始终留在建立连接的事件循环。业务在另一线程运行，允许同步 RPC。"""

        self._io = asyncio.get_running_loop()

        async def business() -> None:
            self._business = asyncio.get_running_loop()
            if self.disconnected:
                self.stop.set()
            try:
                await run()
            finally:
                self._business = None

        reader = asyncio.create_task(self.read())
        writer = asyncio.create_task(self.write())
        # 插件首次导入与业务循环在同一专用线程串行运行，不占用默认线程池。
        finished: Future[None] = Future()

        def run_business() -> None:
            try:
                asyncio.run(business())
            except BaseException as exc:
                finished.set_exception(exc)
            else:
                finished.set_result(None)

        thread = Thread(target=run_business, name="MAS-Worker")
        thread.start()
        job = asyncio.wrap_future(finished)
        try:
            done, _ = await asyncio.wait(
                [reader, writer, job], return_when=asyncio.FIRST_COMPLETED
            )
            if job in done:
                job.result()
                drain = asyncio.create_task(self.outbox.join())
                try:
                    await asyncio.wait(
                        [drain, writer], return_when=asyncio.FIRST_COMPLETED
                    )
                finally:
                    drain.cancel()
        finally:
            self.disconnect()
            reader.cancel()
            writer.cancel()
            await asyncio.gather(reader, writer, job, return_exceptions=True)
            thread.join()

    def close_owner(self, epoch: str, owner: str) -> None:
        self._owner_loops.pop(owner, None)
        if not self.disconnected:
            self.emit({"type": "close_owner", "epoch": epoch, "owner": owner})

    def call_sync(self, method: str, data: Frame) -> Any:
        if self._io is None or self.disconnected:
            raise SessionUnavailable("宿主已断开连接")
        if method == "cfg.begin" and not data["thread"]:
            self._owner_loops[data["owner"]] = asyncio.get_running_loop()
        return asyncio.run_coroutine_threadsafe(
            self._call(method, data), self._io
        ).result()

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
                    self._signal_stop()
                case "ping":
                    # 仅空闲探测由 I/O 应答。同步线程没有事件循环，靠它的下一次配置请求证明进展。
                    pong = {"type": "pong", "id": msg["id"]}
                    if (owner := msg["business"]) is None:
                        self.emit(pong)
                    elif (loop := self._owner_loops.get(owner)) is not None:
                        loop.call_soon_threadsafe(self.emit, pong)
                case "cfg.callback":
                    if self.on_callback is not None and self._business is not None:
                        self._owner_loops[msg["owner"]] = self._business
                        asyncio.run_coroutine_threadsafe(
                            self.on_callback(msg), self._business
                        )
                case "cfg.changed":
                    if (
                        self.on_change is not None
                        and (business := self._business) is not None
                    ):
                        business.call_soon_threadsafe(self.on_change, msg["views"])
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
        if method.startswith("cfg.") and isinstance(owner := data.get("owner"), str):
            self._owner_loops[owner] = asyncio.get_running_loop()
        if self._io is None or self._io is asyncio.get_running_loop():
            return await self._call(method, data)
        future = asyncio.run_coroutine_threadsafe(self._call(method, data), self._io)
        return await asyncio.wrap_future(future)

    async def _call(self, method: str, data: Frame) -> Any:
        if self.disconnected:
            raise SessionUnavailable("宿主已断开连接")
        uid = next(self._ids)
        future = self._pending[uid] = asyncio.get_running_loop().create_future()
        try:
            self.emit({"type": "call", "id": uid, "method": method, "data": data})
            if method.startswith("cfg."):
                self._config_ids.add(uid)
                if method not in {"cfg.status", "cfg.cancel"}:
                    done, _ = await asyncio.wait([future], timeout=15)
                    if not done:
                        # 仅查询原回执。宿主仍在执行时，查询和原请求共享同一结果。
                        return await self._call(
                            "cfg.status",
                            {k: data[k] for k in ("owner", "seq", "epoch")},
                        )
            return await future
        finally:
            self._config_ids.discard(uid)
            self._pending.pop(uid, None)
