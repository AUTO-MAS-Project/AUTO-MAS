"""Read and change the packaged desktop app's login item over its inherited socket."""

import asyncio
import os
import socket
import threading
import time
from typing import Literal, cast, get_args
from uuid import uuid4

LoginItemStatus = Literal[
    "enabled", "not-registered", "requires-approval", "not-found", "unavailable"
]
_lock = threading.Lock()
_desktop_socket: socket.socket | None = None


def bind_desktop_socket() -> None:
    """Take ownership only during supervised desktop startup, before spawning tasks."""
    global _desktop_socket
    if os.environ.pop("AUTO_MAS_LOGIN_ITEM_FD", None) == "3":
        os.set_inheritable(3, False)
        _desktop_socket = socket.socket(fileno=3)


def _request(action: str) -> LoginItemStatus:
    if _desktop_socket is None:
        return "unavailable"
    identity = uuid4().hex.encode("ascii")
    try:
        with _lock, _desktop_socket.dup() as channel:
            deadline = time.monotonic() + 3
            channel.settimeout(3)
            channel.sendall(identity + b" " + action.encode("ascii") + b"\n")
            pending = b""
            while len(pending) < 1024:
                channel.settimeout(max(0.01, deadline - time.monotonic()))
                chunk = channel.recv(256)
                if not chunk or time.monotonic() > deadline:
                    break
                pending += chunk
                while b"\n" in pending:
                    line, pending = pending.split(b"\n", 1)
                    key, _, status = line.partition(b" ")
                    if key == identity:
                        value = status.decode("ascii")
                        if value in get_args(LoginItemStatus):
                            return cast(LoginItemStatus, value)
                        return "unavailable"
    except (OSError, ValueError):
        pass
    return "unavailable"


async def status() -> LoginItemStatus:
    return await asyncio.to_thread(_request, "read")


async def set_enabled(enabled: bool) -> None:
    actual = await asyncio.to_thread(_request, "enable" if enabled else "disable")
    if enabled and actual == "requires-approval":
        raise ValueError(
            "请在 macOS 系统设置的「通用 → 登录项与扩展」中允许 AUTO-MAS 登录时打开。"
        )
    if actual == "unavailable":
        raise ValueError("macOS 登录项需要正在运行的打包版 AUTO-MAS 桌面应用。")
    if (enabled and actual != "enabled") or (
        not enabled and actual not in ("not-registered", "not-found")
    ):
        raise ValueError("macOS 未完成登录项变更。请检查系统设置中的登录项。")
