"""退出先经宿主收尾，再由原先的 Runtime 关闭协议提交。"""

import asyncio
import json
from queue import SimpleQueue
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
from app.execution_session import ExecutionSessionManager, lifecycle_log
from app.execution_session.errors import SessionCleanupUnconfirmed
from app.models.schema import WSFrontendCloseRequestedData
from app.utils.contracts.power import PowerSignal

_PREPARE = "/internal/execution-session/quit/prepare"
_ABORT = "/internal/execution-session/quit/abort"
_PENDING = "/internal/execution-session/quit/pending"
_CLAIM = "/internal/execution-session/quit/claim"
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
    shutdown._clear_quit_op()


def _client(app, *, host="127.0.0.1"):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=(host, 41000)),
        base_url="http://127.0.0.1:36164",
    )


@pytest.mark.asyncio
async def test_runtime_commit_requires_local_verified_prepare_and_keeps_original_reason(
    quit_system,
    monkeypatch,
):
    s = quit_system
    queue: SimpleQueue[dict] = SimpleQueue()
    monkeypatch.setattr(
        lifecycle_log,
        "_backend_log",
        lambda event, **fields: queue.put(dict(event=event, **fields)),
    )
    assert not {_PREPARE, _PENDING, _CLAIM}.intersection(s.app.openapi()["paths"])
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
        assert (await client.post(_PENDING, json={}, headers=_AUTH)).json() == {
            "pending": False
        }
        assert (await client.post(_CLAIM, json=first_key, headers=_AUTH)).json() == {
            "claimed": False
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
    rows = [await asyncio.to_thread(queue.get, True, 2) for _ in range(9)]
    assert [row["event"] for row in rows] == [
        "quit_prepare_start",
        "quit_work_drained",
        "quit_prepared",
        "quit_preparation_aborted",
        "quit_prepare_start",
        "quit_work_drained",
        "quit_prepared",
        "quit_commit",
        "quit_teardown_ready",
    ]
    assert len({row["trace"] for row in rows[:4]}) == 1
    assert len({row["trace"] for row in rows[4:]}) == 1
    assert rows[0]["trace"] != rows[4]["trace"]
    log = json.dumps(rows)
    for secret in (
        first["instanceId"],
        first["preparationId"],
        second["preparationId"],
        "quit-test",
    ):
        assert secret not in log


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
            for path, data, expected in (
                (
                    "attach",
                    {
                        "attachmentId": "a" * 32,
                        "owner": 1,
                        "bounds": [0, 0, 1, 1],
                        "resolution": "primary",
                    },
                    "session_app_transition",
                ),
                ("control-mode", {"sessionId": 1, "mode": "mas"}, "busy"),
            ):
                denied = await client.post(
                    f"/internal/execution-session/{path}", json=data, headers=_AUTH
                )
                assert denied.json() == {"code": expected}
            legacy = await client.post(
                "/internal/execution-session/attach",
                json={"owner": 1, "bounds": [0, 0, 1, 1], "resolution": "primary"},
                headers=_AUTH,
            )
            assert legacy.status_code == 422
            denied = await client.post(
                "/internal/execution-session/shutdown?logoff=true", headers=_AUTH
            )
            assert not denied.json()["closed"]
        assert (await prepare).json()["prepared"]
    s.teardown.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("extra", "expected_mode"),
    [
        ({}, None),
        ({"logoffSessions": True}, "logoff"),
        ({"keepSessions": True}, "disconnect"),
    ],
)
async def test_prepare_forwards_explicit_logoff_authorization(
    quit_system, monkeypatch, extra, expected_mode
):
    s = quit_system
    shutdown = AsyncMock()
    monkeypatch.setattr(s.sessions, "shutdown", shutdown)
    async with _client(s.app) as client:
        response = await client.post(
            _PREPARE, json={"reason": "normal", **extra}, headers=_AUTH
        )
        assert response.json()["prepared"] is True
        conflict = await client.post(
            _PREPARE,
            json={"reason": "normal", "logoffSessions": True, "keepSessions": True},
            headers=_AUTH,
        )
        assert conflict.status_code == 422
    if expected_mode is None:
        shutdown.assert_awaited_once_with()
    else:
        shutdown.assert_awaited_once_with(mode=expected_mode)


@pytest.mark.asyncio
@pytest.mark.parametrize("environment", ["development", "production"])
async def test_standalone_real_close_only_commits_verified_sessions(
    quit_system, monkeypatch, environment
):
    s = quit_system
    monkeypatch.setenv("AUTO_MAS_ENV", environment)
    monkeypatch.setattr(lifecycle, "is_supervised", lambda: False)
    for reason in ("normal", "restart", "update_restart"):
        assert (await core.Commands.execute("core.close", {"reason": reason}))[
            "code"
        ] == 404
    cleanup = AsyncMock(side_effect=SessionCleanupUnconfirmed("logoff_unconfirmed"))
    monkeypatch.setattr(s.sessions, "shutdown", cleanup)

    async with _client(s.app) as client:
        reply = await client.post(_COMMIT)
        assert reply.status_code == 409
        assert reply.json()["detail"]["reason"] == "session_close_unverified"
        cleanup.assert_awaited_once()
        s.teardown.assert_not_awaited()
        assert s.shutdown.exit_reason is None and not s.server.should_exit
        s.gate.check_accepting()

        cleanup.side_effect = None
        assert (await client.post(_COMMIT)).status_code == 200
        await s.shutdown._exit_task
    s.teardown.assert_awaited_once()
    assert s.shutdown.exit_reason == "normal" and s.server.should_exit


