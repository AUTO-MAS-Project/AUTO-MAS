"""验证插件中心带语言参数时能序列化真实配置条目。"""

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.plugin import router
from app.config import ConfigCollection
from app.core import Config
from app.models.config import PluginMeta, PluginRecord, PluginRegistryCollection


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("locale", "alias", "language"),
    [
        ("zh-TW", "zh_TW", "繁體"),
        ("ja-JP", "ja", "日本語"),
        ("de-DE", "de_DE", "Deutsch"),
        ("sv-SE", "sv", "Svenska"),
    ],
)
async def test_localized_plugin_catalog_and_registry(
    monkeypatch, locale, alias, language
):
    catalog = ConfigCollection[PluginMeta].build([PluginMeta])
    registry = PluginRegistryCollection.build()
    await catalog.activate()
    await registry.activate()
    localized = {
        "plugin_name": "locale_example",
        "package_name": "locale-example",
        "source": "installed",
        "display_name_i18n": {"zh-CN": "简体名称", locale: language},
        "description_i18n": {"zh_CN": "简体说明", alias: language},
        "tags_i18n": {"zh-CN": ["工具"], locale: [language]},
    }
    fallback = {
        "plugin_name": "locale_fallback",
        "package_name": "locale-fallback",
        "source": "installed",
        "display_name_i18n": {"en-US": "English name", "zh_CN": "简体名称"},
        "description_i18n": {"en": "English description"},
        "tags_i18n": {"en-US": ["Tools"], "zh-CN": ["工具"]},
    }
    for info in (localized, fallback):
        catalog.add(
            PluginMeta,
            payload={"info": {k: v for k, v in info.items() if k != "source"}},
        )
        registry.add(PluginRecord, payload={"info": info})
    await catalog.commit()
    await registry.commit()
    monkeypatch.setattr(Config, "plugin_catalog", catalog)
    monkeypatch.setattr(Config, "plugin_registry", registry)
    app = FastAPI()
    app.include_router(router)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        for path in ("/api/plugin_catalog/get", "/api/plugin_registry/get"):
            response = await client.post(path, params={"locale": locale}, json={})
            response.raise_for_status()
            body = response.json()
            assert body["code"] == 200, body
            entries = {
                entry["info"]["plugin_name"]: entry["info"]
                for entry in body["data"].values()
            }
            assert set(entries) == {"locale_example", "locale_fallback"}
            explicit = entries["locale_example"]
            assert explicit["display_name"] == language
            assert explicit["description"] == language
            assert explicit["tags"] == [language]
            simplified = entries["locale_fallback"]
            assert simplified["display_name"] == (
                "简体名称" if locale == "zh-TW" else "English name"
            )
            assert simplified["description"] == "English description"
            assert simplified["tags"] == (["工具"] if locale == "zh-TW" else ["Tools"])
