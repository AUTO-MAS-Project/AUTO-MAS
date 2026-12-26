"""宿主自己的 GitHub 请求仍使用配置代理，缓存和公开日历源不扩大代理范围。"""

import hashlib
from io import BytesIO
from unittest.mock import AsyncMock, patch
from zipfile import ZipFile

import httpx
import pytest

from app.tools.common import game_calendar
from app.utils.common import hpatchz


@pytest.mark.asyncio
async def test_cold_hpatchz_fetch_uses_proxy_and_warm_cache_is_local(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(hpatchz, "_HPATCHZ_MEMBER", "windows64/hpatchz.exe")
    archive = BytesIO()
    with ZipFile(archive, "w") as zip_file:
        zip_file.writestr(hpatchz._HPATCHZ_MEMBER, b"fixture, not an executable")
    payload = archive.getvalue()
    monkeypatch.setattr(hpatchz, "_HPATCHZ_CACHE_DIR", tmp_path)
    monkeypatch.setattr(hpatchz.update_native, "HPATCHZ_FILENAME", "hpatchz.exe")
    monkeypatch.setattr(
        hpatchz, "_HPATCHZ_ZIP_SHA256", hashlib.sha256(payload).hexdigest()
    )
    proxy = httpx.Proxy("http://127.0.0.1:12450")
    response = httpx.Response(
        200, content=payload, request=httpx.Request("GET", hpatchz._HPATCHZ_URL)
    )
    with patch.object(httpx, "AsyncClient") as client:
        get = AsyncMock(return_value=response)
        client.return_value.__aenter__.return_value.get = get
        result = await hpatchz.ensure_hpatchz(proxy=proxy)
        assert client.call_args.kwargs["proxy"] is proxy
        get.assert_awaited_once_with(hpatchz._HPATCHZ_URL)
        assert result.read_bytes() == b"fixture, not an executable"
        assert await hpatchz.ensure_hpatchz(proxy=proxy) == result
        assert client.call_count == 1


@pytest.mark.asyncio
async def test_reverse1999_uses_proxy_but_sra_uses_own_route(monkeypatch):
    proxy = httpx.Proxy("http://127.0.0.1:12450")
    response = httpx.Response(
        200,
        json={"v1": {"activity": {"combat": {"name": "fixture"}}}},
        request=httpx.Request("GET", game_calendar.REVERSE1999_URL),
    )
    fetch_sra = AsyncMock(return_value={"activities": []})
    monkeypatch.setattr(game_calendar, "fetch_sra_activities", fetch_sra)
    with patch.object(httpx, "AsyncClient") as client:
        client.return_value.__aenter__.return_value.get = AsyncMock(
            return_value=response
        )
        result = await game_calendar.fetch_calendar_activities("", proxy=proxy)
        assert result and result[0]["name"] == "fixture"
        assert client.call_args.kwargs["proxy"] is proxy
        assert await game_calendar.fetch_calendar_activities("ak", proxy=proxy) == []
        fetch_sra.assert_awaited_once_with("ak")
        assert client.call_count == 1