@pytest.mark.asyncio
@pytest.mark.parametrize("boot_stage", ["loading", "ready", "failed"])
async def test_runtime_can_cancel_starting_backend_only_with_empty_close(
    quit_system, monkeypatch, boot_stage
):
    s = quit_system
    s.shutdown.prepare_boot(deferred=True)
    if boot_stage == "ready":
        s.shutdown.mark_boot_ready()
    elif boot_stage == "failed":
        s.shutdown.mark_boot_failed(error="boom")

    async with _client(s.app) as client, _client(s.app, host="192.0.2.1") as remote:
        assert (await remote.post(_COMMIT)).status_code == 403
        for content in (b'{"reason":"normal"}', b"null"):
            denied = await client.post(
                _COMMIT, content=content, headers={"Content-Type": "application/json"}
            )
            assert denied.status_code == 409
            assert denied.json()["detail"]["reason"] == "quit_not_prepared"

        assert (await client.post(_COMMIT)).status_code == 200
        assert s.shutdown.phase == "closing"
        assert not s.gate.accepting
        await s.shutdown._exit_task
    s.teardown.assert_awaited_once()
    assert s.shutdown.exit_reason == "normal"
    assert s.shutdown.phase == "stopped" and s.server.should_exit


@pytest.mark.asyncio
async def test_activation_closes_runtime_startup_exception(quit_system):
    s = quit_system
    s.shutdown.prepare_boot(deferred=True)
    s.shutdown.mark_boot_ready()
    async with _client(s.app) as client:
        assert (await client.post("/api/core/startup/activate")).status_code == 200
        assert s.shutdown.phase == "running"
        denied = await client.post(_COMMIT)
        assert denied.status_code == 409
        assert denied.json()["detail"]["reason"] == "quit_not_prepared"
    s.teardown.assert_not_awaited()
    assert s.shutdown.exit_reason is None and not s.server.should_exit


