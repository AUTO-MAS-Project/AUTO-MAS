"""本机外部应用的 WebSocket 客户端。插件与宿主前端的通信仍走 ws_relay。"""

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed


class _LocalConnect(connect):
    def process_redirect(self, exc: Exception) -> Exception:
        # 固定回环地址及根路径，不允许服务端重定向到宿主或其他机器。
        return exc


async def connect_local(port: int, *, timeout: float = 3.0) -> ClientConnection:
    """仅连接本机指定端口的根路径。调用方负责在 finally 关闭连接。"""
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("无效的本机端口")
    return await _LocalConnect(
        f"ws://127.0.0.1:{port}/",
        proxy=None,
        open_timeout=timeout,
        close_timeout=timeout,
    )


__all__ = ["ClientConnection", "ConnectionClosed", "connect_local"]
