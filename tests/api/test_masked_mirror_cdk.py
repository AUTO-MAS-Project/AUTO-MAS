from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.config.fields.hints import UI_MASKED_VALUE


@pytest.mark.asyncio
@pytest.mark.parametrize("entrypoint", ["setting", "plugin"])
async def test_masked_cdk_does_not_query_mirror(monkeypatch, entrypoint):
    from app.api import setting
    from app.services.common.update import transport

    request = AsyncMock(return_value={"data": {"version_name": "1.0"}})
    monkeypatch.setattr(transport, "request_mirror_resource", request)
    monkeypatch.setattr(
        setting,
        "Config",
        SimpleNamespace(
            setting=SimpleNamespace(Update=SimpleNamespace(Channel="stable")),
            proxy=None,
        ),
    )
    cdk = f" {UI_MASKED_VALUE} "
    if entrypoint == "setting":
        response = await setting.query_setting_mirror_cdk(
            setting.SettingMirrorCdkIn(cdk=cdk)
        )
        status = response.data.status
    else:
        status = (
            await transport.query_mirror_cdk_status("MAA", cdk=cdk, channel="stable")
        ).status
    request.assert_not_awaited()
    assert status == "error"
