"""插件消息经宿主主连接送达界面的公开契约。"""

import base64
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from app.api.core import router
from app.core.ws import MainConnection
from app.models.notification import NotificationImage
from app.models.schema import (
    WSEnvelope,
    WSMaaFWEnvPrepareProgressData,
    WSMaaFWProjectUpdateProgressData,
)
from app.plugin.ws_relay import (
    MAX_PLUGIN_WS_IMAGE_BYTES,
    PluginWsImage,
    PluginWsRelay,
    send_plugin_ws_message,
)


@pytest.fixture
def main_send(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    send = AsyncMock(return_value=True)
    monkeypatch.setattr(MainConnection, "send", send)
    return send


def _image_bytes(format: str) -> bytes:
    output = BytesIO()
    Image.new("RGB", (1, 1)).save(output, format=format)
    return output.getvalue()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "event"),
    [
        (WSMaaFWEnvPrepareProgressData, "maafw.env-prepare.progress"),
        (WSMaaFWProjectUpdateProgressData, "maafw.project-update.progress"),
    ],
)
async def test_maafw_progress_keeps_script_channel_and_restricts_sender(
    main_send: AsyncMock,
    model,
    event: str,
) -> None:
    data = model(stage="checking", status="running", percent=0)
    relay = PluginWsRelay("maafw_project_update", "MFW")
    with pytest.raises(PermissionError):
        await PluginWsRelay("other", "Other").send_maafw_progress("id", data)
    with pytest.raises(ValueError):
        await relay.send_maafw_progress(" ", data)
    with pytest.raises(TypeError):
        await relay.send_maafw_progress("id", {})  # type: ignore[arg-type]
    main_send.assert_not_awaited()
    assert await relay.send_maafw_progress("script-1", data)
    envelope = main_send.await_args.args[0]
    assert (envelope["id"], envelope["type"]) == ("script-1", event)
    assert envelope["data"]["percent"] == 0


@pytest.mark.asyncio
async def test_relay_sends_standard_envelope_and_returns_transport_result(
    main_send: AsyncMock,
) -> None:
    relay = PluginWsRelay(plugin_id=" demo ", default_project_name=" Demo project ")
    date = datetime(2026, 12, 2, 22, 30, tzinfo=timezone(timedelta(hours=8)))

    assert await relay.send_completed(" Done ", date=date)
    envelope = WSEnvelope.model_validate(main_send.await_args.args[0])
    assert envelope.model_dump() == {
        "id": "Plugin",
        "type": "plugin.message",
        "data": {
            "pluginId": "demo",
            "projectName": "Demo project",
            "kind": "completed",
            "date": "2026-12-02T14:30:00+00:00",
            "content": "Done",
            "image": None,
        },
    }

    assert await relay.send_failed("Stopped", project_name=" Custom ")
    data = main_send.await_args.args[0]["data"]
    assert (data["kind"], data["projectName"]) == ("failed", "Custom")
    assert datetime.fromisoformat(data["date"]).utcoffset() == timedelta(0)

    main_send.return_value = False
    assert not await relay.send_error(" Unavailable ")
    data = main_send.await_args.args[0]["data"]
    assert (data["kind"], data["content"]) == ("error", "Unavailable")


@pytest.mark.asyncio
async def test_helper_and_relay_use_local_timezone_for_naive_date(
    main_send: AsyncMock,
) -> None:
    date = datetime(2026, 12, 2, 22, 30)
    expected = date.astimezone(timezone.utc).isoformat(timespec="seconds")
    assert await send_plugin_ws_message(
        plugin_id="worker",
        project_name="Worker",
        kind="completed",
        content="Done",
        date=date,
    )
    assert main_send.await_args.args[0]["data"]["date"] == expected

    relay = PluginWsRelay(plugin_id="demo", default_project_name=" ")
    assert await relay.send(kind="completed", content="Done", date=date)
    assert main_send.await_args.args[0]["data"]["projectName"] == "demo"


def test_image_normalizes_jpg_and_reuses_embedded_notification_image() -> None:
    jpeg = PluginWsImage.from_bytes(_image_bytes("JPEG"), mime_type="image/jpg")
    assert jpeg.mimeType == "image/jpeg"
    original = NotificationImage(id="image", url=jpeg.dataUrl, alt="Original")
    reused = PluginWsImage.from_notification_image(original, alt="Override")
    assert reused.dataUrl == jpeg.dataUrl
    assert reused.alt == "Override"


@pytest.mark.parametrize(
    "image",
    [
        "data:image/svg+xml;base64,PHN2Zy8+",
        "data:text/html;base64,PHN2Zy8+",
        "data:image/png;base64,!!!!",
        "data:image/png;base64,YQ=",
        "data:image/png;base64,/9j/AAAA",
        "https://example.com/image.png",
    ],
)
@pytest.mark.asyncio
async def test_relay_rejects_unsafe_or_malformed_image(
    main_send: AsyncMock, image: str
) -> None:
    with pytest.raises(ValueError):
        await PluginWsRelay("demo", "Demo").send_error("Error", image=image)
    main_send.assert_not_awaited()


def test_image_size_limit_holds_for_bytes_path_and_data_url(tmp_path: Path) -> None:
    raw = _image_bytes("PNG").ljust(MAX_PLUGIN_WS_IMAGE_BYTES + 1, b"\x00")
    path = tmp_path / "oversized.png"
    path.write_bytes(raw)
    data_url = f"data:image/png;base64,{base64.b64encode(raw).decode()}"
    with pytest.raises(ValueError, match="2 MiB"):
        PluginWsImage.from_bytes(raw, mime_type="image/png")
    with pytest.raises(ValueError, match="2 MiB"):
        PluginWsImage.from_path(path)
    with pytest.raises(ValueError, match="2 MiB"):
        PluginWsImage.from_data_url(data_url)
    with pytest.raises(ValueError):
        PluginWsImage.from_bytes(b"<svg/>", mime_type="image/svg+xml")


def test_reconnect_delivers_new_messages_without_replaying_offline_messages() -> None:
    app = FastAPI()
    app.include_router(router)
    app.state.background_status = "ready"
    relay = PluginWsRelay("demo", "Demo")
    with TestClient(app) as client:
        assert client.portal is not None
        send = client.portal.call
        with client.websocket_connect("/api/core/ws") as socket:
            assert send(relay.send_completed, "before disconnect")
            assert socket.receive_json()["data"]["content"] == "before disconnect"
        assert send(MainConnection.wait_until_disconnected)
        assert send(relay.send_failed, "while offline") is False
        with client.websocket_connect("/api/core/ws") as socket:
            assert send(relay.send_completed, "after reconnect")
            assert socket.receive_json()["data"]["content"] == "after reconnect"
