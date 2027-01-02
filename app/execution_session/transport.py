"""独占工作进程的有序传输。业务消息交由通道使用方处理。"""

import asyncio
import os
import secrets
from abc import ABC, abstractmethod

import psutil

from .errors import SessionCleanupUnconfirmed, SessionUnavailable
from .manager import SessionLease
from .protocol import STOP_GRACE_SECONDS, VERSION, Frame, packets, receive
from .provider import WorkerHandle
from .types import WorkerLaunchSpec

_WRITE_TIMEOUT = 10
_WORKER_EXIT_TIMEOUT = 5


class WorkerChannel(ABC):
    def __init__(self):
        self.stop = asyncio.Event()
        self.unconfirmed_worker: WorkerHandle | None = None

    @abstractmethod
    async def handle_message(self, message: Frame) -> Frame | None:
        """业务层返回可选应答。终态消息在返回前由业务层校验。"""

    def concurrent(self, message: Frame) -> bool:
        return False

    def watch_progress(self, progress):
        return None

    async def on_connected(self, send):
        pass

    async def on_disconnected(self):
        pass

    async def drive(self, process: WorkerHandle, request: Frame) -> None:
        reader, writer = process.stdout, process.stdin
        assert reader is not None and writer is not None

        sending = asyncio.Lock()

        async def send(message: Frame) -> None:
            try:
                async with asyncio.timeout(_WRITE_TIMEOUT), sending:
                    for packet in packets(message):
                        writer.write(packet)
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
        await self.on_connected(send)
        await send(request)
        control = asyncio.create_task(controls())
        ordinary = asyncio.Lock()
        pending: set[asyncio.Task] = set()
        failure = asyncio.get_running_loop().create_future()

        async def handle(message: Frame) -> None:
            if self.concurrent(message):
                reply = await self.handle_message(message)
            else:
                async with ordinary:
                    reply = await self.handle_message(message)
            if reply is not None:
                await send(reply)

        def completed(task: asyncio.Task) -> None:
            pending.discard(task)
            if (
                not task.cancelled()
                and (error := task.exception()) is not None
                and not failure.done()
            ):
                failure.set_result(error)

        probe_id = 0
        progress = asyncio.Event()

        async def heartbeat() -> None:
            nonlocal probe_id
            while True:
                await asyncio.sleep(10)
                probe_id += 1
                progress.clear()
                owner = self.watch_progress(progress)
                await send({"type": "ping", "id": probe_id, "business": owner})
                async with asyncio.timeout(10):
                    await progress.wait()

        pulses = asyncio.create_task(heartbeat())
        pulses.add_done_callback(completed)
        try:
            while True:
                reading = asyncio.create_task(receive(reader))
                try:
                    done, _ = await asyncio.wait(
                        [reading, failure], return_when=asyncio.FIRST_COMPLETED
                    )
                    if failure in done:
                        raise failure.result()
                    message = reading.result()
                finally:
                    if not reading.done():
                        reading.cancel()
                        await asyncio.gather(reading, return_exceptions=True)
                match message["type"]:
                    case "pong":
                        # 请求推进可能早于心跳应答，迟到的应答不能确认下一轮。
                        if message["id"] == probe_id:
                            progress.set()
                    case "terminal":
                        if pending:
                            await asyncio.gather(*pending)
                        if failure.done():
                            raise failure.result()
                        await self.handle_message(message)
                        return
                    case _:
                        # 镜像、普通服务互相保序。配置事务的后续帧始终可达其持有者。
                        job = asyncio.create_task(handle(message))
                        pending.add(job)
                        job.add_done_callback(completed)
        finally:
            tasks = (control, pulses, *pending)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self.on_disconnected()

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
                async with asyncio.timeout(STOP_GRACE_SECONDS):
                    await task
                raise
        finally:

            async def close_worker() -> None:
                try:
                    await self._close_worker(lease, process)
                except BaseException:
                    self.unconfirmed_worker = process
                    raise

            await wait_until_settled(asyncio.create_task(close_worker()))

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
            await WorkerChannel._force_stop_worker(process)
        except Exception as error:
            lease.worker_cleanup_failed(process)
            raise SessionCleanupUnconfirmed("worker_cleanup_unverified") from error

    @staticmethod
    async def _force_stop_worker(process: WorkerHandle) -> None:
        async with asyncio.timeout(_WORKER_EXIT_TIMEOUT):
            await process.terminate()
            await process.wait()
