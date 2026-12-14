"""Windows Proactor accept 的两种结局：连接级失败继续监听，监听级失败停止并上报。

回归的是真实故障：客户端在 accept 完成前断开（请求被取消、进程被强杀）时，
CPython 3.12 的 BaseProactorEventLoop._start_serving 会把这一条连接的错误当成监听
套接字致命故障并 sock.close()，后端进程仍在跑却不再监听，前端全部请求失败。
"""

import asyncio
import socket
import sys
from typing import Any

import pytest

from app.utils.common.asyncio_compat import (
    _start_serving,
    install_windows_connection_cleanup,
)

pytestmark = pytest.mark.skipif(
    sys.platform != "win32", reason="仅 Windows Proactor 事件循环存在该行为"
)


class _FakeProactor:
    """按脚本给出 accept 结果，脚本用完后一直挂着，模拟「正在等下一条连接」。"""

    def __init__(self, outcomes: list[BaseException]) -> None:
        self._outcomes = list(outcomes)
        self.registrations = 0

    def accept(self, sock: socket.socket) -> asyncio.Future:
        self.registrations += 1
        future = asyncio.get_running_loop().create_future()
        if self._outcomes:
            future.set_exception(self._outcomes.pop(0))
        return future


class _FakeLoop:
    """只提供 _start_serving 用到的那几个入口，避免替换真实事件循环的 proactor。"""

    def __init__(self, proactor: _FakeProactor) -> None:
        self._proactor = proactor
        self._accept_futures: dict[int, asyncio.Future] = {}
        self.scheduled: list[Any] = []
        self.reported: list[dict] = []

    def is_closed(self) -> bool:
        return False

    def call_soon(self, callback: Any) -> None:
        self.scheduled.append(callback)

    def call_exception_handler(self, context: dict) -> None:
        self.reported.append(context)


@pytest.fixture(autouse=True)
def _install_cleanup() -> None:
    """每个用例前安装补丁；重复安装是幂等的。"""
    install_windows_connection_cleanup()


def _listening_socket() -> socket.socket:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(16)
    listener.setblocking(False)
    return listener


@pytest.mark.asyncio
async def test_connection_error_keeps_serving() -> None:
    """accept 结果里报连接级错误时丢弃该连接继续监听，不上报也不关套接字。"""
    listener = _listening_socket()
    proactor = _FakeProactor(
        [
            # 现场实测到的码：对端在 AcceptEx 完成前断开
            OSError(22, "指定的网络名不再可用。", None, 64),
        ]
    )
    fake_loop = _FakeLoop(proactor)
    try:
        _start_serving(fake_loop, asyncio.Protocol, listener)
        # 完成回调由真实事件循环调度，替身的 call_soon 只接住重试，两边交替推进
        for _ in range(4):
            while fake_loop.scheduled:
                fake_loop.scheduled.pop(0)()
            await asyncio.sleep(0)

        assert fake_loop.reported == []
        assert listener.fileno() != -1
        # 丢弃出错的那条连接后必须重新挂起，否则监听等于停摆
        assert proactor.registrations == 2
    finally:
        listener.close()


@pytest.mark.asyncio
async def test_listen_error_reports_and_stops() -> None:
    """监听套接字本身不可用时上报一次并关闭，不进入反复重试。

    这里直接调用 loop._start_serving：公共入口 asyncio.start_server 会先替调用方
    sock.listen()，无法构造出「未在监听」的套接字，而监听级错误少了 listen 就不会出现。
    """

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.setblocking(False)
    loop = asyncio.get_running_loop()
    reported: list[dict] = []
    loop.set_exception_handler(lambda _loop, context: reported.append(context))
    try:
        # 未 listen 的套接字：accept 一挂起就报 WSAEINVAL
        loop._start_serving(asyncio.Protocol, listener)
        await asyncio.sleep(0.05)
    finally:
        loop.set_exception_handler(None)

    assert [context["message"] for context in reported] == ["Accept failed on a socket"]
    assert listener.fileno() == -1
