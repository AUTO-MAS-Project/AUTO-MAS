import pytest

from app.config.fields.hints import UI_MASKED_VALUE


@pytest.mark.asyncio
async def test_masked_cdk_does_not_query_mirror(monkeypatch):
    from app.api import setting

    async def unexpected_query(*args, **kwargs):
        pytest.fail("凭据占位符不能发送至 Mirror 酱")

    monkeypatch.setattr(
        setting._service_update_transport, "query_mirror_cdk_status", unexpected_query
    )
    response = await setting.query_setting_mirror_cdk(
        setting.SettingMirrorCdkIn(cdk=UI_MASKED_VALUE)
    )
    assert response.data.status == "error"
