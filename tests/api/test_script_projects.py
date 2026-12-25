"""脚本创建、项目提示和图标只读取已登记的项目服务契约。"""

from base64 import b64decode
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.scripts import router
from app.core import Plugin
from app.plugin.services import ServiceRegistry

pytestmark = pytest.mark.asyncio

LIST = "/api/scripts/creation/project-sources"
REUSE = "/api/scripts/creation/reuse-project"
ICON = "/api/scripts/project-icon"
ICON_SERVICE = "maafw.project.v1.get_icon"
ICON_NOT_FOUND = {"detail": "项目图标不存在"}
INSTALL_PLUGIN = "请安装并启用支持此操作的 MFW 项目更新插件"


@pytest.fixture
def services(monkeypatch):
    registry = ServiceRegistry()
    monkeypatch.setattr(Plugin, "services", registry)
    return registry


@pytest_asyncio.fixture
async def client(services):
    app = FastAPI()
    app.include_router(router)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as http:
        yield http


@pytest.mark.parametrize("filename", ["project.png", "project.PNG"])
async def test_project_icon_serves_file_and_ignores_revision(
    client, services, tmp_path, filename
):
    icon = tmp_path / filename
    content = b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC"
    )
    icon.write_bytes(content)
    provider = AsyncMock(return_value={"ok": True, "path": str(icon)})
    services.register(ICON_SERVICE, provider, owner="updates")

    response = await client.get(ICON, params={"scriptId": "target", "rev": "42"})

    assert response.status_code == 200
    assert "no-cache" in response.headers["cache-control"]
    assert response.headers["content-type"] == "image/png"
    assert response.content == content
    provider.assert_awaited_once_with({"script_id": "target"})


@pytest.mark.parametrize(
    ("endpoint", "service", "body", "service_request", "failure_code", "reason"),
    [
        (
            REUSE,
            "maafw.project.v1.clone_embedded",
            {"scriptId": "target", "sourceScriptId": "source"},
            {"script_id": "target", "source_script_id": "source"},
            "clone_failed",
            "所选脚本正在运行",
        ),
    ],
)
async def test_project_changes_return_public_messages(
    client, services, endpoint, service, body, service_request, failure_code, reason
):
    assert (await client.post(endpoint, json=body)).json() == {
        "code": 503,
        "status": "error",
        "message": INSTALL_PLUGIN,
    }

    provider = AsyncMock(
        return_value={"ok": True, "message": "操作完成", "data": {"copyPath": "/copy"}}
    )
    services.register(service, provider, owner="updates")

    assert (await client.post(endpoint, json=body)).json() == {
        "code": 200,
        "status": "success",
        "message": "操作完成",
    }
    provider.assert_awaited_once_with(service_request)

    provider.return_value = {
        "ok": False,
        "code": failure_code,
        "message": reason,
        "detail": {"http_code": 409, "internal": "private"},
    }
    assert (await client.post(endpoint, json=body)).json() == {
        "code": 409,
        "status": "error",
        "message": reason,
    }


@pytest.mark.parametrize(
    ("endpoint", "service", "body"),
    [
        (LIST, "list_embedded_sources", {}),
        (REUSE, "clone_embedded", {"scriptId": "target", "sourceScriptId": "source"}),
    ],
)
async def test_project_endpoints_hide_unexpected_service_errors(
    client, services, endpoint, service, body
):
    services.register(
        f"maafw.project.v1.{service}",
        AsyncMock(side_effect=RuntimeError("private upstream error")),
        owner="provider",
    )

    response = await client.post(endpoint, json=body)
    assert response.json()["code"] == 500
    assert "private" not in response.text
