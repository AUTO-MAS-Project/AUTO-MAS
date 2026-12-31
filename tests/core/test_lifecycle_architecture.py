"""五态生命周期内核、默认拒绝门禁与防漂移护栏测试。"""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import core, execution_session
from app.api import core as core_api
from app.config import config_manager
from app.core import lifecycle, local_control_auth
from app.core.change_drain import ChangeConflict, TaskAdmissionClosed, _ChangeGate
from app.core.lifecycle import (
    CONTROL_EXACT_PATHS,
    CONTROL_PREFIX_PATHS,
    BackendLifecycle,
    LifecycleGateMiddleware,
)
from app.execution_session import ExecutionSessionManager
from app.utils.contracts.power import PowerSignal


def _build_app(
    monkeypatch: pytest.MonkeyPatch,
    *,
    initial_phase: lifecycle.Phase = "starting",
    supervised: bool = True,
):
    lc = BackendLifecycle(initial_phase=initial_phase)
    gate = _ChangeGate()
    server = SimpleNamespace(should_exit=False)
    send = AsyncMock(return_value=True)
    teardown = AsyncMock()
    lc.set_teardown(teardown)
    sessions = ExecutionSessionManager()

    for module in (core, core_api, lifecycle):
        monkeypatch.setattr(module, "ShutdownCoordinator", lc)
        monkeypatch.setattr(module, "ChangeGate", gate)
    monkeypatch.setattr(lifecycle, "is_supervised", lambda: supervised)
    monkeypatch.setattr(local_control_auth, "_control_token", "arch-test-token")
    monkeypatch.setattr(config_manager, "_change_pending", False)
    monkeypatch.setattr(core.Config, "server", server)
    monkeypatch.setattr(core.Publisher, "send", send)
    monkeypatch.setattr(core.Power, "power_task", None)
    monkeypatch.setattr(core.Power, "signal", PowerSignal.NO_ACTION)
    monkeypatch.setattr(core.Power, "delay", 60)
    monkeypatch.setattr(execution_session, "sessions", sessions)
    monkeypatch.setattr(execution_session.child_provider, "cancel_prompt", Mock())

    app = FastAPI()
    app.add_middleware(LifecycleGateMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(core_api.router)

    @app.post("/api/dispatch/probe")
    async def dispatch_probe():
        gate.check_accepting()
        return {"ok": True}

    @app.get("/api/info/probe")
    async def info_probe():
        return {"ok": True}

    return SimpleNamespace(
        app=app,
        lc=lc,
        gate=gate,
        server=server,
        send=send,
        teardown=teardown,
        sessions=sessions,
    )


def _client(app: FastAPI, headers: dict[str, str] | None = None):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 41234)),
        base_url="http://127.0.0.1:36164",
        headers=headers,
    )


@pytest.mark.asyncio
async def test_starting_ready_locked_blocks_business_routes_with_cors(monkeypatch):
    """业务已加载但尚未 activate 时，数据面一律 503 且保留 CORS 头；控制面正常可达。"""
    s = _build_app(monkeypatch, initial_phase="starting")
    s.lc.prepare_boot(deferred=True)
    s.lc.mark_boot_ready()
    assert s.lc.phase == "starting"
    assert s.lc.boot_ready is True
    assert not s.gate.accepting

    async with _client(s.app) as client:
        origin = {"Origin": "http://localhost:5173"}
        biz = await client.post("/api/dispatch/probe", headers=origin)
        info = await client.get("/api/info/probe", headers=origin)
        assert (
            biz.status_code == 503
            and biz.json()["detail"]["reason"] == "backend_starting"
        )
        assert info.status_code == 503
        assert biz.headers.get("access-control-allow-origin") == "*"

        health = (await client.get("/api/core/health")).json()
        assert health["businessStatus"] == "ready"
        assert health["startupActivation"] == "pending"

        # 激活后唯一一次切到 running，数据面立刻放行
        assert (await client.post("/api/core/startup/activate")).status_code == 200
        assert s.lc.phase == "running"
        assert (await client.post("/api/dispatch/probe")).status_code == 200


@pytest.mark.asyncio
async def test_cancel_startup_stays_closed_while_waiting_inflight(monkeypatch):
    """P2 根治：starting(boot=ready) 取消启动时原子进入 closing，电源/任务准入保持关闭。"""
    s = _build_app(monkeypatch, initial_phase="starting")
    s.lc.prepare_boot(deferred=True)
    s.lc.mark_boot_ready()

    async with _client(s.app) as client:
        resp = await client.post("/api/core/close")
        assert resp.status_code == 200
        assert s.lc.phase == "closing"
        assert not s.gate.accepting
        assert s.sessions._quitting is True
        with pytest.raises(TaskAdmissionClosed):
            s.gate.check_accepting()
        assert (await client.post("/api/dispatch/probe")).status_code == 409
        assert (await client.post("/api/core/startup/activate")).status_code == 409
        await s.lc._exit_task
    assert s.lc.phase == "stopped"
    s.teardown.assert_awaited_once()
    assert s.server.should_exit


