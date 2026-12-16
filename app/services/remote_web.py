"""Optional, authenticated browser listener for the existing AUTO-MAS UI."""

import asyncio
import hmac
import os
import posixpath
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
from app.utils.common.supervision import is_supervised
from app.utils.remote_origin import REMOTE_CLIENT_HOST, remote_request

SESSION_COOKIE = "auto_mas_remote"
# 会话失效（未登录、到期或后端重启后内存里的会话已清空）时网关 401 带上这个头，
# 网页据此回登录页；后端业务接口自己的 401（例如分享站未登录）不带，不会被误判。
SESSION_STATE_HEADER = "X-AUTO-MAS-Remote-Session"
SESSION_EXPIRED = "expired"
EXPIRED_LOGIN_PATH = "/login?expired=1"
EXPIRED_NOTICE = (
    '<p role="status">登录已失效：会话保存在主机上的 AUTO-MAS 里，'
    "它重启过或会话到期后需要重新登录。</p>"
)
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
# 远程网页页面实际使用的分组。纯桌面能力（OCR 截图点击、安装器更新）与页面不用的
# 通用下载（下载器直接出站，无法逐次套用远程来源的出站限制）不放行。
REMOTE_API_GROUPS = {
    "info",
    "scripts",
    "plan",
    "games",
    "queue",
    "dispatch",
    "history",
    "i18n",
    "setting",
    "share",
    "background_tasks",
    "plugin",
    "plugin_registry",
    "plugin_catalog",
    "plugin_config",
    "res",
    "tools",
}
# 放行分组里仍需拒绝远程访问的接口（按前缀匹配规范化后的路径）：操作主机桌面与
# 显示设备、整包导出含明文凭据的数据备份、仅供本机诊断与升级流程使用的接口，以及
# 改变插件环境的入口（目录项写安装触发器、安装后的重启交接）。网页端插件环境只读：
# 已装插件与市场目录照常查询，各插件自己的路由与面板资源照常转发；安装、升级、
# 卸载命令另由触发器入口按目标拒绝（见 remote_origin.remote_plugin_change_denied）。
REMOTE_BLOCKED_PREFIXES = (
    "/api/setting/virtual-display/",
    "/api/setting/backup",
    "/api/plugin/issue-report-",
    "/api/plugin/installation/restart",
    "/api/plugin/installation/resume",
    "/api/plugin_catalog/update",
)


def remote_api_allowed(path: str) -> bool:
    """按规范化后的路径判断远程网页能否调用该接口。"""
    # 折叠 //、. 与 ..，避免借路径写法绕过分组和前缀判断
    normalized = posixpath.normpath(path)
    parts = normalized.split("/")
    if len(parts) < 3 or parts[1] != "api":
        return False
    if normalized in REMOTE_CORE_PATHS:
        return True
    if parts[2] not in REMOTE_API_GROUPS:
        return False
    return not any(
        normalized == prefix.rstrip("/") or normalized.startswith(prefix)
        for prefix in REMOTE_BLOCKED_PREFIXES
    )


# 登录失败退避：网关多经隧道或反向代理访问，看不到真实来源，因此全局计数
LOGIN_FAILURE_WINDOW = 60.0
LOGIN_FAILURE_LIMIT = 5
LOGIN_LOCKOUT_SECONDS = 60.0

# API 响应从不需要渲染；直接打开附件等响应时也不能在本源执行脚本
API_CONTENT_SECURITY_POLICY = b"default-src 'none'; sandbox; frame-ancestors 'none'"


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
        report: Callable[[str], None] = lambda _message: None,
    ) -> None:
        self.backend = backend
        self.is_ready = is_ready
        self.settings = settings
        self.report = report
        self.sessions: dict[str, float] = {}
        self.login_failures: list[float] = []
        self.login_locked_until = 0.0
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
        api = path.startswith("/api/")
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
                            # 304 沿用原缓存策略，否则浏览器会按 no-store 废掉已缓存的资源
                            cache_control
                            if message["status"] in {200, 304}
                            else b"no-store",
                        ),
                        (b"x-content-type-options", b"nosniff"),
                        (b"x-frame-options", b"DENY"),
                        (b"referrer-policy", b"same-origin"),
                    ]
                )
                if api:
                    headers = [
                        (key, value)
                        for key, value in headers
                        if key != b"content-security-policy"
                    ]
                    headers.append(
                        (b"content-security-policy", API_CONTENT_SECURITY_POLICY)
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
            # 带着旧 Cookie 来的是会话失效，没有 Cookie 的是首次打开
            expired = SESSION_COOKIE in connection.cookies
            response = (
                JSONResponse(
                    {"detail": "远程会话已失效"},
                    status_code=401,
                    headers={SESSION_STATE_HEADER: SESSION_EXPIRED},
                )
                if path.startswith("/api/")
                else RedirectResponse(
                    EXPIRED_LOGIN_PATH if expired else "/login", status_code=303
                )
            )
            await response(scope, receive, send_with_headers)
            return

        if api and path != "/api/core/ws_meta":
            if not remote_api_allowed(path):
                await Response(status_code=404)(scope, receive, send_with_headers)
                return
            # 后端看到的来源改为非本机，只认本机地址的守卫会一律拒绝远程请求
            forwarded = {**scope, "client": (REMOTE_CLIENT_HOST, 0)}
            with remote_request():
                await self.backend(forwarded, receive, send_with_headers)
            return

        if path.lower().endswith(".map"):
            await Response(status_code=404)(scope, receive, send_with_headers)
            return

        await self.frontend(scope, receive, send_with_headers)

    async def login(self, request: Request) -> Response:
        if request.method in {"GET", "HEAD"}:
            if self.expires_at(request) > time.monotonic():
                return RedirectResponse("/", status_code=303)
            notice = EXPIRED_NOTICE if request.query_params.get("expired") else ""
            return HTMLResponse(LOGIN_PAGE.replace("{error}", notice))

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
        now = time.monotonic()
        if now < self.login_locked_until:
            return HTMLResponse(
                LOGIN_PAGE.replace(
                    "{error}", '<p role="alert">尝试次数过多，请稍后再试。</p>'
                ),
                status_code=429,
                headers={"Retry-After": str(int(self.login_locked_until - now) + 1)},
            )
        if not hmac.compare_digest(
            candidate.encode("utf-8"), self.settings.key.encode("ascii")
        ):
            self.login_failures = [
                at for at in self.login_failures if now - at < LOGIN_FAILURE_WINDOW
            ] + [now]
            if len(self.login_failures) >= LOGIN_FAILURE_LIMIT:
                self.login_failures.clear()
                self.login_locked_until = now + LOGIN_LOCKOUT_SECONDS
                self.report(
                    f"远程网页登录连续失败 {LOGIN_FAILURE_LIMIT} 次，"
                    f"暂停登录 {int(LOGIN_LOCKOUT_SECONDS)} 秒"
                )
            return HTMLResponse(
                LOGIN_PAGE.replace(
                    "{error}", '<p role="alert">访问密钥有误，请重试。</p>'
                ),
                status_code=401,
            )

        self.login_failures.clear()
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
            SESSION_COOKIE,
            secure=self.settings.secure,
            httponly=True,
            samesite="strict",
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
                # 没有外部监督器时，“重启软件”只会让后端退出，网页无法再连上
                "supervised": is_supervised(),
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
            RemoteWeb(backend, settings, is_ready=is_ready, report=report),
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
