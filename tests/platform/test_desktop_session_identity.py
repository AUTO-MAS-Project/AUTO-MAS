"""以合成的 Windows 登录记录验证收尾，不触及真实 Windows 会话。"""

import asyncio
import json
import sys
from dataclasses import replace
from queue import SimpleQueue
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.execution_session import (
    ExecutionSessionManager,
    ExecutionSessionSpec,
    lifecycle_log,
)
from app.execution_session.child_session import session_identity
from app.execution_session.child_session.provider import ChildSessionProvider
from app.execution_session.errors import SessionCleanupUnconfirmed, SessionUnavailable
from app.execution_session.lifecycle_log import lifecycle_scope
from app.execution_session.types import (
    CloseResult,
    EnvironmentProbeResult,
    ReadySession,
)

_TARGET = ExecutionSessionSpec.resolve("child_session")
_READY = ReadySession(_TARGET, 7, "test-owner", 42)
_LOGIN = session_identity._Login(7, "test-owner", 42, 0)


class _WinError(OSError):
    def __init__(self, code: int) -> None:
        super().__init__("mock Win32 error")
        self.winerror = code


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sample,closed",
    [
        (_WinError(7022), True),
        ((7, 43, 0), True),
        ((7, 42, 8), False),
        ((7, 0, 8), False),
        (_WinError(5), False),
    ],
)
async def test_quit_rechecks_original_login_after_idle_logoff_timeout(
    monkeypatch, confirmation_clock, sample, closed
):
    manager = ExecutionSessionManager(recheck_timeout=0)
    provider = ChildSessionProvider()
    monkeypatch.setattr(
        provider, "probe_environment", lambda: EnvironmentProbeResult(True)
    )
    monkeypatch.setattr(provider, "ensure_ready", AsyncMock(return_value=_READY))
    manager.register(provider)
    lease = await manager.acquire_session_lease(_TARGET, for_task=True)
    lease.release()
    monkeypatch.setattr(session_identity, "_context", lambda: (1, 7, "test-owner"))
    monkeypatch.setattr(session_identity, "_read_login", Mock(return_value=_LOGIN))
    monkeypatch.setattr(session_identity, "_query", Mock(return_value=(7, 42, 8)))
    logoff = Mock()
    monkeypatch.setattr(session_identity, "_logoff", logoff)
    with pytest.raises(SessionCleanupUnconfirmed, match="logoff_unconfirmed"):
        await manager.settle_idle()
    assert manager.cleanup_pending(_TARGET)

    # 退出会取消后台复查；原登录已结束时，完整身份查询可能已不可用。
    manager.prepare_quit()
    context = Mock(side_effect=SessionUnavailable("close_unverified"))
    monkeypatch.setattr(session_identity, "_context", context)
    query = Mock()
    if isinstance(sample, OSError):
        query.side_effect = sample
    else:
        query.return_value = sample
    monkeypatch.setattr(session_identity, "_query", query)
    if closed:
        await manager.shutdown()
        assert not manager.active
        context.assert_not_called()
    else:
        with pytest.raises(SessionCleanupUnconfirmed, match="close_unverified"):
            await manager.shutdown()
        assert manager.cleanup_pending(_TARGET)
    logoff.assert_called_once_with(7)


