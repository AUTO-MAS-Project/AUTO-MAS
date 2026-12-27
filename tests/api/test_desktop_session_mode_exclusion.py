"""Exercise reciprocal mode/diagnostics admission with no OS access."""

import asyncio
from contextlib import asynccontextmanager
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.api import desktop_session as api
from app.core.change_drain import TaskAdmissionClosed
from app.execution_session.child_session import session_identity, unmanaged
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


@pytest.fixture
def child_login(admission, monkeypatch):
    monkeypatch.setattr(api, "_manual_confirmation", None)
    monkeypatch.setattr(api, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(api, "_read_child_state", lambda: (True, 7))
    monkeypatch.setattr(session_identity, "_context", lambda: (1, 7, "owner"))
    login = session_identity._Login(7, "owner", 42, 4)
    monkeypatch.setattr(session_identity, "_read_login", lambda _: login)
    monkeypatch.setattr(session_identity, "_read_session_info", lambda _: None)
    logoff = Mock()
    monkeypatch.setattr(session_identity, "_logoff", logoff)
    return logoff


@pytest.fixture
def simulated_child(child_login, monkeypatch):
    before = unmanaged.ProcessSnapshot(("editor.exe",), frozenset({(12, 42.0)}))
    monkeypatch.setattr(unmanaged, "_programs", lambda _: before)
    return child_login


@pytest.mark.asyncio
async def test_child_switch_and_session_are_independent(
    admission, simulated_child, monkeypatch
):
    assert await api.child_session_state() == {"enabled": True, "session": "unmanaged"}
    with admission.rdp_environment_operation():
        assert (await api.child_session_state())["session"] == "busy"
    monkeypatch.setattr(api.provider, "session", SimpleNamespace(session_id=7))
    monkeypatch.setattr(api.provider, "is_active", lambda: True)
    monkeypatch.setattr(admission, "close_token", lambda _: "managed")
    assert (await api.child_session_state())["session"] == "connected"
    monkeypatch.setattr(api.provider, "session", None)
    monkeypatch.setattr(admission, "close_token", lambda _: None)
    for enabled in (True, False):
        monkeypatch.setattr(
            api, "_read_child_state", lambda enabled=enabled: (enabled, None)
        )
        assert await api.child_session_state() == {
            "enabled": enabled,
            "session": "none",
        }
    simulated_child.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["manual", "disable"])
async def test_only_manual_confirmation_can_close_disconnected_child(
    simulated_child, monkeypatch, source
):
    async def empty():
        return ()

    monkeypatch.setattr(api.provider, "unmanaged", empty)
    assert not (await api.risk())["active"]
    assert not (await api.risk("app"))["active"]
    risk = await api.risk("manual")
    assert risk["active"] and risk["unmanagedProcesses"] == ("editor.exe",)
    token = risk["sessionToken"]
    assert not (await api.shutdown(True, "window", token)).closed
    assert not (await api.shutdown(True, "manual", "invalid")).closed
    simulated_child.assert_not_called()
    assert (await api.shutdown(True, source, token)).closed
    assert not (await api.shutdown(True, source, token)).closed
    simulated_child.assert_called_once_with(7)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changed", ["login", "owner", "parent", "program", "unknown", "busy", "expired"]
)
async def test_unmanaged_confirmation_rechecks_before_logoff(
    changed, admission, simulated_child, monkeypatch
):
    token = (await api.risk("manual"))["sessionToken"]
    if changed == "login":
        login = session_identity._Login(7, "owner", 43, 4)
        monkeypatch.setattr(session_identity, "_read_login", lambda _: login)
    if changed == "owner":
        monkeypatch.setattr(session_identity, "_context", lambda: (1, 7, "other"))
    if changed == "parent":
        monkeypatch.setattr(session_identity, "_context", lambda: (7, 7, "owner"))
    if changed == "program":
        after = unmanaged.ProcessSnapshot(("new.exe",), frozenset({(13, 45.0)}))
        monkeypatch.setattr(unmanaged, "_programs", lambda _: after)
    if changed == "unknown":
        monkeypatch.setattr(
            unmanaged,
            "_programs",
            lambda _: unmanaged.ProcessSnapshot(None, frozenset()),
        )
    if changed == "busy":
        monkeypatch.setattr(admission, "local_mode_busy", lambda: True)
    if changed == "expired":
        monkeypatch.setattr(
            unmanaged, "time", SimpleNamespace(monotonic=lambda: float("inf"))
        )
    assert not (await api.shutdown(True, "manual", token)).closed
    simulated_child.assert_not_called()


@pytest.mark.asyncio
async def test_disable_rejects_work_admitted_after_prompt(admission, monkeypatch):
    monkeypatch.setattr(admission, "has_work", lambda _: True)
    result = await api.shutdown(True, "disable", "managed-confirmation")
    assert not result.closed and result.reason == "session_in_use"


@pytest.mark.asyncio
async def test_manual_risk_preserves_mode_conflict(admission, monkeypatch):
    monkeypatch.setattr(admission, "local_mode", lambda: "local-rdp")
    with pytest.raises(api.HTTPException) as caught:
        await api.risk("manual")
    assert (caught.value.status_code, caught.value.detail) == (
        409,
        "local_session_mode_busy",
    )


@pytest.mark.skipif(api.sys.platform != "win32", reason="使用 Windows 进程清单")
@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["same_name", "reused_pid", "exited"])
async def test_manual_confirmation_compares_process_instances(
    change, child_login, monkeypatch
):
    from app.execution_session.child_session import inventory, worker

    started = {12: 42.0, 13: 44.0}
    monkeypatch.setattr(
        inventory.win32ts,
        "WTSEnumerateProcesses",
        lambda *_: [(7, pid, "Editor.exe", None) for pid in started],
    )
    monkeypatch.setattr(inventory, "supervised_processes", lambda _: set())
    monkeypatch.setattr(worker, "supervised_workers", lambda _: set())
    monkeypatch.setattr(inventory, "process_session", lambda _: 7)
    monkeypatch.setattr(
        inventory.psutil,
        "Process",
        lambda pid: SimpleNamespace(create_time=lambda: started[pid]),
    )

    risk = await api.risk("manual")
    assert risk["unmanagedProcesses"] == ("editor.exe",)
    if change == "same_name":
        started[14] = 46.0
    elif change == "reused_pid":
        started[12] = 46.0
    else:
        del started[12]
    result = await api.shutdown(True, "disable", risk["sessionToken"])
    if change == "exited":
        assert result.closed
        child_login.assert_called_once_with(7)
    else:
        assert not result.closed and result.reason == "session_changed"
        child_login.assert_not_called()
