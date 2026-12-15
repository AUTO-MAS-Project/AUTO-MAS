"""退出先经宿主收尾，再由原先的 Runtime 关闭协议提交。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI

from app import core, execution_session
from app.api import core as core_api
from app.api import desktop_session
from app.config import config_manager
from app.core import lifecycle, local_control_auth
from app.core.change_drain import ChangeConflict, TaskAdmissionClosed, _ChangeGate
from app.core.ws import protocol
from app.execution_session import ExecutionSessionManager
from app.execution_session.errors import SessionCleanupUnconfirmed
from app.models.schema import WSFrontendCloseRequestedData
from app.utils.contracts.power import PowerSignal

_PREPARE = "/internal/execution-session/quit/prepare"
_ABORT = "/internal/execution-session/quit/abort"
_COMMIT = "/api/core/close"
_AUTH = {local_control_auth.CONTROL_HEADER: "quit-test"}


@pytest.fixture
def quit_system(monkeypatch):
    gate = _ChangeGate()
    shutdown = lifecycle._ShutdownCoordinator()
    exit_server = SimpleNamespace(should_exit=False)
    send = AsyncMock(return_value=True)
    teardown = AsyncMock()
    shutdown.set_teardown(teardown)
    for module in (core, core_api, desktop_session, lifecycle):
        monkeypatch.setattr(module, "ChangeGate", gate)
    monkeypatch.setattr(core, "ShutdownCoordinator", shutdown)
    monkeypatch.setattr(core_api, "ShutdownCoordinator", shutdown)
    monkeypatch.setattr(lifecycle, "is_supervised", lambda: True)
    monkeypatch.setattr(local_control_auth, "_control_token", "quit-test")
    monkeypatch.setattr(config_manager, "_change_pending", False)
    monkeypatch.setattr(core.Config, "server", exit_server)
    monkeypatch.setattr(core.Publisher, "send", send)
    monkeypatch.setattr(core.Power, "power_task", None)
    monkeypatch.setattr(core.Power, "signal", PowerSignal.NO_ACTION)
    monkeypatch.setattr(core.Power, "delay", 60)
    # 空的会话注册表验证非 Windows/无分身的真实路径，不触及 Windows 会话 API。
    sessions = ExecutionSessionManager()
    monkeypatch.setattr(execution_session, "sessions", sessions)
    monkeypatch.setattr(execution_session.child_provider, "cancel_prompt", Mock())
    app = FastAPI()
    app.include_router(core_api.router)
    desktop_session.install_control(app, include_preview=True)
    yield SimpleNamespace(
        gate=gate,
        shutdown=shutdown,
        server=exit_server,
        send=send,
        teardown=teardown,
        sessions=sessions,
        app=app,
    )
    shutdown._clear_prepared()


def _client(app, *, host="127.0.0.1"):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=(host, 41000)),
        base_url="http://127.0.0.1:36164",
    )


@pytest.mark.asyncio
async def test_runtime_commit_requires_local_verified_prepare_and_keeps_original_reason(
    quit_system,
):
    s = quit_system
    assert _PREPARE not in s.app.openapi()["paths"]
    async with _client(s.app) as client, _client(s.app, host="192.0.2.1") as remote:
        assert (
            await client.post(_PREPARE, json={"reason": "restart"})
        ).status_code == 403
        result = await client.post(_COMMIT)
        assert result.status_code == 409
        assert result.json()["detail"]["reason"] == "quit_not_prepared"

        first = (
            await client.post(_PREPARE, json={"reason": "restart"}, headers=_AUTH)
        ).json()
        assert first["prepared"] and first["instanceId"] == s.gate.instance_id
        assert not s.sessions.active and not s.server.should_exit
        assert (
            first
            == (
                await client.post(_PREPARE, json={"reason": "restart"}, headers=_AUTH)
            ).json()
        )
        assert (await remote.post(_COMMIT)).status_code == 403
        with pytest.raises(TaskAdmissionClosed):
            s.gate.check_accepting()

        first_key = {
            "reason": "restart",
            "instanceId": first["instanceId"],
            "preparationId": first["preparationId"],
        }
        assert (await client.post(_ABORT, json=first_key, headers=_AUTH)).json() == {
            "aborted": True
        }
        s.gate.check_accepting()
        second = (
            await client.post(_PREPARE, json={"reason": "restart"}, headers=_AUTH)
        ).json()
        assert second["preparationId"] != first["preparationId"]
        assert (await client.post(_ABORT, json=first_key, headers=_AUTH)).json() == {
            "aborted": False
        }
        # Runtime 原有的 /close 没有 reason 或自定义凭据。
        assert (await client.post(_COMMIT)).status_code == 200
        await s.shutdown._exit_task

    s.teardown.assert_awaited_once()
    assert s.shutdown.exit_reason == "restart" and s.server.should_exit


@pytest.mark.asyncio
async def test_quit_waits_for_existing_desktop_operation_and_blocks_new_mutations(
    quit_system,
):
    s = quit_system
    async with _client(s.app) as client, asyncio.timeout(4):
        async with s.gate.session_operation():
            prepare = asyncio.create_task(
                client.post(_PREPARE, json={"reason": "normal"}, headers=_AUTH)
            )
            while s.gate.accepting:
                await asyncio.sleep(0)
            assert not prepare.done() and s.shutdown.exit_reason is None
            for path, data in (
                (
                    "attach",
                    {"owner": 1, "bounds": [0, 0, 1, 1], "resolution": "primary"},
                ),
                ("control-mode", {"sessionId": 1, "mode": "mas"}),
            ):
                denied = await client.post(
                    f"/internal/execution-session/{path}", json=data, headers=_AUTH
                )
                assert denied.json() == {"code": "busy"}
            denied = await client.post(
                "/internal/execution-session/shutdown?logoff=true", headers=_AUTH
            )
            assert not denied.json()["closed"]
        assert (await prepare).json()["prepared"]
    s.teardown.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["http", "ws"])
async def test_standalone_real_close_only_commits_verified_sessions(
    quit_system,
    monkeypatch,
    transport,
):
    s = quit_system
    monkeypatch.setattr(lifecycle, "is_supervised", lambda: False)
    monkeypatch.setattr(core_api, "should_preserve_backend", lambda: False)
    cleanup = AsyncMock(side_effect=SessionCleanupUnconfirmed("logoff_unconfirmed"))
    monkeypatch.setattr(s.sessions, "shutdown", cleanup)

    async with _client(s.app) as client:
        if transport == "http":
            reply = await client.post(_COMMIT)
            assert reply.status_code == 409
            assert reply.json()["detail"]["reason"] == "session_close_unverified"
        else:
            reply = await core.Commands.execute("core.close")
            assert not reply["success"] and reply["code"] == 409
            assert "未能确认桌面分身完成收尾" in reply["message"]
        cleanup.assert_awaited_once()
        s.teardown.assert_not_awaited()
        assert s.shutdown.exit_reason is None and not s.server.should_exit
        s.gate.check_accepting()

        cleanup.side_effect = None
        response = await client.post(_COMMIT) if transport == "http" else None
        if response is not None:
            assert response.status_code == 200
        else:
            assert (await core.Commands.execute("core.close"))["success"]
        await s.shutdown._exit_task
    s.teardown.assert_awaited_once()
    assert s.shutdown.exit_reason == "normal" and s.server.should_exit


@pytest.mark.asyncio
async def test_unsupervised_development_close_keeps_backend_and_skips_preflight(
    quit_system,
    monkeypatch,
):
    s = quit_system
    monkeypatch.setattr(lifecycle, "is_supervised", lambda: False)
    monkeypatch.setattr(core_api, "should_preserve_backend", lambda: True)
    cleanup = AsyncMock()
    monkeypatch.setattr(s.sessions, "shutdown", cleanup)
    result = await core.Commands.execute("core.close")
    assert result["success"]
    await s.shutdown._exit_task
    cleanup.assert_not_awaited()
    s.teardown.assert_not_awaited()
    assert s.shutdown.exit_reason is None and not s.server.should_exit
    s.gate.check_accepting()


@pytest.mark.asyncio
async def test_system_power_is_not_sent_if_session_cleanup_cannot_be_verified(
    quit_system, monkeypatch
):
    from app.core import power as power_module

    s = quit_system
    execute = AsyncMock()
    close_devices = AsyncMock()
    monkeypatch.setattr(
        power_module,
        "power",
        SimpleNamespace(
            supported_actions={PowerSignal.SHUTDOWN},
            execute=execute,
        ),
    )
    monkeypatch.setattr(core.GameManager, "close_devices", close_devices)
    monkeypatch.setattr(
        s.sessions,
        "shutdown",
        AsyncMock(side_effect=SessionCleanupUnconfirmed("unverified")),
    )

    with pytest.raises(ChangeConflict) as failed:
        await core.Power.set_power(PowerSignal.SHUTDOWN)
    assert failed.value.reason == "session_close_unverified"
    execute.assert_not_awaited()
    close_devices.assert_not_awaited()
    s.teardown.assert_not_awaited()
    s.gate.check_accepting()

    order = []

    async def cleaned():
        order.append("verified sessions")

    async def issue(command):
        order.append(command)

    s.sessions.shutdown.side_effect = cleaned
    execute.side_effect = issue
    await core.Power.set_power(PowerSignal.SHUTDOWN)
    assert order == ["verified sessions", PowerSignal.SHUTDOWN]
    s.send.assert_awaited_once_with(
        id=protocol.ID_MAIN,
        type=protocol.FRONTEND_CLOSE_REQUESTED,
        data=WSFrontendCloseRequestedData(),
    )
    assert not s.server.should_exit


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "signal,reason,notification",
    [
        (PowerSignal.KILL_SELF, "normal", protocol.FRONTEND_CLOSE_REQUESTED),
        (PowerSignal.RESTART_SELF, "restart", protocol.FRONTEND_RESTART_REQUESTED),
    ],
)
async def test_countdown_initiated_quit_does_not_cancel_itself_or_stop_http(
    quit_system, signal, reason, notification
):
    s = quit_system
    core.Power.signal, core.Power.delay = signal, 0
    assert await core.Power.start_power_task()
    task = core.Power.power_task
    assert task is not None
    await asyncio.wait_for(task, 3)
    assert [row.kwargs["type"] for row in s.send.await_args_list][-1] == notification
    assert not s.server.should_exit and s.shutdown.exit_reason is None
    s.teardown.assert_not_awaited()
    async with _client(s.app) as client:
        assert (
            await client.post(_PREPARE, json={"reason": reason}, headers=_AUTH)
        ).json()["prepared"]
        assert (await client.post(_COMMIT)).status_code == 200
        await s.shutdown._exit_task
    assert s.shutdown.exit_reason == reason and s.server.should_exit
