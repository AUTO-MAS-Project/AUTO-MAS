"""验证插件中心带语言参数时能序列化真实配置条目。"""

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.plugin import router
from app.config import ConfigCollection
from app.core import Config
from app.models.config import PluginMeta, PluginRecord, PluginRegistryCollection


@pytest.mark.asyncio
async def test_traditional_chinese_plugin_catalog_and_registry(monkeypatch):
    catalog = ConfigCollection[PluginMeta].build([PluginMeta])
    registry = PluginRegistryCollection.build()
    await catalog.activate()
    await registry.activate()
    localized = {
        "plugin_name": "locale_example",
        "package_name": "locale-example",
        "source": "installed",
        "display_name_i18n": {"zh-CN": "简体名称", "zh-TW": "繁體名稱"},
        "description_i18n": {"zh_CN": "简体说明", "zh_TW": "繁體說明"},
        "tags_i18n": {"zh-CN": ["工具"], "zh-TW": ["實用"]},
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
            response = await client.post(path, params={"locale": "zh-TW"}, json={})
            response.raise_for_status()
            body = response.json()
            assert body["code"] == 200, body
            entries = {
                entry["info"]["plugin_name"]: entry["info"]
                for entry in body["data"].values()
            }
            assert set(entries) == {"locale_example", "locale_fallback"}
            explicit = entries["locale_example"]
            assert explicit["display_name"] == "繁體名稱"
            assert explicit["description"] == "繁體說明"
            assert explicit["tags"] == ["實用"]
            simplified = entries["locale_fallback"]
            assert simplified["display_name"] == "简体名称"
            assert simplified["description"] == "English description"
            assert simplified["tags"] == ["工具"]
            response = await client.post(path, params={"locale": "ja-JP"}, json={})
            response.raise_for_status()
            japanese = response.json()
            assert japanese["code"] == 200, japanese
            info = next(
                row["info"]
                for row in japanese["data"].values()
                if row["info"]["plugin_name"] == "locale_fallback"
            )
            assert info["display_name"] == "English name"
            assert info["description"] == "English description"
            assert info["tags"] == ["Tools"]
