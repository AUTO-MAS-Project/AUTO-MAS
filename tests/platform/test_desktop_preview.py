"""分身在系统调用期间断开时，禁止把上一会话的帧交给调用方。"""

import sys
from unittest.mock import AsyncMock, Mock

import pytest


@pytest.mark.skipif(sys.platform != "win32", reason="Windows session launcher")
@pytest.mark.asyncio
async def test_disconnected_desktop_discards_frame_and_stops_worker(
    monkeypatch, tmp_path
):
    from app.core.desktop_session import lifecycle, preview
    from app.utils.common.process.session import DesktopProcessTarget
    from app.utils.windows.desktop_session import process_runner

    target = DesktopProcessTarget(13, tmp_path, tmp_path)
    changed = lifecycle.DesktopSessionDisconnected("disconnected")
    monkeypatch.setattr(
        lifecycle.DesktopSessionLifecycle,
        "preview_target",
        Mock(side_effect=[target, target, changed]),
    )
    process = Mock()
    process.stdin.drain = AsyncMock()
    process.stdout.readexactly = AsyncMock(side_effect=[(3).to_bytes(4, "big"), b"old"])
    process.stop = AsyncMock()
    monkeypatch.setattr(
        process_runner, "launch_desktop_process", AsyncMock(return_value=process)
    )
    with pytest.raises(lifecycle.DesktopSessionDisconnected):
        await anext(preview.desktop_frames(target.session_id))
    process.stop.assert_awaited_once()
