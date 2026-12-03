"""Optional, authenticated browser listener for the existing AUTO-MAS UI."""

import asyncio
import hmac
import os
import secrets
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import uvicorn
from starlette.applications import Starlette
from starlette.middleware.gzip import GZipMiddleware
from starlette.requests import HTTPConnection, Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from starlette.websockets import WebSocket, WebSocketDisconnect

from app.core.ws.observers import observe

SESSION_COOKIE = "auto_mas_remote"
SESSION_SECONDS = 12 * 60 * 60
MAX_SESSIONS = 64
MAX_LOGIN_BYTES = 2048

LOGIN_PAGE = """<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>AUTO-MAS 远程访问</title>
<style>
body{color-scheme:light dark;font:1rem system-ui;margin:0;min-height:100vh;
display:grid;place-items:center;background:Canvas;color:CanvasText}
main{width:min(24rem,calc(100% - 3rem))}h1{font-size:1.55rem}
label,input,button{display:block;margin-top:.8rem}
input,button{box-sizing:border-box;width:100%;padding:.7rem;font:inherit}button{cursor:pointer}
</style></head>
<body><main><h1>AUTO-MAS 远程访问</h1>
<form action="/login" method="post">
<label for="access-key">访问密钥</label>
<input id="access-key" name="key" type="password" autocomplete="current-password" required autofocus>
<button type="submit">登录</button></form>{error}</main></body></html>"""

# Browser clients get their own event connection and only the core routes
# needed for status and startup notices.
REMOTE_CORE_PATHS = {
    "/api/core/health",
    "/api/core/mcp/status",
    "/api/core/mcp/home-painted",
}
REMOTE_API_GROUPS = {
    "info",
    "scripts",
    "plan",
    "games",
    "queue",
    "dispatch",
    "history",
    "i18n",
    "community",
    "setting",
    "share",
    "update",
    "ocr",
    "openclaw",
    "config",
    "plugin",
    "plugin_registry",
    "plugin_catalog",
    "plugin_config",
    "download",
    "emulator",
    "res",
    "tools",
}


IMMUTABLE_ASSET_CACHE = b"private, max-age=31536000, immutable"


@dataclass(frozen=True)
class RemoteSettings:
    origin: str
    key: str
    assets: Path
    port: int

    @property
    def secure(self) -> bool:
        return self.origin.startswith("https://")

    @classmethod
    def from_environment(cls, *, access_key: str) -> "RemoteSettings":
        origin = os.environ.get("AUTO_MAS_REMOTE_ORIGIN", "")
        parsed = urlsplit(origin)
        if (
            not parsed.hostname
            or parsed.netloc != parsed.netloc.lower()
            or parsed.username is not None
            or parsed.path
            or parsed.query
            or parsed.fragment
            or origin != f"{parsed.scheme}://{parsed.netloc}"
            or parsed.scheme not in {"http", "https"}
            or (parsed.scheme == "http" and parsed.hostname != "127.0.0.1")
        ):
            raise ValueError(
                "远程网页需要有效的 AUTO_MAS_REMOTE_ORIGIN，公网入口必须使用 HTTPS"
            )

        key = access_key
        if not 32 <= len(key) <= 128 or not key.isascii() or not key.isalnum():
            raise ValueError("AUTO_MAS_REMOTE_KEY 必须是 32 至 128 位字母和数字")

        assets = Path(
            os.environ.get("AUTO_MAS_REMOTE_ASSETS", "frontend/dist-remote")
        ).resolve()
        if not (assets / "index.html").is_file():
            raise ValueError("找不到远程网页构建产物，请设置 AUTO_MAS_REMOTE_ASSETS")

        port = int(os.getenv("AUTO_MAS_REMOTE_PORT", "36165"))
        if not 1 <= port <= 65535 or (parsed.scheme == "http" and parsed.port != port):
            raise ValueError("远程网页端口无效或与本地测试入口不一致")

        return cls(origin=origin, key=key, assets=assets, port=port)


