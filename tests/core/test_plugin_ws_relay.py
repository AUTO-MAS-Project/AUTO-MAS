"""插件消息经宿主主连接送达界面的公开契约。"""

import base64
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from app.core.plugin.manager import _PluginManager
from app.core.ws import MainConnection
from app.models.config import PluginRecord
from app.models.notification import NotificationImage
from app.models.schema import WSEnvelope
from app.plugin.base import BasePlugin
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


@pytest.mark.parametrize(
    ("format", "mime_type", "source"),
    [
        ("PNG", "image/png", "bytes"),
        ("JPEG", "image/jpeg", "path"),
        ("WEBP", "image/webp", "data_url"),
        ("GIF", "image/gif", "notification"),
    ],
)
@pytest.mark.asyncio
async def test_relay_sends_validated_image(
    tmp_path: Path, main_send: AsyncMock, format: str, mime_type: str, source: str
) -> None:
    raw = _image_bytes(format)
    data_url = f"data:{mime_type};base64,{base64.b64encode(raw).decode()}"
    alt = None
    image: PluginWsImage | NotificationImage | Path | str
    if source == "bytes":
        image = PluginWsImage.from_bytes(raw, mime_type=mime_type)
    elif source == "path":
        image = tmp_path / "attachment"
        image.write_bytes(raw)
    elif source == "data_url":
        image = data_url
    else:
        alt = "运行截图"
        image = NotificationImage(
            id="screenshot", data=raw, mime_type=mime_type, alt=alt
        )
    relay = PluginWsRelay(plugin_id="demo", default_project_name="Demo")
    assert await relay.send_completed("Done", image=image)
    assert main_send.await_args.args[0]["data"]["image"] == {
        "mimeType": mime_type,
        "dataUrl": data_url,
        "alt": alt,
    }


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


@pytest.mark.parametrize(
    ("project_name", "content", "error_field"),
    [
        (" ", "Done", "projectName"),
        ("Demo", " ", "content"),
        ("Demo", "a" * 2001, "content"),
    ],
    ids=["empty-project", "empty-content", "oversized-content"],
)
@pytest.mark.asyncio
async def test_relay_rejects_invalid_text_before_sending(
    main_send: AsyncMock, project_name: str, content: str, error_field: str
) -> None:
    with pytest.raises(ValueError, match=error_field):
        await PluginWsRelay("demo", "Demo").send_failed(
            content, project_name=project_name
        )
    main_send.assert_not_awaited()


@pytest.mark.asyncio
async def test_manager_binds_relay_before_on_enable(
    isolated_app_paths, main_send: AsyncMock
) -> None:
    class Plugin(BasePlugin):
        async def on_enable(self) -> None:
            await self.ws_relay.send_completed("Enabled")

    with pytest.raises(RuntimeError, match="插件未绑定 WebSocket 转接入口"):
        _ = Plugin().ws_relay

    record = PluginRecord.build(
        info={
            "plugin_name": "demo",
            "state": "disabled",
            "display_name_i18n": {"en": "Demo project"},
        }
    )
    await record.activate()
    record._plugin_cls = Plugin
    manager = _PluginManager()
    try:
        await manager.enable(record)
        envelopes = [call.args[0] for call in main_send.await_args_list]
        notice = next(
            envelope for envelope in envelopes if envelope["type"] == "plugin.message"
        )
        assert notice["data"]["pluginId"] == "demo"
        assert notice["data"]["projectName"] == "Demo project"
        assert notice["data"]["content"] == "Enabled"
    finally:
        await manager.disable(record)
