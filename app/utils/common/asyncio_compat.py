"""asyncio 与 WebSocket 连接收尾、accept 错误兼容，不改变事件循环实现。"""

import socket
import sys
from asyncio import BaseProtocol, exceptions, sslproto
from collections.abc import Callable
from functools import wraps
from ipaddress import ip_address
from threading import Lock
from typing import Any

_WEBSOCKETS_CLEANUP_LOCK = Lock()

_PROTOCOL_KINDS = {
    ("uvicorn.protocols.http.h11_impl", "H11Protocol"): "http",
    ("uvicorn.protocols.http.httptools_impl", "HttpToolsProtocol"): "http",
    ("uvicorn.protocols.websockets.websockets_impl", "WebSocketProtocol"): "websocket",
    ("uvicorn.protocols.websockets.wsproto_impl", "WSProtocol"): "websocket",
    ("anyio._backends._asyncio", "StreamProtocol"): "anyio_stream",
    ("asyncio.streams", "StreamReaderProtocol"): "stream",
}

# 只收「这条连接已经没了」的错误码，且必须在 accept 的完成结果上判定。CPython 3.12
# 的 BaseProactorEventLoop._start_serving 把 accept 抛出的任何 OSError 都判为致命并
# sock.close()，因此客户端「连上就断」（如请求超时后被取消、进程被强杀）会让整个
# 后端停止监听：进程仍在跑、端口却既无 Listen 也无 Established，前端全部请求失败。
#
# 不收录 WSAEINVAL(10022)：监听套接字本身没在监听时 accept 也返回它，两者无法区分，
# 一律重试会把本该上报的监听故障变成空转。同理不收录 WSAENOTCONN(10057) 与
# ERROR_OPERATION_ABORTED(995)——前者是套接字状态异常，后者是操作被取消，都不指向
# 单条连接的失败。
_TRANSIENT_ACCEPT_WINERRORS = frozenset(
    {
        64,  # ERROR_NETNAME_DELETED，对端在 accept 完成前已断开（现场已复现）
        1236,  # ERROR_CONNECTION_ABORTED，连接被本机网络层中止
        10053,  # WSAECONNABORTED，对端软件主动中止
        10054,  # WSAECONNRESET，对端重置连接
    }
)


def _connection_diagnostic(
    *,
    protocol: BaseProtocol,
    server_side: bool,
    family: socket.AddressFamily,
    peer: tuple | None,
) -> str:
    """只保留有限分类，不输出地址、端口、类型名或对象 repr。"""
    tls = isinstance(protocol, sslproto.SSLProtocol)
    if isinstance(protocol, sslproto.SSLProtocol):
        protocol = protocol._app_protocol
    protocol_type = type(protocol)
    protocol_kind = _PROTOCOL_KINDS.get(
        (protocol_type.__module__, protocol_type.__name__), "other"
    )
    family_kind = {socket.AF_INET: "ipv4", socket.AF_INET6: "ipv6"}.get(family, "other")
    peer_scope = "not_ip"
    if family_kind != "other":
        peer_scope = (
            "unavailable"
            if peer is None
            else "loopback"
            if ip_address(peer[0]).is_loopback
            else "non_loopback"
        )
    role = "server" if server_side else "client"
    return (
        f"连接收尾诊断: role={role}, protocol={protocol_kind}, "
        f"tls={tls}, family={family_kind}, peer={peer_scope}"
    )


def _call_connection_lost(transport: Any, exc: Exception | None) -> None:
    if transport._called_connection_lost:
        return
    sock = transport._sock
    diagnostic = None
    try:
        # SSLProtocol.connection_lost 会清空内部协议，必须先保存脱敏分类。
        if isinstance(sock, socket.socket):
            diagnostic = _connection_diagnostic(
                protocol=transport._protocol,
                server_side=transport._server is not None,
                family=sock.family,
                peer=transport.get_extra_info("peername"),
            )
        transport._protocol.connection_lost(exc)
    finally:
        try:
            # 沿用 CPython 的 shutdown 顺序，避免对端仍有重叠读取时直接关闭。
            if hasattr(sock, "shutdown") and sock.fileno() != -1:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError as error:
                    # 10022 的来源尚未确定，保留原异常；备注随既有日志进入 Sentry，
                    # 不再额外记录一次，遥测开关和脱敏策略继续由原入口负责。
                    if diagnostic is not None:
                        error.add_note(diagnostic)
                    raise
        finally:
            try:
                sock.close()
            finally:
                transport._sock = None
                try:
                    if transport._server is not None:
                        transport._server._detach()
                finally:
                    transport._server = None
                    transport._called_connection_lost = True


def _is_transient_accept_error(error: OSError) -> bool:
    """判断 accept 报错是否只属于本次连接，监听套接字仍可继续使用。"""
    return getattr(error, "winerror", None) in _TRANSIENT_ACCEPT_WINERRORS


