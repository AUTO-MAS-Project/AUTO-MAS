import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from app.utils.common.log import debug, patterns


@pytest.mark.asyncio
async def test_debug_process_preserves_pattern_results():
    pattern = {"type": "split", "match": "完成"}
    text = "开始\r\n完成 👋"
    assert await debug.debug_pattern_isolated(pattern, text) == patterns.debug_pattern(
        pattern, text
    )


@pytest.mark.asyncio
async def test_debug_timeout_stops_worker(monkeypatch):
    worker = Mock(returncode=None)

    async def communicate(payload=None):
        if payload is not None:
            await asyncio.Event().wait()
        worker.returncode = -1

    worker.communicate = communicate
    monkeypatch.setattr(
        asyncio, "create_subprocess_exec", AsyncMock(return_value=worker)
    )
    monkeypatch.setattr(debug, "_TIMEOUT", 0)
    with pytest.raises(TimeoutError):
        await debug.debug_pattern_isolated({"type": "split"}, "done")
    worker.kill.assert_called_once()
    assert worker.returncode is not None
