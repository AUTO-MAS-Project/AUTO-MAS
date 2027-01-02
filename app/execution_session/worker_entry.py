"""子执行器传输入口。业务执行交给任务运行时。"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from .errors import SessionUnsupported
from .protocol import VERSION, Reader, Writer, encode, receive

if TYPE_CHECKING:
    from .child_session.worker_diagnostics import QueuedWorkerLog


async def start(
    reader: Reader, writer: Writer, *, log: QueuedWorkerLog | None = None
) -> None:
    # 分身使用 pythonw 启动，插件和日志模块导入前需要可写的标准流。
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    if sys.stdout is None:
        sys.stdout = sys.stderr

    if log is not None:
        log("worker_waiting_for_hello")
    hello = await receive(reader)
    if hello["type"] != "hello" or hello["version"] != VERSION:
        raise SessionUnsupported("执行协议版本不匹配")
    writer.write(
        encode(
            {
                "type": "ready",
                "version": VERSION,
                "token": hello["token"],
                "pid": os.getpid(),
            }
        )
    )
    await writer.drain()
    if log is not None:
        log("worker_ready_sent")
    request = await receive(reader)
    if request["type"] != "run":
        raise SessionUnsupported("未收到运行请求")
    if log is not None:
        log("worker_run_received")
    # 握手、请求类型都核验通过后再加载任务入口。
    from app.task.runtime.worker import run_request

    await run_request(request, reader, writer, log=log)


class Stdio:
    """本地验证用子进程通道。"""

    def __init__(self) -> None:
        self.reader = sys.stdin.buffer
        self.writer = sys.stdout.buffer
        sys.stdout = sys.stderr

    async def readexactly(self, size: int) -> bytes:
        data = await asyncio.to_thread(self.reader.read, size)
        if len(data) != size:
            raise EOFError
        return data

    def write(self, data: bytes) -> None:
        self.writer.write(data)

    async def drain(self) -> None:
        self.writer.flush()

    def close(self) -> None:
        self.writer.flush()


def main() -> None:
    import argparse

    from app.utils.common.process_env import sanitize_child_runtime_environment

    sanitize_child_runtime_environment()
    parser = argparse.ArgumentParser()
    parser.add_argument("--execution-worker", action="store_true", required=True)
    parser.add_argument("--pipe")
    parser.add_argument("--parent-pid", type=int)
    parser.add_argument("--session-id", type=int)
    parser.add_argument("--diagnostics", type=Path)
    parser.add_argument("--correlation")
    args = parser.parse_args()
    if args.pipe:
        from app.execution_session.child_session.launcher import connect_executor_pipe
        from app.execution_session.child_session.native import process_session

        from .child_session.diagnostics import DesktopLog, error_fields
        from .child_session.stream import PipeStream
        from .child_session.worker_diagnostics import QueuedWorkerLog

        log = None
        correlation = args.correlation or ""
        if (
            args.diagnostics is not None
            and len(correlation) == 32
            and all(character in "0123456789abcdef" for character in correlation)
        ):
            log = QueuedWorkerLog(
                DesktopLog(
                    args.diagnostics,
                    role="business-worker",
                    correlation=correlation,
                    sessionId=args.session_id,
                )
            )
            log("worker_entry_started", controllerPid=args.parent_pid)
        stage = "session_identity"
        stream = None
        try:
            if process_session(os.getpid()) != args.session_id:
                raise SessionUnsupported("子执行器会话不符")
            stage = "pipe_connect"
            stream = PipeStream(connect_executor_pipe(args.pipe, args.parent_pid))
            if log is not None:
                log("worker_pipe_connected")
            stage = "protocol"
            asyncio.run(start(stream, stream, log=log))
        except BaseException as error:
            if log is not None:
                log("worker_entry_failed", stage=stage, **error_fields(error))
            raise
        finally:
            if stream is not None:
                stream.close()
    else:
        stdio = Stdio()
        asyncio.run(start(stdio, stdio))


if __name__ == "__main__":
    main()