def _report_accept_failure(loop: Any, sock: socket.socket, error: OSError) -> None:
    """沿用上游语义上报并关闭监听套接字：套接字本身出问题时不再继续接受。"""
    from asyncio import trsock

    loop.call_exception_handler(
        {
            "message": "Accept failed on a socket",
            "exception": error,
            "socket": trsock.TransportSocket(sock),
        }
    )
    sock.close()


def _start_serving(
    self: Any,
    protocol_factory: Callable[[], BaseProtocol],
    sock: socket.socket,
    sslcontext: Any = None,
    server: Any = None,
    backlog: int = 100,
    ssl_handshake_timeout: float | None = None,
    ssl_shutdown_timeout: float | None = None,
) -> None:
    """替代 BaseProactorEventLoop._start_serving，单条连接失败后继续接受连接。

    只有「已完成的那次 accept 报出的连接级错误」可以丢弃连接后重来；重新挂起 accept
    就失败，说明监听套接字状态已不可信（例如已不在监听），此时按上游行为上报并关闭，
    不再重试，避免把持续的监听故障变成空转。
    """

    def loop(future: Any = None) -> None:
        try:
            if future is not None:
                try:
                    conn, addr = future.result()
                except OSError as error:
                    if sock.fileno() == -1:
                        return
                    if not _is_transient_accept_error(error):
                        _report_accept_failure(self, sock, error)
                        return
                    # 延迟导入：本模块在事件循环启动前装载，避免引入 app.utils 的导入顺序依赖
                    from app.utils import get_logger

                    get_logger("事件循环").debug(
                        f"accept 丢弃对端已断开的连接: WinError={getattr(error, 'winerror', None)}"
                    )
                    self.call_soon(loop)
                    return
                protocol = protocol_factory()
                if sslcontext is not None:
                    self._make_ssl_transport(
                        conn,
                        protocol,
                        sslcontext,
                        server_side=True,
                        extra={"peername": addr},
                        server=server,
                        ssl_handshake_timeout=ssl_handshake_timeout,
                        ssl_shutdown_timeout=ssl_shutdown_timeout,
                    )
                else:
                    self._make_socket_transport(
                        conn, protocol, extra={"peername": addr}, server=server
                    )
            if self.is_closed():
                return
            pending = self._proactor.accept(sock)
        except OSError as error:
            # 重新挂起 accept 就失败：监听套接字状态已不可信，按上游上报并关闭，不重试
            if sock.fileno() != -1:
                _report_accept_failure(self, sock, error)
        except exceptions.CancelledError:
            sock.close()
        else:
            self._accept_futures[sock.fileno()] = pending
            pending.add_done_callback(loop)

    self.call_soon(loop)


def install_windows_connection_cleanup() -> None:
    """在创建事件循环前安装一次，覆盖后端各 Windows Proactor 连接。"""
    if sys.platform != "win32":
        return

    from asyncio import proactor_events

    # 项目锁定 Python 3.12；此处依赖其 _detach() 无参契约。升级 Python 时应重新
    # 核对并移除兼容实现，前提是上游已保证任意 shutdown 失败后仍完成资源清理。
    setattr(
        proactor_events._ProactorBasePipeTransport,
        "_call_connection_lost",
        _call_connection_lost,
    )
    # 同上，依赖 3.12 的 _accept_futures 与 _proactor.accept() 契约；上游若改为
    # 「瞬时 accept 错误不关闭监听套接字」即可整体移除。
    setattr(proactor_events.BaseProactorEventLoop, "_start_serving", _start_serving)


def install_websockets_connection_cleanup() -> None:
    """在创建事件循环前安装 websockets 15.0.1 客户端断线兼容。"""
    from websockets import __version__

    if __version__ != "15.0.1":
        return

    from websockets.asyncio.client import ClientConnection
    from websockets.asyncio.messages import Assembler

    with _WEBSOCKETS_CLEANUP_LOCK:
        original_connection_lost = ClientConnection.connection_lost
        marker = "_auto_mas_early_disconnect"
        if getattr(original_connection_lost, marker, False):
            return

        @wraps(original_connection_lost)
        def connection_lost(self: ClientConnection, exc: Exception | None) -> None:
            waiter = self.connection_lost_waiter
            if waiter.done() and not waiter.cancelled():
                return
            if not hasattr(self, "recv_messages"):
                # 代理 start_tls 失败时可能早于 connection_made 收到断线回调。
                # 空接收队列无需绑定传输，其余状态由原方法收尾。
                self.recv_messages = Assembler()
            original_connection_lost(self, exc)

        setattr(connection_lost, marker, True)
        setattr(ClientConnection, "connection_lost", connection_lost)