@pytest.mark.asyncio
async def test_duplicate_prepare_update_exit_rejected_and_expired_reprepares(
    monkeypatch,
):
    """P3 根治：有效期内重复 prepare-update-exit 拒 409；过期后保留封口并可重新预检。"""
    s = _build_app(monkeypatch, initial_phase="running")
    auth = {local_control_auth.CONTROL_HEADER: "arch-test-token"}
    seal = s.gate.begin("operation:upgrade", "wait")
    assert s.lc.phase == "draining"

    async with _client(s.app, headers=auth) as client:
        first = await client.post(
            "/api/core/change-drain/prepare-update-exit",
            json={"leaseId": seal.lease_id},
        )
        assert first.status_code == 200
        assert s.lc.quit_op is not None and s.lc.quit_op.status == "prepared"

        # 有效期内重复申请必须明确拒绝 409 exit_pending，不复用旧回执骗 caller 200
        dup = await client.post(
            "/api/core/change-drain/prepare-update-exit",
            json={"leaseId": seal.lease_id},
        )
        assert dup.status_code == 409
        assert dup.json()["detail"]["reason"] == "exit_pending"

        # 模拟 120s 过期但 call_later 回调尚未执行：只撤退出回执，保留变更封口
        s.lc._arm_deadline(s.lc._quit_op, -1)
        late_close = await client.post("/api/core/close")
        assert late_close.status_code == 409
        assert late_close.json()["detail"]["reason"] == "quit_not_prepared"
        assert s.lc.phase == "draining" and s.gate.active == seal

        # 过期后可重新预检并获得全新 120s 回执
        second = await client.post(
            "/api/core/change-drain/prepare-update-exit",
            json={"leaseId": seal.lease_id},
        )
        assert second.status_code == 200
        assert s.lc.quit_op is not None and s.lc.quit_op.status == "prepared"
        assert (await client.post("/api/core/close")).status_code == 200
        await s.lc._exit_task
    assert s.lc.phase == "stopped" and s.lc.exit_reason == "update_restart"
    s.teardown.assert_awaited_once()


@pytest.mark.asyncio
async def test_signal_during_preparing_cancels_preflight_without_reopening_sessions(
    monkeypatch,
):
    """预检途中收到系统信号：不可逆切 closing，被取消的预检不得反过来调用 sessions.abort_quit()。"""
    s = _build_app(monkeypatch, initial_phase="running")
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow_shutdown():
        entered.set()
        await release.wait()

    monkeypatch.setattr(s.sessions, "shutdown", slow_shutdown)
    abort_spy = Mock(wraps=s.sessions.abort_quit)
    monkeypatch.setattr(s.sessions, "abort_quit", abort_spy)

    prepare_task = asyncio.create_task(s.lc.prepare("normal"))
    await asyncio.wait_for(entered.wait(), 2)
    assert s.lc.phase == "draining"
    assert s.lc.quit_op is not None and s.lc.quit_op.status == "preparing"

    await s.lc.run_teardown()
    release.set()
    with pytest.raises((asyncio.CancelledError, ChangeConflict)):
        await prepare_task

    assert s.lc.phase == "stopped"
    abort_spy.assert_not_called()
    s.teardown.assert_awaited_once()


@pytest.mark.asyncio
async def test_failed_teardown_stays_closing_and_retries(monkeypatch):
    """teardown 失败时停留在 closing，不退回 running，允许按原原因重试。"""
    s = _build_app(monkeypatch, initial_phase="running", supervised=False)
    s.teardown.side_effect = [OSError("disk busy"), None]

    receipt = await s.lc.prepare("restart")
    assert s.lc.commit(receipt)
    with pytest.raises(OSError, match="disk busy"):
        await s.lc._exit_task
    assert s.lc.phase == "closing"
    assert s.lc.exit_reason == "restart"
    assert not s.gate.accepting

    async with _client(s.app) as client:
        assert (await client.post("/api/dispatch/probe")).status_code == 409
        assert (await client.post("/api/core/close")).status_code == 200
        await s.lc._exit_task

    assert s.lc.phase == "stopped" and s.server.should_exit
    assert s.teardown.await_count == 2


@pytest.mark.asyncio
async def test_prepare_drains_inflight_http_request(monkeypatch):
    """排空期等待已进入数据面的在途 HTTP 请求完成后才继续关会话。"""
    s = _build_app(monkeypatch, initial_phase="running")
    entered, release = asyncio.Event(), asyncio.Event()
    order: list[str] = []

    @s.app.post("/api/slow")
    async def slow():
        entered.set()
        await release.wait()
        order.append("http_done")
        return {"ok": True}

    async def shutdown_sessions():
        order.append("sessions_shutdown")

    monkeypatch.setattr(s.sessions, "shutdown", shutdown_sessions)

    async with _client(s.app) as client:
        req = asyncio.create_task(client.post("/api/slow"))
        await asyncio.wait_for(entered.wait(), 2)
        assert s.lc.inflight_http == 1

        prep = asyncio.create_task(s.lc.prepare("normal"))
        await asyncio.sleep(0.05)
        assert not prep.done()
        assert order == []

        release.set()
        assert (await req).status_code == 200
        await prep

    assert order == ["http_done", "sessions_shutdown"]
    assert s.lc.inflight_http == 0


def test_anti_drift_guardrail_no_legacy_startup_or_background_status():
    """防漂移护栏：main.py 与 app/api/ 不再散写旧双轨状态，控制面路径保持显式集合。"""
    root = Path(__file__).resolve().parents[2]
    assert not (root / "app" / "core" / "startup.py").exists()
    assert all(
        p.startswith("/api/core/") or p.startswith("/internal/") or p == "/openapi.json"
        for p in CONTROL_EXACT_PATHS
    )
    assert CONTROL_PREFIX_PATHS == ("/api/core/change-drain",)

    targets = [root / "main.py", *(root / "app" / "api").glob("*.py")]
    for path in targets:
        text = path.read_text(encoding="utf-8")
        assert "app.state.background_status" not in text, path
        assert "websocket.app.state" not in text or "background_status" not in text, (
            path
        )
        assert "from app.core.startup" not in text, path
        assert "X-Mas-Change-Lease" not in text, path
