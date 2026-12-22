"""Use synthetic login records; tests must never call the operating system."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app.execution_session import windows_session
from app.execution_session.child_session import session_identity
from app.execution_session.types import (
    CloseResult,
    ExecutionSessionTarget,
    ReadySession,
)


class LocalIdentityTests(unittest.TestCase):
    def setUp(self):
        self.target = ExecutionSessionTarget.resolve("local_user:a")
        self.sid = "S-1-5-21-12"
        self.session = ReadySession(self.target, 7, self.sid, 100)
        for name, owner in (
            ("read_session_login", session_identity),
            ("issue_logoff", session_identity),
            ("confirm_logoff", session_identity),
            ("process_session", windows_session),
        ):
            handle = patch.object(owner, name)
            self.addCleanup(handle.stop)
            setattr(self, name, handle.start())
        self.process_session.return_value = 1
        self.read_session_login.return_value = SimpleNamespace(
            session=7, sid=self.sid, logon=100, state=4
        )
        self.confirm_logoff.return_value = CloseResult(True)

    def test_owned_disconnected_login_must_obtain_confirmation(self):
        result = windows_session.logoff_local_login(self.session, self.sid)
        self.issue_logoff.assert_called_once_with(7)
        self.confirm_logoff.assert_called_once_with(self.session, None)
        self.assertTrue(result.closed)

    def test_same_number_new_generation_is_never_logged_off(self):
        self.read_session_login.return_value.logon = 101
        result = windows_session.logoff_local_login(self.session, self.sid)
        self.issue_logoff.assert_not_called()
        self.assertTrue(result.closed)

    def test_mismatched_sid_and_main_session_are_never_logged_off(self):
        self.read_session_login.return_value.sid = "S-1-5-21-99"
        self.assertFalse(
            windows_session.logoff_local_login(self.session, self.sid).closed
        )
        self.process_session.return_value = self.session.session_id
        self.assertFalse(
            windows_session.logoff_local_login(self.session, self.sid).closed
        )
        self.issue_logoff.assert_not_called()

    def test_adopted_manual_session_is_not_automatically_logged_off(self):
        adopted = ReadySession(self.target, 7, self.sid, 100, adopted=True)
        self.assertFalse(windows_session.logoff_local_login(adopted, self.sid).closed)
        self.issue_logoff.assert_not_called()

    def test_permission_denied_and_unconfirmed_is_not_success(self):
        error = OSError("mock denied")
        self.issue_logoff.side_effect = error
        self.confirm_logoff.return_value = CloseResult(False, "close_unverified")
        result = windows_session.logoff_local_login(self.session, self.sid)
        self.confirm_logoff.assert_called_once_with(self.session, error)
        self.assertFalse(result.closed)

    def test_wts_down_skips_issue_logoff_and_waits_for_confirmation(self):
        self.read_session_login.return_value.state = 8
        result = windows_session.logoff_local_login(self.session, self.sid)
        self.issue_logoff.assert_not_called()
        self.confirm_logoff.assert_called_once_with(self.session, None)
        self.assertTrue(result.closed)
