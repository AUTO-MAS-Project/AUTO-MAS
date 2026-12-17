"""桌面分身的按需单帧读取，调用方关闭读取器时释放子会话进程。"""

import asyncio
import os
import sys
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING

import anyio

from app.execution_session import child_provider
from app.execution_session.child_session.target import DesktopProcessTarget
from app.execution_session.errors import SessionUnavailable

if TYPE_CHECKING:
    from .process_runner import DesktopProcess

_launch_lock = asyncio.Lock()
_processes: set["DesktopProcess"] = set()


async def stop_previews() -> None:
    """消费者可能停在 yield，关闭会话时主动回收所有读帧进程。"""
    async with _launch_lock:
        for process in tuple(_processes):
            await process.stop()
            _processes.discard(process)


def connected_session_id() -> int | None:
    session = child_provider.session
    return session.session_id if session and child_provider.is_active() else None


def preview_target(session_id: int) -> DesktopProcessTarget:
    from app.core import Config

    if connected_session_id() != session_id:
        raise SessionUnavailable("桌面分身连接已变更")
    return DesktopProcessTarget(session_id, Config.source_path, Config.work_path)


async def desktop_frames(session_id: int) -> AsyncGenerator[bytes, None]:
    """每次请求采一张 JPEG；断开或更换分身后丢弃在途帧。"""
    if sys.platform != "win32":
        raise SessionUnavailable("桌面分身仅支持 Windows")
    from app.execution_session.child_session.process_runner import (
        launch_desktop_process,
    )

    async with _launch_lock:
        target = preview_target(session_id)
        process = await launch_desktop_process(
            target,
            argv=[
                sys.executable,
                "-m",
                "app.execution_session.child_session.preview_worker",
                str(session_id),
            ],
            cwd=target.source,
            env={"SystemRoot": os.environ["SystemRoot"], "PYTHONNOUSERSITE": "1"},
            interactive=True,
            stream_limit=512 * 1024,
            stream_stderr=False,
        )
        _processes.add(process)
    try:
        assert process.stdin is not None and process.stdout is not None
        while preview_target(session_id) == target:
            async with asyncio.timeout(5):
                process.stdin.write(b"frame\n")
                await process.stdin.drain()
                size = int.from_bytes(await process.stdout.readexactly(4), "big")
                if not 0 < size <= 512 * 1024:
                    raise ValueError("分身预览帧长度不合法")
                jpeg = await process.stdout.readexactly(size)
            if preview_target(session_id) != target:
                raise SessionUnavailable("桌面分身连接已变更")
            yield jpeg
    finally:
        with anyio.CancelScope(shield=True):
            if process in _processes:
                await process.stop()
                _processes.discard(process)
