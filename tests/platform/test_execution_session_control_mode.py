"""An open read-only preview and the right to keep a session are independent."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from app.execution_session import ExecutionSessionManager, ExecutionSessionSpec
from app.execution_session.child_session.provider import ChildSessionProvider
from app.execution_session.errors import SessionCleanupUnconfirmed, SessionUnavailable
from app.execution_session.types import (
    CloseResult,
    EnvironmentProbeResult,
    ReadySession,
)

CHILD = ExecutionSessionSpec(kind="child_session")
READY = ReadySession(CHILD, 7, "sid", 9)


@asynccontextmanager
async def _operation():
    yield


def session_manager(*, adopted=False):
    provider = ChildSessionProvider()
    provider.probe_environment = lambda: EnvironmentProbeResult(True)
    provider.ensure_ready = AsyncMock(return_value=replace(READY, adopted=adopted))
    provider.preview_command = AsyncMock()
    provider.request_close = AsyncMock(return_value=CloseResult(True))
    manager = ExecutionSessionManager()
    manager.register(provider)
    return manager, provider


@pytest.mark.asyncio
async def test_owned_child_transport_eof_never_authorizes_logoff(monkeypatch):
    from app import execution_session

    manager, provider = session_manager()
    monkeypatch.setattr(execution_session, "sessions", manager)
    release = manager.reserve_work([CHILD])
    try:
        async with await manager.acquire_session_lease(CHILD, task_name="A") as task:
            manager.preview(CHILD, True)
            provider.session = task.session
            stream = asyncio.StreamReader()
            stream.feed_eof()
            await provider._read(stream)
            assert manager.in_use(CHILD) and manager.control_mode(CHILD) == "mas"
            provider.request_close.assert_not_awaited()
            with pytest.raises(SessionUnavailable):
                await manager.acquire_session_lease(CHILD)
        await manager.settle_idle()
        provider.request_close.assert_awaited_once_with(
            task.session, mode="disconnect", force=True
        )
        assert not manager.active and manager.has_work(CHILD)
    finally:
        release()


@pytest.mark.asyncio
@pytest.mark.parametrize("ack_lost", [False, True])
async def test_task_session_switched_manual_remains_manual_after_detach(ack_lost):
    manager, provider = session_manager()
    async with await manager.acquire_session_lease(CHILD, preview=True, for_task=True):
        manager.preview(CHILD, True)
    provider.ensure_ready.assert_awaited_once()
    assert provider.ensure_ready.call_args.kwargs["control_mode"] == "mas"
    assert manager.control_mode(CHILD) == "mas"
    if ack_lost:
        # The viewer could already have unlocked input, so retain user applications.
        provider.preview_command.side_effect = SessionUnavailable("ack_lost")
        with pytest.raises(SessionUnavailable, match="ack_lost"):
            await manager.set_control_mode(CHILD, "manual")
    else:
        await manager.set_control_mode(CHILD, "manual")
    assert manager.control_mode(CHILD) == "manual"
    assert manager._slots[CHILD].origin == "task_created"
    manager.preview(CHILD, False)
    await manager.settle_idle()
    provider.request_close.assert_not_awaited()
    await manager.shutdown()
    provider.request_close.assert_awaited_once_with(
        READY, mode="disconnect", force=True
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("adopted", [False, True])
async def test_explicit_mas_schedules_forced_logoff_even_with_preview(adopted):
    manager, provider = session_manager(adopted=adopted)
    async with await manager.acquire_session_lease(CHILD, preview=not adopted):
        manager.preview(CHILD, True)
    assert provider.ensure_ready.call_args.kwargs["control_mode"] == (
        "mas" if adopted else "manual"
    )
    assert manager.control_mode(CHILD) == "manual"
    loop = asyncio.get_running_loop()
    before = loop.time()
    await manager.set_control_mode(CHILD, "mas")
    after = loop.time()
    provider.preview_command.assert_awaited_once_with("control_mode", controlMode="mas")
    assert manager._slots[CHILD].origin == ("adopted" if adopted else "manual_opened")
    timer = manager._slots[CHILD].idle
    assert timer is not None and before + 60 <= timer.when() <= after + 60
    await manager.settle_idle()
    assert manager._slots[CHILD].idle is timer
    provider.request_close.assert_not_awaited()
    provider.request_close.return_value = CloseResult(False, "logoff_unconfirmed")
    # 不等待墙钟，直接推进已核对到期时间的计时器回调。
    manager._expire(CHILD, manager._slots[CHILD])
    with pytest.raises(SessionCleanupUnconfirmed, match="logoff_unconfirmed"):
        await manager.settle_idle()
    expected = replace(READY, adopted=adopted)
    provider.request_close.assert_awaited_once_with(expected, mode="logoff", force=True)
    assert manager.active

    # 未确认的原登录未被移除，退出必须重试核对，不能假装成功。
    provider.request_close.return_value = CloseResult(True)
    await manager.shutdown()
    provider.request_close.assert_awaited_with(expected, mode="logoff", force=True)
    assert not manager.active


@pytest.mark.asyncio
async def test_mas_shutdown_uses_current_mode_not_original_adoption():
    manager, provider = session_manager(adopted=True)
    async with await manager.acquire_session_lease(CHILD):
        pass
    await manager.set_control_mode(CHILD, "mas")
    await manager.shutdown()
    provider.request_close.assert_awaited_once_with(
        replace(READY, adopted=True), mode="logoff", force=True
    )


@pytest.mark.asyncio
async def test_control_route_requires_local_auth_and_current_session(monkeypatch):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from app.api import desktop_session

    manager, provider = session_manager()
    async with await manager.acquire_session_lease(CHILD, preview=True) as lease:
        provider.session = lease.session

    monkeypatch.setattr(desktop_session, "sessions", manager)
    monkeypatch.setattr(desktop_session, "provider", provider)
    monkeypatch.setattr(desktop_session, "authenticated", lambda token: token == "test")
    monkeypatch.setattr(desktop_session.ChangeGate, "session_operation", _operation)
    app = FastAPI()
    desktop_session.install_control(app)
    async with AsyncClient(
        transport=ASGITransport(app, client=("127.0.0.1", 0)),
        base_url="http://test",
    ) as client:
        url = "/internal/execution-session/control-mode"
        rejected = await client.post(url, json={"sessionId": 7, "mode": "mas"})
        assert rejected.status_code == 403
        headers = {desktop_session.CONTROL_HEADER: "test"}
        stale = await client.post(
            url, headers=headers, json={"sessionId": 6, "mode": "mas"}
        )
        assert stale.json() == {"code": "session_changed"}
        provider.preview_command.assert_not_awaited()
        accepted = await client.post(
            url, headers=headers, json={"sessionId": 7, "mode": "mas"}
        )
        assert accepted.json() == {
            "sessionId": 7,
            "controlMode": "mas",
            "activeTasks": False,
            "pendingTasks": False,
            "activeTaskNames": [],
        }
        assert "/internal/execution-session/control-mode" not in app.openapi()["paths"]
    await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["window", "manual"])
async def test_logoff_confirmation_cannot_target_busy_or_replacement_session(
    monkeypatch, source
):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from app.api import desktop_session
    from app.core import TaskManager

    manager, provider = session_manager()
    successor = replace(READY, logon_id=READY.logon_id + 1)
    provider.ensure_ready.side_effect = [READY, successor]
    monkeypatch.setattr(provider, "unmanaged", AsyncMock(return_value=()))
    monkeypatch.setattr(desktop_session, "sessions", manager)
    monkeypatch.setattr(desktop_session, "provider", provider)
    monkeypatch.setattr(desktop_session, "authenticated", lambda token: token == "test")
    monkeypatch.setattr(desktop_session.ChangeGate, "session_operation", _operation)
    stop = AsyncMock()
    monkeypatch.setattr(TaskManager, "stop_session", stop)
    app = FastAPI()
    desktop_session.install_control(app)
    headers = {desktop_session.CONTROL_HEADER: "test"}
    async with AsyncClient(
        transport=ASGITransport(app, client=("127.0.0.1", 0)),
        base_url="http://test",
        headers=headers,
    ) as client:
        async with await manager.acquire_session_lease(CHILD, preview=True):
            pass
        risk = "/internal/execution-session/risk"
        close = "/internal/execution-session/shutdown"
        original = (await client.post(risk)).json()["sessionToken"]
        assert original
        assert (await manager.request_close(CHILD, mode="disconnect")).closed
        provider.request_close.reset_mock()
        async with await manager.acquire_session_lease(CHILD, preview=True):
            pass
        current = (await client.post(risk)).json()["sessionToken"]
        assert current and current != original
        for stale in ({}, {"sessionToken": original}):
            response = (
                await client.post(
                    close,
                    params={"logoff": "true", "source": source, **stale},
                )
            ).json()
            assert not response["closed"] and response["reason"] == "session_changed"
        async with await manager.acquire_session_lease(CHILD, task_name="current"):
            busy = (await client.post(risk)).json()
            assert busy["activeTasks"] and busy["activeTaskNames"] == ["current"]
            blocked = (
                await client.post(
                    close,
                    params={
                        "logoff": "true",
                        "source": source,
                        "sessionToken": current,
                    },
                )
            ).json()
            assert not blocked["closed"] and blocked["reason"] == "session_in_use"
            # /shutdown without logoff must never stop the work.
            assert (await client.post(close)).json()["closed"]
        provider.request_close.assert_not_awaited()
        stop.assert_not_awaited()
        accepted = await client.post(
            close,
            params={"logoff": "true", "source": source, "sessionToken": current},
        )
        assert accepted.json()["closed"]
    stop.assert_not_awaited()
    provider.request_close.assert_awaited_once_with(
        successor, mode="logoff", force=True
    )
