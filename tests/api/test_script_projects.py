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
IMPORT = "/api/scripts/project-hint/import"
DETECT = "/api/scripts/project-hint/detect"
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


async def test_project_icon_without_service_returns_404(client):
    response = await client.get(ICON, params={"scriptId": "target"})

    assert response.status_code == 404
    assert response.json() == ICON_NOT_FOUND


@pytest.mark.parametrize(
    "result",
    [
        {"ok": False, "code": "not_found", "reason": "private project path"},
        {"ok": True, "path": 42},
        None,
    ],
    ids=["not-found", "invalid-path-type", "invalid-result"],
)
async def test_project_icon_unavailable_result_returns_404(client, services, result):
    services.register(ICON_SERVICE, AsyncMock(return_value=result), owner="updates")

    response = await client.get(ICON, params={"scriptId": "target"})

    assert response.status_code == 404
    assert response.json() == ICON_NOT_FOUND


@pytest.mark.parametrize("filename", ["project.txt", "directory.png", "missing.png"])
async def test_project_icon_invalid_file_returns_404(
    client, services, tmp_path, filename
):
    (tmp_path / "project.txt").write_text("private project data", encoding="utf-8")
    (tmp_path / "directory.png").mkdir()
    provider = AsyncMock(return_value={"ok": True, "path": str(tmp_path / filename)})
    services.register(ICON_SERVICE, provider, owner="updates")

    response = await client.get(ICON, params={"scriptId": "target"})

    assert response.status_code == 404
    assert response.json() == ICON_NOT_FOUND


async def test_project_icon_provider_exception_returns_404(client, services):
    provider = AsyncMock(side_effect=RuntimeError("private project path"))
    services.register(ICON_SERVICE, provider, owner="updates")

    response = await client.get(ICON, params={"scriptId": "target"})

    assert response.status_code == 404
    assert response.json() == ICON_NOT_FOUND


async def test_project_icon_requires_script_id(client):
    response = await client.get(ICON)

    assert response.status_code == 422


async def test_project_sources_follow_provider_registration(client, services):
    assert (await client.post(LIST)).json()["data"] == []

    item = {
        "scriptId": "source",
        "name": "源托管",
        "type": "M9A",
        "projectName": "示例项目",
        "version": "1.0",
        "busy": True,
    }
    provider = AsyncMock(return_value={"ok": True, "data": [dict(item, private="x")]})
    services.register(
        "maafw.project.v1.list_embedded_sources", provider, owner="updates"
    )

    payload = (await client.post(LIST, json={})).json()
    assert payload["code"] == 200
    assert payload["data"] == [item]
    provider.assert_awaited_once_with({})

    provider.reset_mock()
    provider.return_value = {"ok": True, "data": []}
    assert (await client.post(LIST, json={"scriptId": "source"})).json()["data"] == []
    provider.assert_awaited_once_with({"script_id": "source"})

    services.unregister_owner("updates")
    assert (await client.post(LIST, json={})).json()["data"] == []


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
        (
            IMPORT,
            "maafw.project.v1.reimport",
            {"scriptId": "target", "sourcePath": "/project"},
            {"script_id": "target", "source_path": "/project"},
            "import_failed",
            "重新导入失败：来源目录不存在",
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


async def test_project_detect_projects_fields_and_falls_back_when_provider_stops(
    client, services
):
    body = {"path": "/project"}
    payload = (await client.post(DETECT, json=body)).json()
    assert payload["code"] == 200
    assert payload["data"] is None

    data = {"loadable": True, "name": "示例项目", "version": "1.0", "error": None}
    provider = AsyncMock(return_value={"ok": True, **data, "internal": "private"})
    services.register("maafw.project.v1.detect_path", provider, owner="adapter")
    payload = (await client.post(DETECT, json=body)).json()
    assert payload["code"] == 200
    assert payload["data"] == data
    provider.assert_awaited_once_with(body)

    data = {"loadable": False, "name": None, "version": None, "error": "不能导入"}
    provider.return_value = {"ok": True, **data}
    assert (await client.post(DETECT, json=body)).json()["data"] == data

    provider.return_value = {
        "ok": False,
        "code": "invalid_request",
        "detail": "private",
    }
    response = await client.post(DETECT, json=body)
    assert response.json()["code"] == 400
    assert response.json()["data"] is None
    assert "private" not in response.text

    services.unregister_owner("adapter")
    assert (await client.post(DETECT, json=body)).json()["data"] is None
    assert (await client.post(DETECT, json={"path": ""})).status_code == 422


@pytest.mark.parametrize(
    ("endpoint", "service", "body"),
    [
        (LIST, "list_embedded_sources", {}),
        (REUSE, "clone_embedded", {"scriptId": "target", "sourceScriptId": "source"}),
        (IMPORT, "reimport", {"scriptId": "target", "sourcePath": "/project"}),
        (DETECT, "detect_path", {"path": "/project"}),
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
