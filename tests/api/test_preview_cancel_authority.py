"""Losing a for-task preview before dispatch cannot authorize Windows sign-out."""

import asyncio
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.api import desktop_session as api
from app.execution_session.child_session import provider as child_module
from app.execution_session.errors import SessionUnavailable
from app.execution_session.manager import ExecutionSessionManager
from app.execution_session.types import (
    CloseResult,
    EnvironmentProbeResult,
    ReadySession,
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "phase", ["opening", "window_shutdown", "awaiting_view_ack", "opening_failure"]
)
async def test_provisional_preview_cleanup_respects_the_source_of_cancellation(
    monkeypatch, phase
):
    manager = ExecutionSessionManager()
    provider = child_module.ChildSessionProvider()
    manager.register(provider)
    monkeypatch.setattr(api, "provider", provider)
    monkeypatch.setattr(api, "sessions", manager)
    monkeypatch.setattr(
        provider, "probe_environment", lambda: EnvironmentProbeResult(True)
    )
    monkeypatch.setattr(provider, "is_active", lambda: True)
    login = ReadySession(api.CHILD, 11, "test-sid", 77)
    logoff = Mock(return_value=CloseResult(True))
    monkeypatch.setattr(child_module, "logoff_ready_session", logoff)
    waiting, disconnect, delivered, acknowledge = (asyncio.Event() for _ in range(4))
    native = []

    async def connect(target, deadline, mode):
        assert target == api.CHILD and mode == "mas"
        if phase == "opening_failure":
            raise SessionUnavailable("fixture_open_failure")
        if phase in {"opening", "window_shutdown"}:
            waiting.set()
            await acknowledge.wait()
        provider.session = login
        return login

    async def command(action, event, **options):
        native.append((action, options))
        if action == "attach":
            waiting.set()
            await acknowledge.wait()
        return {"event": event, "state": "idle", "applied": True}

    async def receive():
        await disconnect.wait()
        delivered.set()
        return {"type": "http.disconnect"}

    monkeypatch.setattr(provider, "_connect", connect)
    monkeypatch.setattr(provider, "_command", command)
    view = api.View(
        attachmentId=uuid4().hex,
        owner=1,
        bounds=(0, 0, 100, 100),
        resolution="primary",
        forTask=True,
    )
    attaching = asyncio.create_task(api.attach(view, SimpleNamespace(receive=receive)))
    try:
        async with asyncio.timeout(5):
            if phase != "opening_failure":
                await waiting.wait()
                if phase == "window_shutdown":
                    assert provider.session is None
                    assert (
                        await api.shutdown(source="window", attachmentId="2" * 32)
                    ).closed
                    assert (
                        not attaching.done()
                    )  # another window's token has no authority
                    assert (
                        await api.shutdown(
                            source="window", attachmentId=view.attachmentId
                        )
                    ).closed
                    assert attaching.done()
                else:
                    disconnect.set()
                    await delivered.wait()
                if phase == "awaiting_view_ack":
                    acknowledge.set()
            result = await attaching
            while manager.active:
                await asyncio.sleep(0)
        logoff.assert_not_called()
        if phase == "opening_failure":
            # A genuine failed new MAS startup still invokes the native identity-checked rollback.
            assert result["code"] == "fixture_open_failure"
            assert native == [("abort", {"logoff": True})]
        elif phase in {"opening", "window_shutdown"}:
            assert result["code"] == "login_cancelled"
            assert native == [("abort", {"logoff": False})]
        else:
            assert result["code"] == "login_cancelled"
            assert [action for action, _ in native] == ["attach", "detach", "close"]
            assert native[1][1]["attachmentId"] == view.attachmentId
    finally:
        acknowledge.set()
        disconnect.set()
        if not attaching.done():
            attaching.cancel()
        await asyncio.gather(attaching, return_exceptions=True)
        await manager.shutdown()


def test_old_shell_cannot_create_an_untrackable_preview(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    application = FastAPI()
    application.include_router(api.router)
    monkeypatch.setattr(api, "authenticated", lambda token: token == "fixture")
    acquire = Mock(
        side_effect=AssertionError("legacy request must not start Windows login")
    )
    monkeypatch.setattr(api.sessions, "acquire_session_lease", acquire)
    monkeypatch.setattr(api, "provider", SimpleNamespace(session=None))
    with TestClient(application, client=("127.0.0.1", 12345)) as client:
        endpoint = "/internal/execution-session/"
        headers = {api.CONTROL_HEADER: "fixture"}
        body = {"owner": 1, "bounds": [0, 0, 50, 50], "resolution": "primary"}
        for extra in ({}, {"attachmentId": None}, {"attachmentId": "bad"}):
            result = client.post(
                endpoint + "attach", headers=headers, json=body | extra
            )
            assert result.status_code == 422
            assert any(
                "attachmentId" in error["loc"] for error in result.json()["detail"]
            )
        # No pending request can come to life after an old agent sees an idle backend.
        assert client.post(endpoint + "shutdown", headers=headers).json()["closed"]
    acquire.assert_not_called()