@pytest.mark.asyncio
async def test_idle_logoff_query_failure_still_rechecks_until_login_ends(
    monkeypatch, confirmation_clock
):
    manager = ExecutionSessionManager(recheck_interval=0, recheck_timeout=1)
    provider = ChildSessionProvider()
    monkeypatch.setattr(
        provider, "probe_environment", lambda: EnvironmentProbeResult(True)
    )
    monkeypatch.setattr(provider, "ensure_ready", AsyncMock(return_value=_READY))
    manager.register(provider)
    lease = await manager.acquire_session_lease(_TARGET, for_task=True)
    lease.release()
    monkeypatch.setattr(session_identity, "_context", lambda: (1, 7, "test-owner"))
    monkeypatch.setattr(session_identity, "_read_login", Mock(return_value=_LOGIN))
    logoff = Mock()
    monkeypatch.setattr(session_identity, "_logoff", logoff)

    def observe(*_args):
        if confirmation_clock() >= session_identity._LOGOFF_DOWN_CONFIRM_SECONDS:
            raise _WinError(5)
        return (7, 42, 8)

    monkeypatch.setattr(session_identity, "_query", observe)
    with pytest.raises(SessionCleanupUnconfirmed, match="close_unverified"):
        await manager.settle_idle()
    assert manager.cleanup_pending(_TARGET)
    monkeypatch.setattr(session_identity, "_query", Mock(side_effect=_WinError(7022)))
    try:
        async with asyncio.timeout(1):
            while manager.active:
                await asyncio.sleep(0)
        assert not manager.cleanup_pending(_TARGET)
        logoff.assert_called_once_with(7)
    finally:
        manager.prepare_quit()


@pytest.fixture
def close_diagnostics(monkeypatch):
    rows = SimpleQueue()
    lifecycle_log.start_lifecycle_logging()
    monkeypatch.setattr(
        lifecycle_log,
        "_backend_log",
        lambda event, **fields: rows.put(dict(event=event, **fields)),
    )
    return rows


def test_lifecycle_log_rotates_an_independent_file(tmp_path):
    path = tmp_path / "debug" / "desktop-session" / "lifecycle.log"
    path.parent.mkdir(parents=True)
    original = b"z" * lifecycle_log._LOG_CAPACITY
    path.write_bytes(original)
    sink = lifecycle_log.LifecycleFile(path)
    sink("oversized", data="x" * lifecycle_log._MAX_ROW)
    sink("wts_logoff_verified", sessionId=7)
    assert json.loads(path.read_text()) == {
        "event": "wts_logoff_verified",
        "sessionId": 7,
    }
    assert path.with_suffix(".log.1").read_bytes() == original


@pytest.fixture
def confirmation_clock(monkeypatch):
    elapsed = 0.0

    def advance(seconds: float) -> None:
        nonlocal elapsed
        elapsed += seconds

    monkeypatch.setattr(
        session_identity,
        "time",
        SimpleNamespace(monotonic=lambda: elapsed, sleep=advance),
    )
    return lambda: elapsed


@pytest.mark.asyncio
async def test_explicit_logoff_retires_old_slot_after_transient_wts_state(
    monkeypatch, confirmation_clock, close_diagnostics
):
    manager = ExecutionSessionManager()
    provider = ChildSessionProvider()
    monkeypatch.setattr(
        provider, "probe_environment", lambda: EnvironmentProbeResult(True)
    )
    monkeypatch.setattr(
        provider, "ensure_ready", AsyncMock(return_value=replace(_READY, adopted=True))
    )
    manager.register(provider)
    async with await manager.acquire_session_lease(_TARGET, preview=True):
        pass
    assert manager.control_mode(_TARGET) == "manual"

    logoff = Mock()
    query = Mock(side_effect=[(7, 0, 7), _WinError(87), _WinError(7022)])
    monkeypatch.setattr(session_identity, "_context", lambda: (1, 7, "test-owner"))
    monkeypatch.setattr(session_identity, "_read_login", Mock(return_value=_LOGIN))
    monkeypatch.setattr(session_identity, "_logoff", logoff)
    monkeypatch.setattr(session_identity, "_query", query)

    result = await manager.request_close(_TARGET, mode="logoff", force=True)
    assert result == CloseResult(True)
    assert not manager.active
    logoff.assert_called_once_with(7)
    assert [entry.args[:2] for entry in query.call_args_list] == [(7, 24)] * 3
    rows = [await asyncio.to_thread(close_diagnostics.get, True, 2) for _ in range(6)]
    assert [row["event"] for row in rows] == [
        "session_close_begin",
        "session_close_plan",
        "wts_logoff_check",
        "wts_logoff_reply",
        "wts_logoff_verified",
        "session_close_result",
    ]
    assert len({row["trace"] for row in rows}) == 1
    assert rows[-2]["outcome"] == "session_absent"
    assert rows[-2]["attempts"] == 3
    assert rows[-2]["sessionId"] == 7
    assert "test-owner" not in json.dumps(rows)


