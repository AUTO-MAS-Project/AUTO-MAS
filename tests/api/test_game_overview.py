"""总览帧只允许当前 Electron 控制通道读取。"""

import sys
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.game_overview import router
from app.core.desktop_session import lifecycle


@pytest.mark.parametrize("path", ["targets", "device", "desktop"])
def test_overview_requires_local_control_token(path, monkeypatch):
    app = FastAPI()
    app.include_router(router)
    monkeypatch.setattr(lifecycle, "_control_token", "test-token")
    for address, token in [("127.0.0.1", ""), ("192.0.2.1", "test-token")]:
        with TestClient(app, client=(address, 24000)) as client:
            result = client.post(
                "/internal/game-overview/" + path,
                headers={lifecycle.CONTROL_HEADER: token},
                json={},
            )
            assert result.status_code == 403


@pytest.mark.skipif(sys.platform != "win32", reason="uses the Windows session launcher")
@pytest.mark.asyncio
async def test_disconnected_desktop_discards_in_flight_frame_and_stops_worker(
    monkeypatch, tmp_path
):
    from app.core.game_overview import open_desktop_preview
    from app.utils.common.process.session import DesktopProcessTarget
    from app.utils.windows.desktop_session import process_runner

    target = DesktopProcessTarget(13, tmp_path, tmp_path)
    session = Mock(
        side_effect=[
            target,
            target,
            lifecycle.DesktopSessionDisconnected("disconnected"),
        ]
    )
    monkeypatch.setattr(lifecycle.DesktopSessionLifecycle, "preview_target", session)
    process = Mock()
    process.stdin.drain = AsyncMock()
    process.stdout.readline = AsyncMock(return_value=b"old-frame\n")
    process.stop = AsyncMock()
    monkeypatch.setattr(
        process_runner, "launch_desktop_process", AsyncMock(return_value=process)
    )
    assert [frame async for frame in open_desktop_preview(target.session_id)] == []
    process.stop.assert_awaited_once()
