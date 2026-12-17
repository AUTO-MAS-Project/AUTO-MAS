from unittest.mock import AsyncMock

import pytest

from app.services.common.update import transport


@pytest.mark.asyncio
async def test_mirror_version_query_never_sends_cdk(monkeypatch):
    request = AsyncMock(return_value={"data": {"version_name": "0.68.0-alpha.1"}})
    monkeypatch.setattr(transport, "request_mirror_resource", request)
    params = {"channel": "alpha"}
    assert (
        await transport.query_mirror_version("BGI", params=params) == "0.68.0-alpha.1"
    )
    assert request.await_args.kwargs["params"] == {"channel": "alpha"}
    assert params == {"channel": "alpha"}


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["cdk", "CDK", " cdk "])
async def test_mirror_version_query_rejects_cdk_before_network(monkeypatch, key):
    request = AsyncMock()
    monkeypatch.setattr(transport, "request_mirror_resource", request)
    with pytest.raises(ValueError, match="CDK"):
        await transport.query_mirror_version("BGI", params={key: "secret"})
    request.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("data", [None, {}, {"version_name": ""}, {"version_name": 1}])
async def test_mirror_version_query_rejects_missing_version(monkeypatch, data):
    request = AsyncMock(return_value={"data": data})
    monkeypatch.setattr(transport, "request_mirror_resource", request)
    with pytest.raises(RuntimeError, match="版本号"):
        await transport.query_mirror_version("BGI", params={"channel": "alpha"})


@pytest.mark.asyncio
async def test_mirror_download_authorization_is_explicit(monkeypatch):
    payload = {"data": {"version_name": "0.68.0", "url": "https://example.test/zip"}}
    request = AsyncMock(return_value=payload)
    monkeypatch.setattr(transport, "request_mirror_resource", request)
    params = {"channel": "stable"}
    assert (
        await transport.authorize_mirror_download("BGI", cdk=" key ", params=params)
        == payload
    )
    assert request.await_args.kwargs["params"] == {"channel": "stable", "cdk": "key"}
    assert params == {"channel": "stable"}
    request.reset_mock()
    with pytest.raises(ValueError, match="CDK"):
        await transport.authorize_mirror_download("BGI", cdk="", params=params)
    with pytest.raises(ValueError, match="CDK"):
        await transport.authorize_mirror_download("BGI", cdk="key", params={"cdk": "x"})
    request.assert_not_awaited()