@pytest.mark.asyncio
async def test_logoff_verification_does_not_wait_for_diagnostic_sink(monkeypatch):
    lifecycle_log.start_lifecycle_logging()
    writing, release = Event(), Event()

    def stalled_sink(event, **_fields):
        if event == "wts_logoff_reply":
            writing.set()
            release.wait(10)

    def read_absent(session, kind, _parse):
        assert (session, kind) == (7, 24)
        assert writing.wait(2) and not release.is_set()
        raise _WinError(7022)

    monkeypatch.setattr(lifecycle_log, "_backend_log", stalled_sink)
    monkeypatch.setattr(session_identity, "_context", lambda: (1, 7, "test-owner"))
    monkeypatch.setattr(session_identity, "_read_login", Mock(return_value=_LOGIN))
    logoff = Mock()
    monkeypatch.setattr(session_identity, "_logoff", logoff)
    monkeypatch.setattr(session_identity, "_query", read_absent)

    try:
        with lifecycle_scope("test"):
            result = await asyncio.wait_for(
                asyncio.to_thread(session_identity.logoff_ready_session, _READY), 4
            )
        assert result == CloseResult(True)
        assert not release.is_set()
        logoff.assert_called_once_with(7)
    finally:
        release.set()


@pytest.mark.parametrize(
    "context,observed,reason",
    [
        ((7, 7, "test-owner"), _LOGIN, "close_unverified"),
        ((1, 8, "test-owner"), _LOGIN, "session_changed"),
        ((1, 7, "test-owner"), replace(_LOGIN, session=8), "close_unverified"),
        ((1, 7, "test-owner"), replace(_LOGIN, logon=0), "close_unverified"),
        ((1, 7, "test-owner"), replace(_LOGIN, sid=""), "close_unverified"),
        ((1, 7, "test-owner"), replace(_LOGIN, sid="other"), "close_unverified"),
        ((1, 7, "other"), _LOGIN, "close_unverified"),
    ],
)
@pytest.mark.asyncio
async def test_force_fails_closed_for_unverifiable_or_still_live_unattached_login(
    monkeypatch,
    context,
    observed,
    reason,
):
    # 故意不挂预览宿主；宿主死掉不能被解释为注销成功。
    provider = ChildSessionProvider()
    logoff = Mock()
    monkeypatch.setattr(session_identity, "_context", lambda: context)
    monkeypatch.setattr(session_identity, "_read_login", Mock(return_value=observed))
    monkeypatch.setattr(session_identity, "_logoff", logoff)
    assert await provider.request_close(_READY, force=True) == CloseResult(
        False, reason
    )
    logoff.assert_not_called()


@pytest.mark.parametrize(
    "replacement", [replace(_LOGIN, logon=43), replace(_LOGIN, logon=43, sid="other")]
)
@pytest.mark.asyncio
async def test_close_retires_provably_replaced_login_without_logging_off_new_login(
    monkeypatch,
    replacement,
):
    manager = ExecutionSessionManager()
    provider = ChildSessionProvider()
    monkeypatch.setattr(
        provider, "probe_environment", lambda: EnvironmentProbeResult(True)
    )
    monkeypatch.setattr(provider, "ensure_ready", AsyncMock(return_value=_READY))
    manager.register(provider)
    async with await manager.acquire_session_lease(
        _TARGET, preview=True, for_task=True
    ):
        pass

    logoff = Mock()
    monkeypatch.setattr(session_identity, "_context", lambda: (1, 7, "test-owner"))
    monkeypatch.setattr(session_identity, "_read_login", Mock(return_value=replacement))
    monkeypatch.setattr(session_identity, "_logoff", logoff)
    await manager.shutdown()
    assert not manager.active
    logoff.assert_not_called()


