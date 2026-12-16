"""以合成的 Windows 登录记录验证收尾，不触及真实 Windows 会话。"""

import sys
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.execution_session import ExecutionSessionManager, ExecutionSessionSpec
from app.execution_session.child_session import session_identity
from app.execution_session.child_session.provider import ChildSessionProvider
from app.execution_session.errors import SessionUnavailable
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
    monkeypatch, confirmation_clock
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
    monkeypatch, confirmation_clock, sample, reason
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
    assert session_identity.logoff_ready_session(_READY) == CloseResult(False, reason)
    logoff.assert_called_once_with(_READY.session_id)
    assert 1 < query.call_count < 100
    assert confirmation_clock() == pytest.approx(
        session_identity._LOGOFF_CONFIRM_SECONDS
    )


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
async def test_passive_manual_shutdown_does_not_start_logoff_verification(monkeypatch):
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

    context = Mock()
    logoff = Mock()
    query = Mock()
    monkeypatch.setattr(session_identity, "_context", context)
    monkeypatch.setattr(session_identity, "_logoff", logoff)
    monkeypatch.setattr(session_identity, "_query", query)
    await manager.shutdown()
    assert not manager.active
    context.assert_not_called()
    logoff.assert_not_called()
    query.assert_not_called()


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
