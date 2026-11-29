"""桌面分身的按需单帧读取，调用方关闭读取器时释放子会话进程。"""

import asyncio
import os
import sys
from collections.abc import AsyncGenerator

import anyio

from .lifecycle import (
    DesktopSessionConflict,
    DesktopSessionDisconnected,
    DesktopSessionLifecycle,
)


def connected_session_id() -> int | None:
    """只返回当前由 MAS 接管、且仍可读取的 Windows 子会话。"""
    sid, connecting = DesktopSessionLifecycle.scope_state
    if sys.platform != "win32" or sid is None or connecting:
        return None
    try:
        return DesktopSessionLifecycle.preview_target(sid).session_id
    except (DesktopSessionConflict, OSError):
        return None


async def desktop_frames(session_id: int) -> AsyncGenerator[bytes, None]:
    """每次请求采一张 JPEG；断开或更换分身后丢弃在途帧。"""
    if sys.platform != "win32":
        raise DesktopSessionDisconnected("桌面分身仅支持 Windows")
    target = DesktopSessionLifecycle.preview_target(session_id)
    from app.utils.windows.desktop_session.process_runner import launch_desktop_process

    process = await launch_desktop_process(
        target,
        argv=[
            sys.executable,
            "-m",
            "app.utils.windows.desktop_session.preview_worker",
            str(session_id),
        ],
        cwd=target.source,
        env={"SystemRoot": os.environ["SystemRoot"], "PYTHONNOUSERSITE": "1"},
        interactive=True,
        stream_limit=512 * 1024,
        stream_stderr=False,
    )
    try:
        assert process.stdin is not None and process.stdout is not None
        while DesktopSessionLifecycle.preview_target(session_id) == target:
            async with asyncio.timeout(5):
                process.stdin.write(b"frame\n")
                await process.stdin.drain()
                size = int.from_bytes(await process.stdout.readexactly(4), "big")
                if not 0 < size <= 512 * 1024:
                    raise ValueError("分身预览帧长度不合法")
                jpeg = await process.stdout.readexactly(size)
            if DesktopSessionLifecycle.preview_target(session_id) != target:
                raise DesktopSessionDisconnected("桌面分身连接已变更")
            yield jpeg
    finally:
        with anyio.CancelScope(shield=True):
            await process.stop()
