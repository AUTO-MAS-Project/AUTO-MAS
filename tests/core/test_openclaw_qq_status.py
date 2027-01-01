"""QQ 官方机器人凭据被平台拒绝时的状态与日志回归。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import websockets.exceptions

from app.core.notify.channels.openclaw_qq import transport
from app.models.notification.channel import (
    NotificationDeliveryError,
    QQSessionDependencies,
)

APP_ID = "1905743569"
CLIENT_SECRET = "test-secret"


def build_sender(values=None) -> transport.Sender:
    config = (
        values
        if values is not None
        else {
            "IfOpenClawQQ": True,
            "OpenClawQQAppId": APP_ID,
            "OpenClawQQClientSecret": CLIENT_SECRET,
            "OpenClawQQTargetOpenId": "owner",
            "OpenClawQQTargetType": "c2c",
            "OpenClawQQGroupOpenIds": [],
            "OpenClawQQRejectedGroupOpenIds": [],
        }
    )
    return transport.Sender(
        QQSessionDependencies(
            config=SimpleNamespace(get=config.__getitem__),
            read_proxy=lambda: None,
            http_factory=Mock(side_effect=AssertionError("unexpected HTTP client")),
            websocket_connect=Mock(side_effect=AssertionError("unexpected gateway")),
        )
    )


@pytest.mark.asyncio
async def test_access_token_rejection_is_configuration_error_with_code(monkeypatch):
    sender = build_sender()

    async def reject_token(*args, **kwargs):
        return {"code": 100016, "message": "invalid appid or secret"}

    monkeypatch.setattr(sender, "_request_json", reject_token)
    with pytest.raises(NotificationDeliveryError) as error:
        await sender._ensure_access_token(APP_ID, "bad-secret")

    assert error.value.kind == "configuration"
    assert error.value.retryable is False
    assert "100016" in str(error.value)
    assert "invalid appid or secret" in str(error.value)


@pytest.mark.asyncio
async def test_unknown_token_business_error_remains_retryable(monkeypatch):
    sender = build_sender()

    async def busy_token(*args, **kwargs):
        return {"code": 99999, "message": "temporary unavailable"}

    monkeypatch.setattr(sender, "_request_json", busy_token)
    with pytest.raises(NotificationDeliveryError) as error:
        await sender._ensure_access_token(APP_ID, CLIENT_SECRET)

    assert error.value.kind == "rejected"
    assert error.value.retryable is True
    assert "99999" in str(error.value)


@pytest.mark.asyncio
async def test_gateway_credential_rejection_sets_error_status_and_log_detail(
    monkeypatch,
):
    sender = build_sender()
    warnings: list[str] = []
    monkeypatch.setattr(transport, "logger", SimpleNamespace(warning=warnings.append))
    monkeypatch.setattr(transport, "GATEWAY_RECONNECT_DELAYS", (60,))

    async def reject_token(*args, **kwargs):
        return {"code": 100016, "message": "invalid appid or secret"}

    monkeypatch.setattr(sender, "_request_json", reject_token)
    await sender._start_gateway(APP_ID, "bad-secret")
    try:
        for _ in range(50):
            await asyncio.sleep(0.005)
            if sender.status().state == "error":
                break

        state = sender.status()
        assert state.state == "error"
        assert state.connected is False
        assert state.error_code == "invalid_credentials"
        assert "100016" in state.message
        assert "invalid appid or secret" in state.message
        assert "重置 AppSecret" in state.message
        assert warnings
        assert "NotificationDeliveryError" in warnings[0]
        assert "100016" in warnings[0]
        assert "invalid appid or secret" in warnings[0]
    finally:
        await sender._stop_gateway()


@pytest.mark.asyncio
async def test_status_remains_connected_capable_without_credential_error():
    sender = build_sender()

    state = sender.status()

    assert state.connected is True
    assert state.state == "connecting"
    assert state.error_code == ""


@pytest.mark.asyncio
async def test_status_reports_unbound_when_credentials_missing():
    sender = build_sender(
        {
            "IfOpenClawQQ": False,
            "OpenClawQQAppId": "",
            "OpenClawQQClientSecret": "",
            "OpenClawQQTargetOpenId": "",
            "OpenClawQQTargetType": "c2c",
            "OpenClawQQGroupOpenIds": [],
            "OpenClawQQRejectedGroupOpenIds": [],
        }
    )

    state = sender.status()

    assert state.connected is False
    assert state.state == "disconnected"
    assert state.error_code == ""
