"""首页资源关卡使用可选服务，将服务结果投影为展示字段。"""

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.info import router
from app.core import Plugin
from app.plugin.services import ServiceRegistry

ENDPOINT = "/api/info/home/resource-stages"
SERVICE = "arknights.stage_overview"


@pytest.mark.asyncio
async def test_home_resource_stages_project_the_enabled_provider(monkeypatch):
    app = FastAPI()
    app.include_router(router)
    services = ServiceRegistry()
    monkeypatch.setattr(Plugin, "services", services)

    async def stage_overview(*, refresh):
        assert refresh is False
        return {
            "Official": {
                "Activity": [{"private": "unused"}],
                "Resource": [
                    {
                        "Display": "LS-6",
                        "Value": "LS-6",
                        "Drop": "2004",
                        "DropName": "作战记录",
                        "Activity": {"unknown": "private metadata"},
                        "unknown": "private metadata",
                    }
                ],
            },
            "Other": {"Resource": [{"private": "other server"}]},
        }

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.get(ENDPOINT)).json()["data"] == []

        services.register(SERVICE, stage_overview, owner="resource-provider")
        payload = (await client.get(ENDPOINT)).json()
        assert payload["code"] == 200
        assert payload["data"] == [
            {
                "Display": "LS-6",
                "Value": "LS-6",
                "Drop": "2004",
                "DropName": "作战记录",
                "Activity": {"Tip": ""},
            }
        ]

        services.unregister_owner("resource-provider")
        assert (await client.get(ENDPOINT)).json()["data"] == []


@pytest.mark.parametrize("malformed", [False, True])
@pytest.mark.asyncio
async def test_home_resource_stage_failure_is_not_an_empty_success(
    monkeypatch, malformed
):
    app = FastAPI()
    app.include_router(router)
    services = ServiceRegistry()
    monkeypatch.setattr(Plugin, "services", services)

    async def stage_overview(*, refresh):
        if malformed:
            return {"Official": {"Resource": [{"unexpected": "private metadata"}]}}
        raise RuntimeError("private upstream error")

    services.register(SERVICE, stage_overview, owner="resource-provider")
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get(ENDPOINT)

    assert response.json()["code"] == 500
    assert response.json()["data"] == []
    assert "private" not in response.text
