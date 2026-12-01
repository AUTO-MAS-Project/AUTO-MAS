"""Electron 通过 stdin 管道持有独立后端进程组的生命周期。"""

import asyncio
import os
import signal
import threading
from collections.abc import Callable

DesktopCommandHandler = Callable[[bytes], None]


def watch_desktop_parent() -> Callable[[DesktopCommandHandler], None]:
    """立即监听所有者退出，返回在 ASGI 主循环注册控制命令的入口。"""
    group = os.getpid()
    if os.getpgrp() != group:
        raise RuntimeError("桌面后端必须在独立进程组中启动")
    # os.dup 返回不可继承的 fd；插件和外部工具不能抢读监督进程的控制命令。
    control_fd = os.dup(0)
    with open(os.devnull, "rb") as empty:
        os.dup2(empty.fileno(), 0)
    deliver: DesktopCommandHandler | None = None

    def bind(callback: DesktopCommandHandler) -> None:
        nonlocal deliver
        loop = asyncio.get_running_loop()

        def post(commands: bytes) -> None:
            try:
                loop.call_soon_threadsafe(callback, commands)
            except RuntimeError:
                # ASGI 关闭后仍须读到管道 EOF，才能回收父进程留下的进程组。
                if not loop.is_closed():
                    raise

        # Electron 只在收到本实例的健康响应后才发送控制字节。
        deliver = post

    def read() -> None:
        while commands := os.read(control_fd, 1024):
            if deliver is not None:
                deliver(commands)
        # 所有者消失时回收整个进程组，包括忽略普通退出信号的任务。
        os.killpg(group, signal.SIGKILL)

    threading.Thread(target=read, name="desktop-parent", daemon=True).start()
    return bind
