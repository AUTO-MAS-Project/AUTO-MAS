import asyncio
import secrets

import anyio
import pytest
from fastapi import FastAPI, WebSocket
from starlette.applications import Starlette
from starlette.routing import Mount
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.core.ws import MainConnection, Publisher
from app.services.remote_web import RemoteSettings, RemoteWeb, serve_remote_web

ORIGIN = "https://mas.example"
WS_URL = "wss://mas.example/api/core/ws"
EVENT = {"id": "test-task", "type": "task.log.updated", "data": {"text": "sample"}}


@pytest.fixture
def remote(tmp_path):
    (tmp_path / "index.html").write_text("<h1>AUTO-MAS</h1>", encoding="utf-8")
    key = secrets.token_hex(24)
    backend = FastAPI()

    @backend.post("/api/dispatch/probe")
    async def dispatch():
        await Publisher.send(id=EVENT["id"], type=EVENT["type"], data=EVENT["data"])
        return {"accepted": True}

    @backend.post("/api/core/close")
    async def close():
        pytest.fail("The browser must never reach the desktop close endpoint.")

    @backend.websocket("/api/core/ws")
    async def desktop(socket: WebSocket):
        await MainConnection.serve(socket)

    gateway = RemoteWeb(
        backend, RemoteSettings(ORIGIN, key, tmp_path, 36165), is_ready=lambda: True
    )

    async def remote_gateway(scope, receive, send):
        if scope["type"] == "websocket":
            # TestClient 发出断线事件后会立即取消会话，让网关先处理断线和收尾。
            with anyio.fail_after(15, shield=True):
                await gateway(scope, receive, send)
        else:
            await gateway(scope, receive, send)

    app = Starlette(routes=[Mount("/desktop", backend), Mount("/", remote_gateway)])
    with TestClient(app, base_url=ORIGIN, follow_redirects=False) as client:
        yield client, key


def test_remote_login_origin_and_logout(remote):
    client, key = remote
    assert client.get("/").headers["location"] == "/login"
    assert (
        client.post("/api/dispatch/probe", headers={"origin": ORIGIN}).status_code
        == 401
    )
    assert client.post("/login", data={"key": key}).status_code == 403
    assert (
        client.post(
            "/login", headers={"origin": ORIGIN}, data={"key": "bad"}
        ).status_code
        == 401
    )
    response = client.post("/login", headers={"origin": ORIGIN}, data={"key": key})
    assert response.status_code == 303
    assert all(
        flag in response.headers["set-cookie"]
        for flag in ["HttpOnly", "Secure", "SameSite=strict"]
    )
    assert client.get("/").text == "<h1>AUTO-MAS</h1>"
    assert (
        client.post(
            "/api/dispatch/probe", headers={"origin": "https://other.example"}
        ).status_code
        == 403
    )
    assert client.post("/api/core/close", headers={"origin": ORIGIN}).status_code == 404
    assert client.get("/openapi.json").status_code == 404
    meta = client.get("/api/core/ws_meta").json()
    assert meta["wsPath"] == "/api/core/ws"
    assert isinstance(meta["hostUtcOffsetMinutes"], int)

    assert client.post("/logout", headers={"origin": ORIGIN}).status_code == 303
    assert (
        client.post("/api/dispatch/probe", headers={"origin": ORIGIN}).status_code
        == 401
    )


def test_hashed_assets_are_cached_and_compressed(remote, tmp_path):
    client, key = remote
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "page-1a2b3c.js").write_text(
        "export const page = 1;\n" * 200, encoding="utf-8"
    )
    assert client.get("/assets/page-1a2b3c.js").headers["location"] == "/login"
    client.post("/login", headers={"origin": ORIGIN}, data={"key": key})

    asset = client.get("/assets/page-1a2b3c.js", headers={"accept-encoding": "gzip"})
    assert asset.status_code == 200
    assert asset.headers["content-encoding"] == "gzip"
    assert asset.headers["cache-control"] == "private, max-age=31536000, immutable"
    assert asset.text.startswith("export const page = 1;")

    assert client.get("/assets/missing.js").headers["cache-control"] == "no-store"
    assert client.get("/").headers["cache-control"] == "no-store"
    assert client.get("/api/core/ws_meta").headers["cache-control"] == "no-store"


