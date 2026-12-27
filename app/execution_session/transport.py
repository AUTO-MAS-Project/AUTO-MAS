"""独占工作进程的有序传输。业务消息交由通道使用方处理。"""

import asyncio
import os
import secrets
from abc import ABC, abstractmethod

import psutil

from .errors import SessionCleanupUnconfirmed, SessionUnavailable
from .manager import SessionLease
from .protocol import VERSION, Frame, encode, receive
from .provider import WorkerHandle
from .types import WorkerLaunchSpec

_WRITE_TIMEOUT = 10
_WORKER_EXIT_TIMEOUT = 5


class WorkerChannel(ABC):
    def __init__(self):
        self.stop = asyncio.Event()

    @abstractmethod
    async def handle_message(self, message: Frame) -> Frame | None:
        """业务层返回可选应答。终态消息在返回前由业务层校验。"""

    async def drive(self, process: WorkerHandle, request: Frame) -> None:
        reader, writer = process.stdout, process.stdin
        assert reader is not None and writer is not None

        async def send(message: Frame) -> None:
            # 包括 hello 和大体积首包；此时尚未进入读侧心跳循环。
            try:
                async with asyncio.timeout(_WRITE_TIMEOUT):
                    writer.write(encode(message))
                    await writer.drain()
            except TimeoutError as error:
                raise SessionUnavailable("执行器管道写入超时") from error

        async def controls() -> None:
            await self.stop.wait()
            await send({"type": "stop_requested"})

        token = secrets.token_hex(32)
        await send({"type": "hello", "version": VERSION, "token": token})
        async with asyncio.timeout(20):
            hello = await receive(reader)
        # Windows venv 启动器会派生实际解释器，核对直接父子关系。
        pid = hello.pop("pid")
        try:
            if hello != {"type": "ready", "version": VERSION, "token": token} or (
                pid != process.pid
                and (os.name != "nt" or psutil.Process(pid).ppid() != process.pid)
            ):
                raise SessionUnavailable("子进程身份或协议版本不符")
        except psutil.Error as exc:
            raise SessionUnavailable("子进程身份或协议版本不符") from exc
        await send(request)
        control = asyncio.create_task(controls())
        try:
            while True:
                # 超时探测不能中断半帧读取，否则剩余正文会被误作下一帧长度。
                reading = asyncio.create_task(receive(reader))
                try:
                    done, _ = await asyncio.wait([reading], timeout=10)
                    if not done:
                        await send({"type": "ping"})
                    async with asyncio.timeout(10):
                        message = await reading
                finally:
                    if not reading.done():
                        reading.cancel()
                        await asyncio.gather(reading, return_exceptions=True)
                if message["type"] == "pong":
                    continue
                reply = await self.handle_message(message)
                if reply is not None:
                    await send(reply)
                if message["type"] == "terminal":
                    return
        finally:
            control.cancel()
            await asyncio.gather(control, return_exceptions=True)

    async def exchange(
        self, lease: SessionLease, spec: WorkerLaunchSpec, request: Frame
    ) -> None:
        process = await lease.spawn_worker(spec)
        from app.core.background_tasks import wait_until_settled

        try:
            if process.session != lease.session:
                raise SessionUnavailable("执行器登录代次不符")
            task = asyncio.create_task(self.drive(process, request))
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                self.stop.set()
                async with asyncio.timeout(15):
                    await task
                raise
        finally:
            await wait_until_settled(
                asyncio.create_task(self._close_worker(lease, process))
            )

    @staticmethod
    async def _close_worker(lease: SessionLease, process: WorkerHandle) -> None:
        try:
            try:
                if process.stdin:
                    process.stdin.close()
                if process.session == lease.session:
                    async with asyncio.timeout(_WORKER_EXIT_TIMEOUT):
                        await process.wait()
                    return
            except Exception:
                # 管道断开或等待超时不能证明执行器已退出，仍需终止本任务的 Job。
                pass
            async with asyncio.timeout(_WORKER_EXIT_TIMEOUT):
                await process.terminate()
                await process.wait()
        except Exception as error:
            lease.worker_cleanup_failed(process)
            raise SessionCleanupUnconfirmed("worker_cleanup_unverified") from error