@pytest.mark.asyncio
@pytest.mark.parametrize("signal", [PowerSignal.SHUTDOWN, PowerSignal.SHUTDOWN_FORCE])
async def test_system_power_runs_only_after_verified_session_cleanup(
    quit_system, monkeypatch, signal
):
    from app.core import power as power_module

    s = quit_system
    execute = AsyncMock()
    close_devices = AsyncMock()
    monkeypatch.setattr(
        power_module,
        "power",
        SimpleNamespace(
            supported_actions={signal},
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
        await core.Power.set_power(signal)
    assert failed.value.reason == "session_close_unverified"
    execute.assert_not_awaited()
    close_devices.assert_not_awaited()
    s.teardown.assert_not_awaited()
    s.gate.check_accepting()

    order = []

    async def cleaned():
        order.append("verified sessions")

    async def close_emulators():
        order.append("closed devices")

    async def issue(command):
        order.append(command)

    s.sessions.shutdown.side_effect = cleaned
    close_devices.side_effect = close_emulators
    execute.side_effect = issue
    await core.Power.set_power(signal)
    await asyncio.sleep(0)  # 展示通知独立于主进程交接。
    if signal == PowerSignal.SHUTDOWN_FORCE:
        assert order == ["verified sessions", signal]
        close_devices.assert_not_awaited()
    else:
        assert order == ["verified sessions", "closed devices", signal]
        close_devices.assert_awaited_once_with()
    s.send.assert_awaited_once_with(
        id=protocol.ID_MAIN,
        type=protocol.FRONTEND_CLOSE_REQUESTED,
        data=WSFrontendCloseRequestedData(),
    )
    assert not s.server.should_exit


@pytest.mark.asyncio
@pytest.mark.parametrize("renderer_connected", [False, True])
@pytest.mark.parametrize(
    "signal,reason,notification",
    [
        (PowerSignal.KILL_SELF, "normal", protocol.FRONTEND_CLOSE_REQUESTED),
        (PowerSignal.RESTART_SELF, "restart", protocol.FRONTEND_RESTART_REQUESTED),
    ],
)
async def test_countdown_initiated_quit_does_not_cancel_itself_or_stop_http(
    quit_system, signal, reason, notification, renderer_connected
):
    s = quit_system
    s.send.return_value = renderer_connected
    core.Power.signal, core.Power.delay = signal, 0
    assert await core.Power.start_power_task()
    task = core.Power.power_task
    assert task is not None
    await asyncio.wait_for(task, 3)
    assert [row.kwargs["type"] for row in s.send.await_args_list][-1] == notification
    assert not s.server.should_exit and s.shutdown.exit_reason is None
    s.teardown.assert_not_awaited()
    async with _client(s.app) as client, _client(s.app, host="192.0.2.1") as remote:
        assert (await client.post(_PENDING, json={})).status_code == 403
        assert (await remote.post(_PENDING, json={}, headers=_AUTH)).status_code == 403
        intent = (await client.post(_PENDING, json={}, headers=_AUTH)).json()
        assert intent.pop("pending") and intent["reason"] == reason
        assert intent["instanceId"] == s.gate.instance_id
        assert (
            await client.post(_PREPARE, json={"reason": reason}, headers=_AUTH)
        ).json() == {
            "prepared": False,
            "code": "quit_conflict",
        }
        unclaimed = await client.post(_COMMIT)
        assert unclaimed.status_code == 409
        assert unclaimed.json()["detail"]["reason"] == "quit_not_claimed"
        assert (await client.post(_CLAIM, json=intent)).status_code == 403
        for key in ("instanceId", "preparationId"):
            assert (
                await client.post(_CLAIM, json=intent | {key: "stale"}, headers=_AUTH)
            ).json() == {"claimed": False}
        before = s.shutdown._handoff_deadline
        assert (await client.post(_CLAIM, json=intent, headers=_AUTH)).json() == {
            "claimed": True
        }
        claimed = s.shutdown._handoff_deadline
        assert before is not claimed and before.cancelled()
        assert (await client.post(_CLAIM, json=intent, headers=_AUTH)).json() == {
            "claimed": True
        }
        assert s.shutdown._handoff_deadline is claimed
        assert (await client.post(_COMMIT)).status_code == 200
        await s.shutdown._exit_task
        assert (await client.post(_CLAIM, json=intent, headers=_AUTH)).json() == {
            "claimed": False
        }
    assert s.shutdown.exit_reason == reason and s.server.should_exit


@pytest.mark.asyncio
@pytest.mark.parametrize("expire", [False, True])
async def test_aborted_or_expired_owner_claim_cannot_be_replayed(quit_system, expire):
    s = quit_system
    s.send.return_value = False  # 无渲染端，主进程仍能独立领取。
    await core.Power.set_power(PowerSignal.KILL_SELF)
    async with _client(s.app) as client:
        intent = (await client.post(_PENDING, json={}, headers=_AUTH)).json()
        assert intent.pop("pending")
        assert (await client.post(_CLAIM, json=intent, headers=_AUTH)).json() == {
            "claimed": True
        }
        if expire:
            assert s.shutdown._quit_op is not None
            # 跨过截止时间，不依赖 CI 墙钟的调度精度。
            s.shutdown._arm_deadline(s.shutdown._quit_op, -1)
        else:
            assert (await client.post(_ABORT, json=intent, headers=_AUTH)).json() == {
                "aborted": True
            }
        assert (await client.post(_PENDING, json={}, headers=_AUTH)).json() == {
            "pending": False
        }
        assert (await client.post(_CLAIM, json=intent, headers=_AUTH)).json() == {
            "claimed": False
        }
        stale = await client.post(_COMMIT)
        assert stale.status_code == 409
        assert not s.server.should_exit and s.shutdown.exit_reason is None
        s.gate.check_accepting()

        # 同一后端随后开启的新一轮，旧 id 无法领取或撤销。
        await core.Power.set_power(PowerSignal.KILL_SELF)
        fresh = (await client.post(_PENDING, json={}, headers=_AUTH)).json()
        assert fresh["pending"] and fresh["preparationId"] != intent["preparationId"]
        assert (await client.post(_CLAIM, json=intent, headers=_AUTH)).json() == {
            "claimed": False
        }
        assert (await client.post(_ABORT, json=intent, headers=_AUTH)).json() == {
            "aborted": False
        }
        assert (await client.post(_PENDING, json={}, headers=_AUTH)).json() == fresh
    s.teardown.assert_not_awaited()


@pytest.mark.asyncio
async def test_owner_can_commit_while_renderer_notification_is_stalled(quit_system):
    s = quit_system
    notifying, blocked = asyncio.Event(), asyncio.Event()

    async def publisher(*, type, **kwargs):
        if type == protocol.FRONTEND_CLOSE_REQUESTED:
            notifying.set()
            await blocked.wait()
        return True

    s.send.side_effect = publisher
    async with asyncio.timeout(3), _client(s.app) as client:
        await core.Power.set_power(PowerSignal.KILL_SELF)
        await notifying.wait()
        intent = (await client.post(_PENDING, json={}, headers=_AUTH)).json()
        assert intent.pop("pending")
        assert (await client.post(_CLAIM, json=intent, headers=_AUTH)).json() == {
            "claimed": True
        }
        assert (await client.post(_COMMIT)).status_code == 200
        await s.shutdown._exit_task
    assert not blocked.is_set() and s.server.should_exit
