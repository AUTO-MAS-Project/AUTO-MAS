"""验证旧资源目录缺少繁中词表时，语言 HTTP 接口仍能提供回退资源。"""

import json

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api import i18n as i18n_api
from app.core.i18n import LOCALE_FILES, PluginResourceManager


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("target", "plugin_filename"),
    [("zh-TW", "zh-TW.json"), ("de-DE", "de_DE.json"), ("sv-SE", "sv.json")],
)
async def test_optional_localized_catalog(
    monkeypatch, tmp_path, target, plugin_filename
):
    core = tmp_path / "core"
    plugin = tmp_path / "plugin"
    core.mkdir()
    plugin.mkdir()
    for locale, name in LOCALE_FILES.items():
        if locale != target:
            (core / name).write_text(
                json.dumps({"core.label": locale}), encoding="utf-8"
            )
    manager = PluginResourceManager(core)
    monkeypatch.setattr(i18n_api, "I18n", manager)
    app = FastAPI()
    app.include_router(i18n_api.router)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:

        async def get(path, **params):
            response = await client.get(f"/api/i18n/{path}", params=params)
            response.raise_for_status()
            body = response.json()
            assert body["code"] == 200, body
            return body["data"]

        initial = await get("locales")
        assert target in initial["available"]
        assert (await get("messages", locale="en-US"))["messages"]["core"][
            "label"
        ] == "en-US"
        assert (await get("messages", locale="zh-CN"))["messages"]["core"][
            "label"
        ] == "zh-CN"
        missing = await get("messages", locale=target)
        assert missing["messages"] == {}
        assert missing["revision"] == initial["revision"]

        (plugin / plugin_filename).write_text(
            json.dumps({"plugins.example.label": "插件译文"}), encoding="utf-8"
        )
        manager.set_plugin_sources({"example": plugin})
        plugin_only = await get("messages", locale=target)
        assert plugin_only["messages"] == {
            "plugins": {"example": {"label": "插件译文"}}
        }

        catalog = core / LOCALE_FILES[target]
        catalog.write_text(json.dumps({"core.label": "宿主译文"}), encoding="utf-8")
        restored = await get("messages", locale=target)
        assert restored["messages"] == {
            "core": {"label": "宿主译文"},
            "plugins": {"example": {"label": "插件译文"}},
        }
        assert restored["revision"] != plugin_only["revision"]

        catalog.unlink()
        assert await get("messages", locale=target) == plugin_only

        # 简中是必要的源词表，遗失它不能被当成正常回退。
        (core / LOCALE_FILES["zh-CN"]).unlink()
        assert (await client.get("/api/i18n/locales")).json()["code"] == 500
