"""Preview admission messages preserve the gate without exposing provider text."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.api import desktop_session as api
from app.core.change_drain import TaskAdmissionClosed
from app.execution_session.errors import SessionConflict


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (TaskAdmissionClosed(), "session_app_transition"),
        (SessionConflict("session_closing"), "session_preview_closing"),
        (SessionConflict("local_session_mode_busy"), "session_mode_unavailable"),
        (SessionConflict("opaque provider detail"), "busy"),
    ],
)
@pytest.mark.asyncio
async def test_attach_reports_only_fixed_admission_reasons(monkeypatch, error, code):
    @asynccontextmanager
    async def blocked():
        raise error
        yield

    monkeypatch.setattr(api.ChangeGate, "session_operation", blocked)
    request = SimpleNamespace(
        receive=AsyncMock(return_value={"type": "http.disconnect"})
    )
    view = api.View(
        attachmentId="a" * 32, owner=1, bounds=(0, 0, 100, 100), resolution="primary"
    )
    assert await api.attach(view, request) == {"code": code}
