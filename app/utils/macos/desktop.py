"""工作树启动器通过专用 stdin 管道持有后端进程组。"""

import os
import signal
import threading


def watch_desktop_parent() -> None:
    """启动器异常退出时回收进程组，正常关闭仍走后端的 SIGTERM 收尾。"""
    group = os.getpid()
    if os.getpgrp() != group:
        raise RuntimeError("桌面后端必须在独立进程组中启动")
    control_fd = os.dup(0)
    with open(os.devnull, "rb") as empty:
        os.dup2(empty.fileno(), 0)

    def read() -> None:
        with os.fdopen(control_fd, "rb") as pipe:
            while pipe.read(1024):
                pass
        os.killpg(group, signal.SIGKILL)

    threading.Thread(target=read, name="desktop-parent", daemon=True).start()
