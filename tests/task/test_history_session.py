"""旧专项的历史保存仍然逐条隔离失败。"""

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.models.schema import HistoryAttachmentInput, HistoryWrite
from app.task import history_core


@pytest.mark.asyncio
async def test_legacy_session_preserves_supplied_records(monkeypatch):
    session = history_core.TaskHistorySession(SimpleNamespace(task_id="test"))
    report = AsyncMock()
    monkeypatch.setattr(history_core.Publisher, "send", report)
    save = AsyncMock(side_effect=[OSError(), None, asyncio.CancelledError()])
    monkeypatch.setattr(history_core.History, "record", save)
    first = HistoryWrite(
        time=datetime.now(timezone.utc),
        username="first",
        script_name="legacy",
        status="error",
        message="failed",
        logs="first",
    )
    image = HistoryAttachmentInput(
        path="failed.jpg",
        kind="image",
        role="failure_screenshot",
        display_name="失败截图",
        archive_mode="copy",
    )
    second = first.model_copy(update={"username": "second", "attachments": [image]})
    items = [first, second]
    session.begin_user_history_capture(None, None, failed=True)
    await session.save_user_history(items, script=None, user=None)
    assert [call.args[0] for call in save.await_args_list] == items
    assert first.attachments == [] and second.attachments == [image]
    (notice,) = report.await_args_list
    assert notice.kwargs["type"] == history_core.protocol.TASK_NOTICE
    assert notice.kwargs["data"].level == "warning"
    with pytest.raises(asyncio.CancelledError):
        await session.save_user_history(items, script=None, user=None)
