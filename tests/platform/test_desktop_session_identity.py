"""以合成的 Windows 登录记录验证收尾，不触及真实 Windows 会话。"""

from dataclasses import replace
from unittest.mock import Mock

import pytest

from app.execution_session import ExecutionSessionSpec
from app.execution_session.child_session import session_identity
from app.execution_session.child_session.provider import ChildSessionProvider
from app.execution_session.errors import SessionUnavailable
from app.execution_session.types import CloseResult, ReadySession

_TARGET = ExecutionSessionSpec.resolve("child_session")
_READY = ReadySession(_TARGET, 7, "test-owner", 42)
_LOGIN = session_identity._Login(7, "test-owner", 42, 0)


@pytest.mark.parametrize(
    "context,observed,reason",
    [
        ((7, 7, "test-owner"), _LOGIN, "close_unverified"),
        ((1, 8, "test-owner"), _LOGIN, "session_changed"),
        ((1, 7, "test-owner"), replace(_LOGIN, logon=43), "session_changed"),
        ((1, 7, "test-owner"), replace(_LOGIN, sid="other"), "session_changed"),
        ((1, 7, "other"), _LOGIN, "close_unverified"),
    ],
)
@pytest.mark.asyncio
async def test_force_never_logs_off_reused_or_unowned_windows_login(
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
