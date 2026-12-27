"""In-memory provider catalog for host selection/dispatch tests; never opens a session."""

from contextlib import nullcontext
from unittest.mock import AsyncMock, Mock

from app.core import Plugin
from app.execution_session import ExecutionSessionManager
from app.execution_session.types import ExecutionSessionOption


def mock_session_catalog(monkeypatch, *, local_config=None):
    catalog = ExecutionSessionManager(local_config=local_config)
    for kind, ref in (
        ("child_session", "child_session"),
        ("local_user", "local_user:a"),
    ):
        provider = Mock(kind=kind)
        provider.conflicts_with.return_value = ()
        provider.is_active.return_value = False
        provider.list_targets.return_value = [ExecutionSessionOption(ref, ref)]
        provider.ensure_ready = AsyncMock(
            side_effect=AssertionError("must not connect")
        )
        catalog.register(provider)
    for module in (
        "app.core.task_manager",
        "app.task.script_expander",
        "app.api.desktop_session",
        "app.task.runtime.temporary",
        "app.api.execution_session",
    ):
        monkeypatch.setattr(f"{module}.sessions", catalog)
    return catalog


def mock_adapter_capability(monkeypatch):
    from app.models.task import TaskMode

    declaration = Mock(
        supported_modes=(TaskMode.AUTO_PROXY,),
        prepare_auto_proxy=None,
        shared_slots=None,
    )
    monkeypatch.setattr(
        Plugin, "execution_adapter", lambda entry: nullcontext((declaration, "test"))
    )
    return declaration
