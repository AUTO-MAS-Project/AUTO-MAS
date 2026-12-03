"""星铁旧宿主入口退出 HTTP 契约。"""

import httpx
import pytest
from fastapi import FastAPI

from app.api import scripts_router


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "endpoint", "body"),
    [
        ("GET", "stage-options", None),
        ("GET", "capabilities", None),
        ("POST", "update", {"scriptId": "script", "engine": "M7A", "action": "check"}),
        ("POST", "cloud-login", {"scriptId": "script", "userId": "account"}),
        ("GET", "managed-config", None),
        ("GET", "sra-profiles", None),
    ],
)
async def test_retired_hsr_routes_return_not_found(method, endpoint, body):
    app = FastAPI()
    app.include_router(scripts_router)
    path = f"/api/scripts/hsr/{endpoint}"

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as client:
        response = await client.request(method, path, json=body)

    assert response.status_code == 404
    assert path not in app.openapi()["paths"]
