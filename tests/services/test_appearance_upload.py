import io
import json
from unittest.mock import AsyncMock
from zipfile import ZipFile

import pytest
from PIL import Image

from app.services.common.config_center import (
    APPEARANCE_CATEGORIES,
    PROJECT_KEY,
    ConfigCenterClient,
    ConfigCenterError,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize(
    ("default_image", "file_id"),
    [(None, None), (b"\x89PNG\r\n\x1a\n", 42)],
    ids=["missing-default", "broken-image"],
)
async def test_theme_with_menu_icons_requires_valid_default(
    tmp_path, monkeypatch, file_id, default_image, version
):
    package = tmp_path / "theme.zip"
    image = io.BytesIO()
    Image.new("RGB", (24, 24)).save(image, format="PNG")
    menu_icons = {"home": "assets/home.png"}
    with ZipFile(package, "w") as archive:
        if default_image is not None:
            menu_icons["default"] = "assets/default.png"
            archive.writestr(menu_icons["default"], default_image)
        style = {"tokens": {"colorPrimary": "#123456"}}
        modes = (
            {"mode": "light", **style, "menuIcons": menu_icons}
            if version == 1
            else {
                "variants": {"light": style, "dark": {**style, "menuIcons": menu_icons}}
            }
        )
        archive.writestr(
            "theme.json",
            json.dumps(
                {
                    "formatVersion": version,
                    "id": "test-theme",
                    "preview": "assets/home.png",
                    "name": "Test theme",
                    **modes,
                }
            ),
        )
        archive.writestr("assets/home.png", image.getvalue())

    client = ConfigCenterClient()
    request = AsyncMock(side_effect=AssertionError("不应向分享站发起请求"))
    monkeypatch.setattr(client, "_request", request)
    monkeypatch.setattr(client, "_require_token", lambda: "test-token")

    with pytest.raises(
        ConfigCenterError, match=r"menuIcons\.default|默认菜单图标无法解码"
    ) as error:
        await client.upload_appearance(
            zip_path=str(package),
            display_name="Test theme",
            description="",
            change_note="",
            file_id=file_id,
        )

    assert error.value.status_code == 400
    request.assert_not_awaited()


@pytest.mark.asyncio
async def test_dual_mode_upload_keeps_one_package(tmp_path, monkeypatch):
    package = tmp_path / "theme.zip"
    manifest = {
        "formatVersion": 2,
        "id": "dual-theme",
        "name": "Test theme",
        "variants": {
            "light": {"tokens": {"colorPrimary": "#123456"}},
            "dark": {"tokens": {"colorPrimary": "#abcdef"}},
        },
    }
    with ZipFile(package, "w") as archive:
        archive.writestr("theme.json", json.dumps(manifest))

    client = ConfigCenterClient()
    monkeypatch.setattr(client, "_require_token", lambda: "test-token")
    monkeypatch.setattr(client, "_save_appearance_upload", AsyncMock())
    monkeypatch.setattr(
        client,
        "_request",
        AsyncMock(
            return_value={
                "project_key": PROJECT_KEY,
                "category_key": APPEARANCE_CATEGORIES["theme"],
            }
        ),
    )
    upload = AsyncMock(return_value={"id": 42, "version": {"version_no": 2}})
    monkeypatch.setattr(client, "upload_file_version", upload)
    result = await client.upload_appearance(
        zip_path=str(package),
        display_name="Test theme",
        description="",
        change_note="",
        file_id=42,
        cover_mode="inherit",
    )
    assert result["appearanceId"] == "dual-theme"
    assert upload.await_args.kwargs["content"] == package.read_bytes()
