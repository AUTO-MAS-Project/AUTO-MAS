from types import SimpleNamespace

import pytest


@pytest.mark.asyncio
async def test_activity_reports_unreadable_dpapi_without_contacting_provider(
    monkeypatch,
):
    from app.core.community.activity import CommunityActivityOperations
    from app.tools.common.community.activity import provider

    # 旧 Windows 配置层在当前账户解密失败时会返回有前缀的原值。
    group = SimpleNamespace(Enabled=True, Name="用户", SklandToken="DPAPI:unreadable")
    operations = CommunityActivityOperations()
    monkeypatch.setattr(
        operations,
        "_selected_accounts",
        lambda _: (("account", SimpleNamespace(GameSignAccount=group)),),
    )

    def unexpected_provider(**kwargs):
        pytest.fail("不应使用密文查询社区便笺")

    monkeypatch.setattr(provider, "CommunityActivityProvider", unexpected_provider)
    snapshots = await operations.collect_configured_community_activity(proxy="")
    assert snapshots
    assert all(
        s.platform == "森空岛"
        and s.reason == "社区凭据无法读取"
        and s.status == "failed"
        for s in snapshots
    )
