import httpx
import pytest
from fastapi import FastAPI

import app.api.core as core_api
from app.core.startup import StartupActivation


@pytest.fixture(autouse=True)
def startup(monkeypatch: pytest.MonkeyPatch) -> StartupActivation:
    activation = StartupActivation(deferred=False)
    monkeypatch.setattr(core_api, "Startup", activation)
    return activation


@pytest.mark.asyncio
async def test_runtime_activation_is_idempotent_and_not_an_mcp_tool(
    startup: StartupActivation,
) -> None:
    app = FastAPI()
    app.include_router(core_api.router)
    app.state.background_status = "starting"
    app.state.background_error = None
    app.state.background_warnings = []
    startup.prepare(deferred=True)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.post("/api/core/startup/activate")).status_code == 409
        health = (await client.get("/api/core/health")).json()
        assert health["backgroundStatus"] == "ready"
        assert health["businessStatus"] == "starting"
        assert health["startupActivation"] == "pending"
        app.state.background_status = "ready"
        for _ in range(2):
            response = await client.post("/api/core/startup/activate")
            assert response.status_code == 200
            assert response.json()["startupActivation"] == "active"
        startup.close()
        assert (await client.post("/api/core/startup/activate")).status_code == 409
    assert "/api/core/startup/activate" not in app.openapi()["paths"]


@pytest.mark.asyncio
async def test_health_reports_structured_business_failure() -> None:
    """失败阶段、错误码、操作编号和有上限的缺包清单随健康响应上报。"""
    import json
    from pathlib import Path

    from app.core.business_readiness import (
        BusinessStartupError,
        MissingPlugin,
        settle_business_failure,
    )

    app = FastAPI()
    app.include_router(core_api.router)
    app.state.background_status = "failed"
    app.state.background_error = "缺少必需插件：maa_adapter"
    app.state.background_warnings = [
        "通知渠道（RuntimeError: " + "中" * 300 + "…）"
    ] * 20
    app.state.business_failure = settle_business_failure(
        BusinessStartupError(
            "plugin_load",
            "缺少必需插件：maa_adapter",
            missing=[
                MissingPlugin(
                    plugin_name="maa_adapter" + "中" * 500,
                    package_name="auto-mas-maa-adapter",
                    required_version=">=0.1.4",
                    installed_version=None,
                    reason="not_installed",
                    source="config",
                    detail="中" * 5_000,
                )
            ]
            * 500,
            code="BUSINESS_REQUIRED_PLUGIN_MISSING",
        ),
        operation_id="01K9T1S000B2C3D4E5F6G7H8J9",
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/api/core/health")
    health = response.json()
    assert len(response.content) < 64 * 1024
    failure = health["businessFailure"]
    assert failure["stage"] == "plugin_load"
    assert failure["code"] == "BUSINESS_REQUIRED_PLUGIN_MISSING"
    assert failure["operationId"] == "01K9T1S000B2C3D4E5F6G7H8J9"
    assert failure["missingPlugins"][0]["packageName"] == "auto-mas-maa-adapter"
    assert failure["missingPlugins"][0]["reason"] == "not_installed"
    assert failure["missingPluginsOmitted"] > 0
    static = json.loads(
        (
            Path(__file__).resolve().parents[2] / "res" / "runtime-capabilities.json"
        ).read_text(encoding="utf-8")
    )
    assert health["capabilities"]["businessReadinessStages"] == 1
    assert static["businessReadinessStages"] == 1


@pytest.mark.asyncio
async def test_health_has_no_business_failure_while_starting() -> None:
    app = FastAPI()
    app.include_router(core_api.router)
    app.state.background_status = "running"
    app.state.background_error = None
    app.state.background_warnings = []
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        health = (await client.get("/api/core/health")).json()
    assert health["businessFailure"] is None
