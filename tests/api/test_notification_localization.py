"""由设置页的真实路由验证通知；仅替换 Webhook 最后一跳 HTTP。"""

import json
from dataclasses import fields
from string import Formatter
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from app.api import setting
from app.core import Notify
from app.core.i18n import LOCALE_FILES
from app.core.notify.channels.webhook.transport import Sender
from app.core.notify.notification_text import (
    DEFAULT_TEXT,
    LOCALE_TEXT,
    NotificationText,
)
from app.core.notify.transport import Notification
from app.models.notification.channel import DispatchResult, HttpDependencies

WEBHOOK = {
    "data": {
        "Info": {"Name": "值班群", "Enabled": False},
        "Data": {
            "Url": "https://example.org/hook",
            "Template": '{"title":"{title}","msg":"{content}","tag":"保持原文"}',
        },
    }
}
EXPECTED = {
    "zh-CN": ("AUTO-MAS Webhook测试", "这是一条测试消息", "AUTO-MAS测试通知", "全局"),
    "en-US": (
        "AUTO-MAS Webhook Test",
        "If you received",
        "AUTO-MAS Test Notification",
        "Global",
    ),
    "ja-JP": (
        "AUTO-MAS Webhook テスト",
        "このメッセージが届いていれば",
        "AUTO-MAS テスト通知",
        "全体",
    ),
    "zh-TW": (
        "AUTO-MAS Webhook 測試",
        "如果您收到這則訊息",
        "AUTO-MAS 測試通知",
        "全域",
    ),
    "de-DE": (
        "AUTO-MAS Webhook-Test",
        "Wenn Sie diese Nachricht",
        "AUTO-MAS Testbenachrichtigung",
        "Global:",
    ),
    "sv-SE": (
        "AUTO-MAS-webhooktest",
        "Om du fick det här",
        "Testavisering från AUTO-MAS",
        "Globalt:",
    ),
}


@pytest.fixture
def settings_client(monkeypatch):
    app = FastAPI()
    app.include_router(setting.router)
    sent = []
    response: httpx.Response | None = None

    def receive(request):
        assert response is not None
        sent.append(json.loads(request.content))
        return response

    sender = Sender(
        HttpDependencies(
            read_proxy=lambda: None,
            http_factory=lambda **_: httpx.AsyncClient(
                transport=httpx.MockTransport(receive)
            ),
            logger=setting.logger,
        )
    )
    transport = Notification(SimpleNamespace(sender=lambda *_args, **_kw: sender))
    monkeypatch.setitem(Notify.__dict__, "_transport", transport)

    async def post(endpoint="webhook/test", *, reply=None):
        nonlocal response
        response = reply if reply is not None else httpx.Response(200)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"Accept-Language": "ja-JP"},
        ) as client:
            result = await client.post(f"/api/setting/{endpoint}", json=WEBHOOK)
        assert result.status_code == 200, result.text
        return result.json()

    return post, sent


def test_catalogs_cover_registered_ui_languages_and_template_fields():
    assert LOCALE_TEXT.keys() == LOCALE_FILES.keys() == EXPECTED.keys()
    for locale, text in LOCALE_TEXT.items():
        for f in fields(NotificationText):
            parts = list(Formatter().parse(getattr(text, f.name)))
            source_parts = list(Formatter().parse(getattr(DEFAULT_TEXT, f.name)))
            assert sorted(p for _, p, _, _ in parts if p) == sorted(
                p for _, p, _, _ in source_parts if p
            ), (locale, f.name)


@pytest.mark.asyncio
@pytest.mark.parametrize("locale", EXPECTED)
async def test_webhook_localizes_delivered_body(
    isolated_app_paths, settings_client, locale
):
    preferences = isolated_app_paths.config_path / "frontend_config.json"
    preferences.write_text(json.dumps({"language": locale}), encoding="utf-8")
    post, sent = settings_client
    info = await post()
    assert info["code"] == 200
    title, body_prefix, _, _ = EXPECTED[locale]
    assert sent[-1]["title"] == title
    assert sent[-1]["msg"].startswith(body_prefix)
    assert sent[-1]["tag"] == "保持原文"

    result = await post(reply=httpx.Response(429))
    assert result["code"] == 500 and "HTTP 429" in result["message"]
    result = await post(
        reply=httpx.Response(200, json={"errcode": 1, "errmsg": "保留在日志"})
    )
    assert result["code"] == 500 and "保留在日志" not in result["message"]
    if locale != "zh-CN":
        assert result["message"] == LOCALE_TEXT[locale].rejected


@pytest.mark.asyncio
async def test_missing_unknown_or_broken_preference_keeps_legacy_text(
    isolated_app_paths, settings_client
):
    preferences = isolated_app_paths.config_path / "frontend_config.json"
    post, sent = settings_client
    preferences.write_text('{"language":"en-US"}', encoding="utf-8")
    assert (await post())["code"] == 200
    assert sent[-1]["title"] == EXPECTED["en-US"][0]
    preferences.unlink()
    for data in (
        None,
        b"{",
        b"[]",
        b'{"language":[]}',
        b'{"language":"xx-XX"}',
        b"\xff",
    ):
        if data is not None:
            preferences.write_bytes(data)
        assert (await post())["code"] == 200
        assert sent[-1] == {
            "title": "AUTO-MAS Webhook测试",
            "msg": "这是一条测试消息，如果您收到此消息，说明Webhook配置正确！",
            "tag": "保持原文",
        }
    assert (await post(reply=httpx.Response(429)))[
        "message"
    ] == "Webhook测试失败: [值班群] HTTP 429"


@pytest.mark.asyncio
@pytest.mark.parametrize("locale", EXPECTED)
async def test_global_test_preserves_channel_name_in_feedback(
    isolated_app_paths, settings_client, monkeypatch, locale
):
    (isolated_app_paths.config_path / "frontend_config.json").write_text(
        json.dumps({"language": locale}), encoding="utf-8"
    )
    post, _ = settings_client
    results = iter(
        [
            DispatchResult(),
            DispatchResult(attempted=1, succeeded=("全局 Webhook 全局测试",)),
            DispatchResult(attempted=1, failed=("全局 Webhook 全局测试",)),
        ]
    )

    async def dispatch(payload, targets):
        assert payload.title == EXPECTED[locale][2]
        assert not payload.append_signature
        return next(results)

    monkeypatch.setattr(Notify, "dispatch", dispatch)
    monkeypatch.setattr(Notify, "global_target", lambda **_: None)
    no_target = await post("test_notify")
    assert (
        no_target["code"] == 400
        and no_target["message"] == LOCALE_TEXT[locale].test_no_target
    )
    accepted, failed = await post("test_notify"), await post("test_notify")
    assert (accepted["code"], failed["code"]) == (200, 500)
    for result in (accepted, failed):
        assert result["message"].endswith(f"{EXPECTED[locale][3]} Webhook 全局测试")