@pytest.mark.asyncio
async def test_provider_bound_to_new_login_is_not_used_to_close_old_login(monkeypatch):
    from app.execution_session.child_session import provider as provider_module

    provider = ChildSessionProvider()
    provider.session = replace(_READY, logon_id=43)
    logoff = Mock()
    monkeypatch.setattr(provider_module, "logoff_ready_session", logoff)
    assert await provider.request_close(_READY, force=True) == CloseResult(
        False, "session_changed"
    )
    assert provider.session.logon_id == 43
    logoff.assert_not_called()


@pytest.mark.parametrize("child", [7, None])
def test_exact_login_is_verified_after_windows_logoff(monkeypatch, child):
    logoff = Mock()
    observed = Mock(return_value=replace(_LOGIN, state=4))
    query = Mock(side_effect=_WinError(7022))
    monkeypatch.setattr(session_identity, "_context", lambda: (1, child, "test-owner"))
    monkeypatch.setattr(session_identity, "_read_login", observed)
    monkeypatch.setattr(session_identity, "_logoff", logoff)
    monkeypatch.setattr(session_identity, "_query", query)
    assert session_identity.logoff_ready_session(_READY).closed
    logoff.assert_called_once_with(_READY.session_id)
    observed.assert_called_once_with(_READY.session_id)
    assert query.call_count == 1


@pytest.mark.parametrize(
    ("sample", "reason"),
    [
        ((7, 42, 4), "logoff_unconfirmed"),  # 原登录还在，只是已断开。
        ((8, 42, 4), "close_unverified"),
        ((7, 0, 7), "close_unverified"),
        (_WinError(5), "close_unverified"),
    ],
)
def test_unconfirmed_logoff_keeps_failing_after_deadline(
    monkeypatch, confirmation_clock, sample, reason, close_diagnostics
):
    logoff = Mock()
    query = Mock()
    if isinstance(sample, OSError):
        query.side_effect = sample
    else:
        query.return_value = sample
    monkeypatch.setattr(session_identity, "_context", lambda: (1, 7, "test-owner"))
    monkeypatch.setattr(session_identity, "_read_login", Mock(return_value=_LOGIN))
    monkeypatch.setattr(session_identity, "_logoff", logoff)
    monkeypatch.setattr(session_identity, "_query", query)
    with lifecycle_scope("test"):
        assert session_identity.logoff_ready_session(_READY) == CloseResult(
            False, reason
        )
    logoff.assert_called_once_with(_READY.session_id)
    assert 1 < query.call_count < 100
    assert confirmation_clock() == pytest.approx(
        session_identity._LOGOFF_CONFIRM_SECONDS
    )
    result = [close_diagnostics.get(timeout=2) for _ in range(3)][-1]
    assert result["event"] == "wts_logoff_verification_timeout"
    assert result["attempts"] == query.call_count
    assert result["reason"] == reason
    assert result["lastQueryWin32"] == (5 if isinstance(sample, OSError) else None)
    assert result["wtsState"] == (None if isinstance(sample, OSError) else sample[2])


def test_reused_session_number_is_not_logged_off_again(monkeypatch, confirmation_clock):
    logoff = Mock(side_effect=_WinError(7022))
    query = Mock(side_effect=[(7, 0, 7), (7, 43, 0)])
    monkeypatch.setattr(session_identity, "_context", lambda: (1, 7, "test-owner"))
    monkeypatch.setattr(session_identity, "_read_login", Mock(return_value=_LOGIN))
    monkeypatch.setattr(session_identity, "_logoff", logoff)
    monkeypatch.setattr(session_identity, "_query", query)

    # 原生回执丢失也必须靠只读证据确认，不能对复用的会话号补发注销。
    assert session_identity.logoff_ready_session(_READY) == CloseResult(True)
    logoff.assert_called_once_with(7)
    assert query.call_count == 2


