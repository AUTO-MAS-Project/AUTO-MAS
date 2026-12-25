"""面板只能撤销自己发起的设备授权。成功后的登录状态仍由宿主共享。"""

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api import share
from app.services.common.config_center import ConfigCenterClient


@pytest.mark.asyncio
async def test_panel_cleanup_only_cancels_its_pending_session(monkeypatch):
    center = ConfigCenterClient()
    request = AsyncMock(
        side_effect=[
            {"device_code": "first", "user_code": "first"},
            {"device_code": "second", "user_code": "second"},
            {"device_code": "store", "user_code": "store"},
            {"status": "authorized", "username": "demo", "access_token": "test"},
        ]
    )
    monkeypatch.setattr(center, "_request", request)
    monkeypatch.setattr(share, "ConfigCenter", center)
    app = FastAPI()
    app.include_router(share.router)
    first = {"ownerId": uuid4().hex}
    second = {"ownerId": uuid4().hex}
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test/api/share/auth/"
    ) as client:

        async def auth(action, owner=None):
            response = await client.post(action, json=owner)
            assert response.status_code == 200
            return response.json()

        assert (await auth("start", first))["userCode"] == "first"
        assert (await auth("poll", second))["authStatus"] == "idle"
        assert (await auth("cancel"))["authStatus"] == "idle"
        assert (await auth("status", first))["authStatus"] == "pending"
        assert request.await_count == 1

        assert (await auth("start", second))["userCode"] == "second"
        assert (await auth("cancel", first))["authStatus"] == "idle"
        assert (await auth("status", second))["userCode"] == "second"
        assert (await auth("cancel", second))["authStatus"] == "idle"
        assert (await auth("status", second))["authStatus"] == "idle"

        assert (await auth("start"))["userCode"] == "store"
        await auth("cancel", second)
        assert (await auth("status"))["authStatus"] == "pending"
        assert (await auth("poll"))["authStatus"] == "authorized"
        assert (await auth("cancel", first))["authStatus"] == "authorized"
        assert (await auth("status", second))["username"] == "demo"
