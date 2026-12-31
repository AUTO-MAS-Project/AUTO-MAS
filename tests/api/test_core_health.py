import httpx
import pytest
from fastapi import FastAPI

import app.api.core as core_api
from app.core.lifecycle import BackendLifecycle


@pytest.fixture(autouse=True)
def lifecycle(monkeypatch: pytest.MonkeyPatch) -> BackendLifecycle:
    from app.config import config_manager

    lc = BackendLifecycle(initial_phase="starting")
    monkeypatch.setattr(core_api, "ShutdownCoordinator", lc)
    monkeypatch.setattr(config_manager, "_change_pending", False)
    return lc


@pytest.mark.asyncio
async def test_runtime_activation_is_idempotent_and_hidden_from_openapi(
    lifecycle: BackendLifecycle,
) -> None:
    app = FastAPI()
    app.include_router(core_api.router)
    lifecycle.prepare_boot(deferred=True)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.post("/api/core/startup/activate")).status_code == 409
        health = (await client.get("/api/core/health")).json()
        assert health["backgroundStatus"] == "ready"
        assert health["businessStatus"] == "starting"
        assert health["startupActivation"] == "pending"
        lifecycle.mark_boot_ready()
        assert lifecycle.phase == "starting"
        for _ in range(2):
            response = await client.post("/api/core/startup/activate")
            assert response.status_code == 200
            assert response.json()["startupActivation"] == "active"
            assert lifecycle.phase == "running"
        await lifecycle.run_teardown()
        assert (await client.post("/api/core/startup/activate")).status_code == 409
    assert "/api/core/startup/activate" not in app.openapi()["paths"]


@pytest.mark.asyncio
@pytest.mark.parametrize("deferred", [False, True])
async def test_health_reports_structured_business_failure(
    lifecycle: BackendLifecycle, deferred: bool
) -> None:
    """失败阶段、错误码和有上限的缺包清单随健康响应上报。"""
    import json
    from pathlib import Path

    from app.core.business_readiness import (
        BusinessStartupError,
        MissingPlugin,
        settle_business_failure,
    )

    app = FastAPI()
    app.include_router(core_api.router)
    lifecycle.prepare_boot(deferred=deferred)
    err_message = "缺少必需插件：maa_adapter"
    lifecycle.set_boot_warnings(["通知渠道（RuntimeError: " + "中" * 300 + "…）"] * 20)
    failure = settle_business_failure(
        BusinessStartupError(
            "plugin_load",
            err_message,
            missing=[
                MissingPlugin(
                    plugin_name="maa_adapter" + "中" * 500,
                    package_name="auto-mas-maa-adapter",
                    installed_version=None,
                    reason="not_installed",
                    error_type="ImportError",
                )
            ]
            * 500,
            code="BUSINESS_REQUIRED_PLUGIN_MISSING",
        )
    )
    lifecycle.mark_boot_failed(error=err_message, failure=failure)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/api/core/health")
        assert (await client.post("/api/core/startup/activate")).status_code == 409
    health = response.json()
    assert health["businessStatus"] == "failed"
    if deferred:
        # Runtime 首次探活前插件就已失败时，桌面仍须能取到业务证据，不能放行任务。
        assert health["backgroundStatus"] == "ready"
        assert health["backgroundError"] is None
        assert health["startupActivation"] == "pending"
    else:
        assert health["backgroundStatus"] == "failed"
        assert health["backgroundError"] == err_message
    assert len(response.content) < 64 * 1024
    failure_payload = health["businessFailure"]
    assert failure_payload["stage"] == "plugin_load"
    assert failure_payload["code"] == "BUSINESS_REQUIRED_PLUGIN_MISSING"
    assert set(failure_payload) == {"stage", "code", "message", "missingPackages"}
    assert len(failure_payload["missingPackages"]) == 16
    assert set(failure_payload["missingPackages"][0]) == {
        "packageName",
        "pluginId",
        "installedVersion",
        "reason",
        "errorType",
    }
    assert (
        failure_payload["missingPackages"][0]["packageName"] == "auto-mas-maa-adapter"
    )
    assert failure_payload["missingPackages"][0]["reason"] == "not_installed"
    static = json.loads(
        (
            Path(__file__).resolve().parents[2] / "res" / "runtime-capabilities.json"
        ).read_text(encoding="utf-8")
    )
    assert health["capabilities"]["businessReadinessStages"] == 1
    assert static["businessReadinessStages"] == 1


@pytest.mark.asyncio
async def test_health_has_no_business_failure_while_starting(
    lifecycle: BackendLifecycle,
) -> None:
    app = FastAPI()
    app.include_router(core_api.router)
    lifecycle.prepare_boot(deferred=False)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        health = (await client.get("/api/core/health")).json()
    assert health["businessFailure"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("loaded", "reason"),
    [(False, "load_failed"), (True, "not_enabled")],
    ids=["load", "enable"],
)
async def test_health_never_echoes_plugin_exception_text(
    lifecycle: BackendLifecycle, loaded, reason
) -> None:
    """初始化失败时健康接口仍开放：缺包项只带原因码和异常类型名，不带异常正文。"""
    from types import SimpleNamespace

    from app.core.business_readiness import settle_business_failure
    from app.core.plugin.manager import _PluginManager
    from app.core.plugin.required import (
        RequiredPlugin,
        evaluate_required_plugins,
        missing_plugins_error,
    )
    from app.plugin.types import PluginCodeDrift, PluginState

    secret_path = r"C:\Users\t11-private-user\AppData\maa\config.json"
    secret_value = "sk-T11-FAKE-SECRET-0123456789"
    record = SimpleNamespace(
        info=SimpleNamespace(
            plugin_name="maa_adapter",
            package_name="auto-mas-maa-adapter",
            version="0.1.4",
            enabled=True,
            state=PluginState.FAULT_LOAD if not loaded else PluginState.DISABLED,
            source="installed",
            code_drift=PluginCodeDrift.NORMAL,
        ),
        _plugin_cls=object if loaded else None,
        _project_dir=None,
    )
    manager = SimpleNamespace(startup_errors={})
    error = (ImportError if not loaded else RuntimeError)(
        f"cannot open {secret_path} with token={secret_value}\nsecond line"
    )
    _PluginManager._remember_startup_error(manager, record, error)  # type: ignore[arg-type]
    missing = evaluate_required_plugins(
        [RequiredPlugin("maa_adapter", "auto-mas-maa-adapter", None)],
        [record],
        load_errors=manager.startup_errors,
    )

    app = FastAPI()
    app.include_router(core_api.router)
    lifecycle.prepare_boot(deferred=False)
    lifecycle.mark_boot_failed(
        error=None, failure=settle_business_failure(missing_plugins_error(missing))
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/api/core/health")

    text = response.text
    for leaked in (secret_path, secret_path.replace("\\", "\\\\"), "t11-private-user"):
        assert leaked not in text
    assert secret_value not in text
    assert "second line" not in text
    (item,) = response.json()["businessFailure"]["missingPackages"]
    assert item["reason"] == reason
    assert item["errorType"] == type(error).__name__
    assert "detail" not in item
