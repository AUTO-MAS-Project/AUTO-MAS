"""分身在系统调用期间断开时，禁止把上一会话的帧交给调用方。"""

import sys
from unittest.mock import AsyncMock, Mock

import pytest


@pytest.mark.skipif(sys.platform != "win32", reason="Windows session launcher")
@pytest.mark.asyncio
async def test_disconnected_desktop_discards_frame_and_stops_worker(
    monkeypatch, tmp_path
):
    from app.execution_session.child_session import preview, process_runner
    from app.execution_session.child_session.target import DesktopProcessTarget

    target = DesktopProcessTarget(13, tmp_path, tmp_path)
    changed = preview.SessionUnavailable("disconnected")
    monkeypatch.setattr(
        preview,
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
    with pytest.raises(preview.SessionUnavailable):
        await anext(preview.desktop_frames(target.session_id))
    process.stop.assert_awaited_once()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows session launcher")
@pytest.mark.asyncio
async def test_shutdown_stops_preview_while_consumer_is_paused(monkeypatch, tmp_path):
    from app.execution_session.child_session import preview, process_runner
    from app.execution_session.child_session.target import DesktopProcessTarget

    target = DesktopProcessTarget(13, tmp_path, tmp_path)
    monkeypatch.setattr(preview, "preview_target", Mock(return_value=target))
    process = Mock()
    process.stdin.drain = AsyncMock()
    process.stdout.readexactly = AsyncMock(side_effect=[(3).to_bytes(4, "big"), b"jpg"])
    process.stop = AsyncMock()
    monkeypatch.setattr(
        process_runner, "launch_desktop_process", AsyncMock(return_value=process)
    )
    frames = preview.desktop_frames(13)
    assert await anext(frames) == b"jpg"
    await preview.stop_previews()
    await frames.aclose()
    process.stop.assert_awaited_once()
