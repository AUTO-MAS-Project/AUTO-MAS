"""真实通知设置与 Webhook 转发，HTTP 只到本次测试替身。"""

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest_asyncio
from fastapi import FastAPI

from app.api import setting
from app.core import Config, Notify
from app.core.notify.channels.webhook.transport import Sender
from app.core.notify.tasks import NotificationTasks
from app.core.notify.transport import Notification
from app.models.config import GlobalConfig
from app.models.notification.channel import HttpDependencies
from tests.config_support import activate_config

WEBHOOK_BODY = {
    "Info": {"Name": "已有转发", "Enabled": True},
    "Data": {
        "Url": "https://example.org/forward-mas",
        "Template": '{"title":"{title}","message":"{content}","source":"mas"}',
    },
}


@pytest_asyncio.fixture
async def notification(isolated_app_paths, monkeypatch):
    config = await activate_config(
        GlobalConfig.build(), isolated_app_paths.config_path / "setting.yaml"
    )
    monkeypatch.setattr(Config, "setting", config)
    monkeypatch.setattr(Config, "startup_notices", [])
    relay = SimpleNamespace(
        sent=[], status_code=200, gate=None, started=asyncio.Event()
    )

    async def capture(request):
        relay.sent.append(json.loads(request.content))
        relay.started.set()
        if relay.gate is not None:
            await relay.gate.wait()
        return httpx.Response(relay.status_code)

    sender = Sender(
        HttpDependencies(
            read_proxy=lambda: None,
            http_factory=lambda **_: httpx.AsyncClient(
                transport=httpx.MockTransport(capture)
            ),
            logger=setting.logger,
        )
    )
    transport = Notification(SimpleNamespace(sender=lambda *_args, **_kw: sender))
    monkeypatch.setitem(Notify.__dict__, "_transport", transport)
    tasks = NotificationTasks()
    monkeypatch.setattr(Notify, "tasks", tasks)
    app = FastAPI()
    app.include_router(setting.router)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            uid = (await client.post("/api/setting/webhook/add")).json()["webhookId"]
            res = await client.post(
                "/api/setting/webhook/update",
                json={"webhookId": uid, "data": WEBHOOK_BODY},
            )
            assert res.json()["code"] == 200, res.json()
            yield client, relay
    finally:
        await tasks.close()


async def set_enabled(client, enabled):
    response = await client.post(
        "/api/setting/update", json={"data": {"Notify": {"IfSendTaskRetry": enabled}}}
    )
    assert response.status_code == 200 and response.json()["code"] == 200
    body = (await client.post("/api/setting/get")).json()["data"]["Notify"]
    assert body["IfSendTaskRetry"] is enabled
