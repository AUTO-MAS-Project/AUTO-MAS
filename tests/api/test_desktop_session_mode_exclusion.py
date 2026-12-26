"""Exercise reciprocal mode/diagnostics admission with no OS access."""

import asyncio
from contextlib import asynccontextmanager
from threading import Event
from uuid import uuid4

import pytest

from app.api import desktop_session as api
from app.core.change_drain import TaskAdmissionClosed
from app.execution_session.local_user_session.settings import LocalSessionConfig
from app.execution_session.manager import ExecutionSessionManager


@pytest.fixture
def admission(tmp_path, monkeypatch):
    manager = ExecutionSessionManager(
        local_config=LocalSessionConfig(lambda: tmp_path / "local-modes.json")
    )

    @asynccontextmanager
    async def admitted():
        yield

    monkeypatch.setattr(api.ChangeGate, "session_operation", admitted)
    monkeypatch.setattr(api, "sessions", manager)
    monkeypatch.setattr(api, "ChildSessionProvider", object)
    monkeypatch.setattr(api, "_mode_feature_enabled", lambda _: False)
    return manager


def update(*, check_only=False):
    return api.LocalModeUpdate(
        mode="local-rdp", expectedMode="desktop-session", checkOnly=check_only
    )


@pytest.mark.parametrize(
    "operation",
    [
        api.Diagnostics(repairs=["child_enabled"]),
        api.Diagnostics(undoRepair=uuid4()),
    ],
)
@pytest.mark.asyncio
async def test_desktop_write_blocks_switch_until_inspection_finishes(
    admission, monkeypatch, operation
):
    entered, finish = asyncio.Event(), asyncio.Event()
    calls = []

    async def inspect(request, _provider, _path):
        calls.append(request)
        if request is operation:
            entered.set()
            await finish.wait()
        return {"mocked": True}

    monkeypatch.setattr(api, "_inspect", inspect)
    task = asyncio.create_task(api.diagnostics(operation))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        assert await api.set_local_mode(update(check_only=True)) == {
            "code": "local_session_mode_busy"
        }
        assert await api.set_local_mode(update()) == {"code": "local_session_mode_busy"}
        assert admission.local_mode() == "desktop-session"
        assert await api.diagnostics(api.Diagnostics()) == {"mocked": True}
    finally:
        finish.set()
        assert await task == {"mocked": True}

    assert (await api.set_local_mode(update()))["mode"] == "local-rdp"
    assert await api.diagnostics(operation) == {"code": "session_mode_unavailable"}
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_switch_blocks_desktop_write_before_mode_is_persisted(
    admission, monkeypatch
):
    entered, finish = asyncio.Event(), Event()
    loop = asyncio.get_running_loop()
    calls = []

    def probe(_):
        loop.call_soon_threadsafe(entered.set)
        return not finish.wait(5)

    async def inspect(request, _provider, _path):
        calls.append(request)
        return {"mocked": True}

    monkeypatch.setattr(api, "_mode_feature_enabled", probe)
    monkeypatch.setattr(api, "_inspect", inspect)
    task = asyncio.create_task(api.set_local_mode(update()))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        assert admission.local_mode() == "desktop-session"
        assert await api.diagnostics(api.Diagnostics(repairs=["child_enabled"])) == {
            "code": "session_mode_unavailable"
        }
        assert await api.diagnostics(api.Diagnostics(undoRepair=uuid4())) == {
            "code": "session_mode_unavailable"
        }
        assert not calls
        assert await api.diagnostics(api.Diagnostics()) == {"mocked": True}
    finally:
        finish.set()
        assert (await task)["mode"] == "local-rdp"


@pytest.mark.asyncio
async def test_disconnected_diagnostics_keeps_guard_until_cleanup(
    admission, monkeypatch
):
    entered, finish, inspected = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def inspect(_request, _provider, _path):
        entered.set()
        await finish.wait()
        inspected.set()
        return {}

    monkeypatch.setattr(api, "_inspect", inspect)
    task = asyncio.create_task(
        api.diagnostics(api.Diagnostics(repairs=["child_enabled"]))
    )
    try:
        await asyncio.wait_for(entered.wait(), 3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert admission.local_mode_busy()
        assert await api.set_local_mode(update()) == {"code": "local_session_mode_busy"}
    finally:
        finish.set()
        await asyncio.wait_for(inspected.wait(), 3)

    assert (await api.set_local_mode(update()))["mode"] == "local-rdp"


@pytest.mark.asyncio
async def test_app_transition_declines_diagnostic_mutation(admission, monkeypatch):
    @asynccontextmanager
    async def draining():
        raise TaskAdmissionClosed()
        yield

    monkeypatch.setattr(api.ChangeGate, "session_operation", draining)
    assert await api.diagnostics(api.Diagnostics(repairs=["child_enabled"])) == {
        "code": "session_app_transition"
    }
    assert not admission.local_mode_busy()