def test_user_query_not_found_is_not_a_missing_session(monkeypatch):
    class _SecurityError(Exception):
        pass

    monkeypatch.setitem(
        sys.modules, "pywintypes", SimpleNamespace(error=_SecurityError)
    )
    monkeypatch.setitem(sys.modules, "win32security", SimpleNamespace())
    monkeypatch.setattr(session_identity, "_context", lambda: (1, 7, "test-owner"))
    monkeypatch.setattr(
        session_identity, "_query", Mock(side_effect=[(7, 42, 4), _WinError(7022)])
    )
    logoff = Mock()
    monkeypatch.setattr(session_identity, "_logoff", logoff)

    assert session_identity.logoff_ready_session(_READY) == CloseResult(
        False, "close_unverified"
    )
    logoff.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit_logoff", [False, True])
async def test_manual_shutdown_respects_explicit_logoff_authorization(
    monkeypatch, close_diagnostics, explicit_logoff
):
    manager = ExecutionSessionManager()
    provider = ChildSessionProvider()
    monkeypatch.setattr(
        provider, "probe_environment", lambda: EnvironmentProbeResult(True)
    )
    monkeypatch.setattr(provider, "ensure_ready", AsyncMock(return_value=_READY))
    manager.register(provider)
    async with await manager.acquire_session_lease(_TARGET, preview=True):
        pass
    assert manager.control_mode(_TARGET) == "manual"

    logoff = Mock(return_value=CloseResult(True))
    monkeypatch.setattr(
        "app.execution_session.child_session.provider.logoff_ready_session", logoff
    )
    await manager.shutdown(mode="logoff" if explicit_logoff else None)
    assert not manager.active
    if explicit_logoff:
        logoff.assert_called_once_with(_READY)
        rows = [
            await asyncio.to_thread(close_diagnostics.get, True, 2) for _ in range(3)
        ]
        assert [row["event"] for row in rows] == [
            "session_close_begin",
            "session_close_plan",
            "session_close_result",
        ]
        assert rows[-1]["mode"] == "logoff"
    else:
        logoff.assert_not_called()
        rows = [
            await asyncio.to_thread(close_diagnostics.get, True, 2) for _ in range(4)
        ]
        assert [row["event"] for row in rows] == [
            "session_close_begin",
            "session_close_plan",
            "session_logoff_not_requested",
            "session_close_result",
        ]
        assert rows[-1]["mode"] == "disconnect"


def test_login_ready_cannot_inherit_the_hosts_sid_for_another_user(monkeypatch):
    monkeypatch.setattr(session_identity, "_context", lambda: (1, 7, "test-owner"))
    monkeypatch.setattr(
        session_identity, "_read_login", Mock(return_value=replace(_LOGIN, sid="other"))
    )
    with pytest.raises(SessionUnavailable, match="当前用户与登录代次"):
        session_identity.identity(_TARGET, 7)


def test_platform_inspection_error_is_not_a_successful_logoff(monkeypatch):
    logoff = Mock()
    monkeypatch.setattr(session_identity, "_context", lambda: (1, 7, "test-owner"))
    monkeypatch.setattr(
        session_identity, "_read_login", Mock(side_effect=OSError("unavailable"))
    )
    monkeypatch.setattr(session_identity, "_logoff", logoff)
    assert session_identity.logoff_ready_session(_READY) == CloseResult(
        False, "close_unverified"
    )
    logoff.assert_not_called()


