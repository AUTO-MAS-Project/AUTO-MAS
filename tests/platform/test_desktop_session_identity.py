"""以合成的 Windows 登录记录验证收尾，不触及真实 Windows 会话。"""

from dataclasses import replace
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
    observed = Mock(side_effect=[replace(_LOGIN, state=4), None])
    monkeypatch.setattr(session_identity, "_context", lambda: (1, child, "test-owner"))
    monkeypatch.setattr(session_identity, "_read_login", observed)
    monkeypatch.setattr(session_identity, "_logoff", logoff)
    assert session_identity.logoff_ready_session(_READY).closed
    logoff.assert_called_once_with(_READY.session_id)
    assert observed.call_count == 2


def test_inconsistent_post_logoff_identity_is_not_proof_of_completion(monkeypatch):
    logoff = Mock()
    observed = Mock(side_effect=[_LOGIN, replace(_LOGIN, sid="other")])
    monkeypatch.setattr(session_identity, "_context", lambda: (1, 7, "test-owner"))
    monkeypatch.setattr(session_identity, "_read_login", observed)
    monkeypatch.setattr(session_identity, "_logoff", logoff)
    assert session_identity.logoff_ready_session(_READY) == CloseResult(
        False, "close_unverified"
    )
    logoff.assert_called_once_with(_READY.session_id)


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