class RemoteWeb:
    def __init__(
        self,
        backend: ASGIApp,
        settings: RemoteSettings,
        *,
        is_ready: Callable[[], bool],
    ) -> None:
        self.backend = backend
        self.is_ready = is_ready
        self.settings = settings
        self.sessions: dict[str, float] = {}
        self.frontend = Starlette(
            routes=[
                Route("/login", self.login, methods=["GET", "POST"]),
                Route("/logout", self.logout, methods=["POST"]),
                Route("/api/core/ws_meta", self.ws_meta),
                WebSocketRoute("/api/core/ws", self.websocket),
                Mount(
                    "/",
                    app=GZipMiddleware(
                        StaticFiles(directory=settings.assets, html=True),
                        minimum_size=1024,
                    ),
                ),
            ],
        )

    def expires_at(self, connection: HTTPConnection) -> float:
        return self.sessions.get(connection.cookies.get(SESSION_COOKIE, ""), 0)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        connection = HTTPConnection(scope)
        websocket = scope["type"] == "websocket"
        path = scope["path"]
        # Vite names files under /assets/ by content hash, so a signed-in browser
        # may keep them; pages and API responses stay uncached.
        cache_control = (
            IMMUTABLE_ASSET_CACHE
            if path.startswith("/assets/") and scope.get("method") in {"GET", "HEAD"}
            else b"no-store"
        )

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = [
                    (key, value)
                    for key, value in message["headers"]
                    if key != b"cache-control"
                    and not key.startswith(b"access-control-")
                ]
                headers.extend(
                    [
                        (
                            b"cache-control",
                            cache_control if message["status"] == 200 else b"no-store",
                        ),
                        (b"x-content-type-options", b"nosniff"),
                        (b"x-frame-options", b"DENY"),
                        (b"referrer-policy", b"same-origin"),
                    ]
                )
                message["headers"] = headers
            await send(message)

        same_origin = connection.headers.get("origin") == self.settings.origin
        signed_in = self.expires_at(connection) > time.monotonic()
        if websocket:
            if path != "/api/core/ws" or not same_origin or not signed_in:
                await send({"type": "websocket.close", "code": 1008})
                return
            if not self.is_ready():
                await send({"type": "websocket.close", "code": 1013})
                return
            await self.frontend(scope, receive, send)
            return

        if scope["method"] not in {"GET", "HEAD"} and not same_origin:
            await Response(status_code=403)(scope, receive, send_with_headers)
            return

        if path == "/login":
            await self.frontend(scope, receive, send_with_headers)
            return

        if not signed_in:
            response = (
                JSONResponse({"detail": "远程会话已失效"}, status_code=401)
                if path.startswith("/api/")
                else RedirectResponse("/login", status_code=303)
            )
            await response(scope, receive, send_with_headers)
            return

        if path.startswith("/api/") and path != "/api/core/ws_meta":
            group = path.split("/", 3)[2]
            if group not in REMOTE_API_GROUPS and path not in REMOTE_CORE_PATHS:
                await Response(status_code=404)(scope, receive, send_with_headers)
                return
            await self.backend(scope, receive, send_with_headers)
            return

        if path.endswith(".map"):
            await Response(status_code=404)(scope, receive, send_with_headers)
            return

        await self.frontend(scope, receive, send_with_headers)

    async def login(self, request: Request) -> Response:
        if request.method in {"GET", "HEAD"}:
            if self.expires_at(request) > time.monotonic():
                return RedirectResponse("/", status_code=303)
            return HTMLResponse(LOGIN_PAGE.replace("{error}", ""))

        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_LOGIN_BYTES:
                return Response(status_code=413)
            body.extend(chunk)
        try:
            fields = parse_qs(body.decode("utf-8", errors="replace"), max_num_fields=4)
        except ValueError:
            return Response(status_code=400)
        candidate = fields.get("key", [""])[0]
        if not hmac.compare_digest(
            candidate.encode("utf-8"), self.settings.key.encode("ascii")
        ):
            return HTMLResponse(
                LOGIN_PAGE.replace(
                    "{error}", '<p role="alert">访问密钥有误，请重试。</p>'
                ),
                status_code=401,
            )

        now = time.monotonic()
        self.sessions = {
            token: expiry for token, expiry in self.sessions.items() if expiry > now
        }
        self.sessions.pop(request.cookies.get(SESSION_COOKIE, ""), None)
        if len(self.sessions) >= MAX_SESSIONS:
            self.sessions.pop(next(iter(self.sessions)))
        token = secrets.token_urlsafe(32)
        self.sessions[token] = now + SESSION_SECONDS
        response = RedirectResponse("/", status_code=303)
        response.set_cookie(
            SESSION_COOKIE,
            token,
            max_age=SESSION_SECONDS,
            httponly=True,
            secure=self.settings.secure,
            samesite="strict",
        )
        return response

    async def logout(self, request: Request) -> Response:
        self.sessions.pop(request.cookies.get(SESSION_COOKIE, ""), None)
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(
            SESSION_COOKIE, secure=self.settings.secure, httponly=True
        )
        return response

    async def ws_meta(self, _request: Request) -> Response:
        offset = datetime.now().astimezone().utcoffset() or timedelta()
        return JSONResponse(
            {
                "devMode": False,
                "wsPath": "/api/core/ws",
                # 浏览器可能与主机不在同一时区，定时与历史按主机时区显示
                "hostUtcOffsetMinutes": int(offset.total_seconds() // 60),
            }
        )

    async def websocket(self, socket: WebSocket) -> None:
        with observe() as queue:
            await socket.accept()
            receive_task = asyncio.create_task(socket.receive())
            try:
                while self.expires_at(socket) > time.monotonic():
                    event_task = asyncio.create_task(queue.get())
                    try:
                        done, _ = await asyncio.wait(
                            {receive_task, event_task},
                            timeout=5,
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        if receive_task in done:
                            if receive_task.result()["type"] == "websocket.disconnect":
                                return
                            # Browser listeners have no desktop command channel.
                            await socket.close(code=1008)
                            return
                        if event_task in done:
                            event = event_task.result()
                            if event is None:
                                await socket.close(code=1013)
                                return
                            await asyncio.wait_for(socket.send_json(event), timeout=5)
                    finally:
                        event_task.cancel()
                        await asyncio.gather(event_task, return_exceptions=True)
                await socket.close(code=1008)
            except (WebSocketDisconnect, OSError):
                return
            except TimeoutError:
                await socket.close(code=1013)
            finally:
                receive_task.cancel()
                await asyncio.gather(receive_task, return_exceptions=True)


class BrowserServer(uvicorn.Server):
    @contextmanager
    def capture_signals(self) -> Iterator[None]:
        # The desktop server owns process signal handling.
        yield


@asynccontextmanager
async def serve_remote_web(
    backend: ASGIApp,
    *,
    access_key: str,
    is_ready: Callable[[], bool],
    report: Callable[[str], None],
    desktop_port: int,
) -> AsyncIterator[None]:
    try:
        settings = RemoteSettings.from_environment(access_key=access_key)
        if settings.port == desktop_port:
            # 远程监听不等 ASGI 初始化，可能先抢到端口并让桌面后端退出
            raise ValueError(
                f"AUTO_MAS_REMOTE_PORT 与桌面后端端口 {desktop_port} 相同，已跳过远程入口"
            )
    except ValueError as error:
        report(f"远程网页启动失败：{error}")
        yield
        return

    server = BrowserServer(
        uvicorn.Config(
            RemoteWeb(backend, settings, is_ready=is_ready),
            host="127.0.0.1",
            port=settings.port,
            lifespan="off",
            access_log=False,
            log_config=None,
        ),
    )

    async def run_listener() -> None:
        try:
            await server.serve()
        except SystemExit:
            report(f"远程网页无法监听回环端口 {settings.port}")

    task = asyncio.create_task(run_listener())
    try:
        yield
    finally:
        server.should_exit = True
        try:
            await asyncio.wait_for(task, timeout=3)
        except TimeoutError:
            report("远程网页连接未在关闭时限内结束")