def test_browser_events_do_not_replace_desktop_or_other_browser(remote):
    client, key = remote
    headers = {"origin": ORIGIN}
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(WS_URL, headers=headers):
            pytest.fail("An unauthenticated browser connected.")

    client.post("/login", headers=headers, data={"key": key})
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            WS_URL, headers={"origin": "https://other.example"}
        ):
            pytest.fail("A cross-origin browser connected.")

    with (
        client.websocket_connect("/desktop/api/core/ws") as desktop,
        client.websocket_connect(WS_URL, headers=headers) as browser,
        client.websocket_connect(WS_URL, headers=headers) as other_browser,
    ):
        assert client.post("/api/dispatch/probe", headers=headers).json() == {
            "accepted": True
        }
        assert (
            desktop.receive_json()
            == browser.receive_json()
            == other_browser.receive_json()
            == EVENT
        )
        browser.send_json({"id": "Main", "type": "core.close", "data": {}})
        with pytest.raises(WebSocketDisconnect) as rejected:
            browser.receive_json()
        assert rejected.value.code == 1008
        assert client.post("/api/dispatch/probe", headers=headers).status_code == 200
        assert desktop.receive_json() == other_browser.receive_json() == EVENT


def test_same_port_as_desktop_skips_remote_entry(tmp_path, monkeypatch):
    (tmp_path / "index.html").write_text("<h1>AUTO-MAS</h1>", encoding="utf-8")
    monkeypatch.setenv("AUTO_MAS_REMOTE_ORIGIN", "http://127.0.0.1:36165")
    monkeypatch.setenv("AUTO_MAS_REMOTE_PORT", "36165")
    monkeypatch.setenv("AUTO_MAS_REMOTE_ASSETS", str(tmp_path))
    reports: list[str] = []

    async def run() -> None:
        async with serve_remote_web(
            FastAPI(),
            access_key=secrets.token_hex(24),
            is_ready=lambda: True,
            report=reports.append,
            desktop_port=36165,
        ):
            # 桌面后端照常运行，远程入口不得抢占同一端口
            assert not any(
                task.get_name() != asyncio.current_task().get_name()
                for task in asyncio.all_tasks()
            )

    asyncio.run(run())
    assert len(reports) == 1 and "36165" in reports[0]


def test_expired_session_is_distinguishable_after_backend_restart(remote, tmp_path):
    """会话只存在内存里：后端重启后旧 Cookie 失效，网页要能认出是会话失效而不是断线。"""
    client, key = remote
    first = client.post("/api/dispatch/probe", headers={"origin": ORIGIN})
    assert first.status_code == 401
    assert first.headers["x-auto-mas-remote-session"] == "expired"

    client.post("/login", headers={"origin": ORIGIN}, data={"key": key})
    assert client.post("/api/dispatch/probe", headers={"origin": ORIGIN}).json() == {
        "accepted": True
    }

    # 模拟后端重启：新的网关实例没有任何会话，浏览器仍带着旧 Cookie
    restarted = RemoteWeb(
        FastAPI(), RemoteSettings(ORIGIN, key, tmp_path, 36165), is_ready=lambda: True
    )
    with TestClient(
        Starlette(routes=[Mount("/", restarted)]),
        base_url=ORIGIN,
        follow_redirects=False,
        cookies=dict(client.cookies),
    ) as stale:
        api = stale.post("/api/dispatch/probe", headers={"origin": ORIGIN})
        assert api.status_code == 401
        assert api.headers["x-auto-mas-remote-session"] == "expired"
        assert stale.get("/").headers["location"] == "/login?expired=1"
        assert "登录已失效" in stale.get("/login?expired=1").text

    # 没有 Cookie 的首次打开不提示失效
    client.cookies.clear()
    assert client.get("/").headers["location"] == "/login"
    assert "登录已失效" not in client.get("/login").text