def test_wts_down_extends_acknowledged_logoff_confirmation(
    monkeypatch, confirmation_clock, close_diagnostics
):
    logoff = Mock()
    # 前 25 次（约 2.5s）仍处于 WTSDown(8)，随后会话彻底消失。
    samples = [(7, 42, 8)] * 25 + [_WinError(7022)]
    query = Mock(side_effect=samples)
    monkeypatch.setattr(session_identity, "_context", lambda: (1, 7, "test-owner"))
    monkeypatch.setattr(session_identity, "_read_login", Mock(return_value=_LOGIN))
    monkeypatch.setattr(session_identity, "_logoff", logoff)
    monkeypatch.setattr(session_identity, "_query", query)
    with lifecycle_scope("test"):
        assert session_identity.logoff_ready_session(_READY) == CloseResult(True)
    logoff.assert_called_once_with(_READY.session_id)
    assert confirmation_clock() > session_identity._LOGOFF_CONFIRM_SECONDS
    assert query.call_count == len(samples)


def test_wts_down_still_times_out_at_extended_deadline(
    monkeypatch, confirmation_clock, close_diagnostics
):
    logoff = Mock()
    query = Mock(return_value=(7, 42, 8))
    monkeypatch.setattr(session_identity, "_context", lambda: (1, 7, "test-owner"))
    monkeypatch.setattr(session_identity, "_read_login", Mock(return_value=_LOGIN))
    monkeypatch.setattr(session_identity, "_logoff", logoff)
    monkeypatch.setattr(session_identity, "_query", query)
    with lifecycle_scope("test"):
        assert session_identity.logoff_ready_session(_READY) == CloseResult(
            False, "logoff_unconfirmed"
        )
    logoff.assert_called_once_with(_READY.session_id)
    assert confirmation_clock() == pytest.approx(
        session_identity._LOGOFF_DOWN_CONFIRM_SECONDS
    )


def test_wts_down_does_not_extend_deadline_when_logoff_rejected(
    monkeypatch, confirmation_clock
):
    logoff = Mock(side_effect=_WinError(5))
    query = Mock(return_value=(7, 42, 8))
    monkeypatch.setattr(session_identity, "_context", lambda: (1, 7, "test-owner"))
    monkeypatch.setattr(session_identity, "_read_login", Mock(return_value=_LOGIN))
    monkeypatch.setattr(session_identity, "_logoff", logoff)
    monkeypatch.setattr(session_identity, "_query", query)
    assert session_identity.logoff_ready_session(_READY) == CloseResult(
        False, "close_unverified"
    )
    logoff.assert_called_once_with(_READY.session_id)
    assert confirmation_clock() == pytest.approx(
        session_identity._LOGOFF_CONFIRM_SECONDS
    )


def test_logoff_ready_session_skips_relogoff_when_already_wts_down(
    monkeypatch, confirmation_clock
):
    logoff = Mock()
    query = Mock(side_effect=[(7, 42, 8), _WinError(7022)])
    monkeypatch.setattr(session_identity, "_context", lambda: (1, 7, "test-owner"))
    monkeypatch.setattr(
        session_identity, "_read_login", Mock(return_value=replace(_LOGIN, state=8))
    )
    monkeypatch.setattr(session_identity, "_logoff", logoff)
    monkeypatch.setattr(session_identity, "_query", query)
    assert session_identity.logoff_ready_session(_READY) == CloseResult(True)
    logoff.assert_not_called()
    assert query.call_count == 2


def test_login_ended_checks_absent_and_replaced_only(monkeypatch):
    monkeypatch.setattr(session_identity, "_read_session_info", lambda _sid: None)
    assert session_identity.login_ended(_READY) is True
    monkeypatch.setattr(session_identity, "_read_session_info", lambda _sid: (7, 43, 0))
    assert session_identity.login_ended(_READY) is True
    monkeypatch.setattr(session_identity, "_read_session_info", lambda _sid: (7, 42, 8))
    assert session_identity.login_ended(_READY) is False
    monkeypatch.setattr(
        session_identity,
        "_read_session_info",
        Mock(side_effect=_WinError(5)),
    )
    assert session_identity.login_ended(_READY) is False
