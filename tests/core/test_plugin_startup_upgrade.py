"""历史升级只能接手已就绪的专项，不能在启动进程中改动插件环境。"""

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.core import Config, Plugin
from app.core.business_readiness import BusinessStartupError
from app.core.config.upgrade import activate_adapter_plugins
from app.models.config import PluginRecord


@pytest.mark.asyncio
async def test_outdated_adapter_blocks_takeover_without_installing(
    tmp_path, monkeypatch
):
    record = PluginRecord.build(
        uid=uuid4(),
        payload={
            "info": {
                "plugin_name": "maa_adapter",
                "package_name": "auto-mas-maa-adapter",
                "import_name": "maa_adapter",
                "source": "installed",
                "version": "0.0.1",
                "enabled": True,
            }
        },
    )
    await record.activate()
    record._project_dir = tmp_path
    (tmp_path / "maa_adapter").mkdir()
    monkeypatch.setattr(
        type(Config.plugin_registry), "by_name", lambda self, name: record
    )
    install = AsyncMock()
    load = AsyncMock()
    monkeypatch.setattr(Plugin, "install", install, raising=False)
    monkeypatch.setattr(Plugin, "load", load)

    with pytest.raises(BusinessStartupError) as raised:
        await activate_adapter_plugins({"maa_adapter": "auto-mas-maa-adapter"})

    assert raised.value.code == "BUSINESS_REQUIRED_PLUGIN_MISSING"
    assert [
        (item.plugin_name, item.reason, item.installed_version)
        for item in raised.value.missing
    ] == [("maa_adapter", "version_mismatch", "0.0.1")]
    install.assert_not_called()
    load.assert_not_called()


@pytest.mark.asyncio
async def test_missing_package_beats_disabled_record_reason(monkeypatch):
    """缺包且旧登记为停用时应报 not_installed，避免误导用户以为只需启用。"""
    record = PluginRecord.build(
        uid=uuid4(),
        payload={
            "info": {
                "plugin_name": "maa_adapter",
                "package_name": "auto-mas-maa-adapter",
                "import_name": "maa_adapter",
                "source": "installed",
                "version": "0.2.0",
                "enabled": False,
                "auto_registered": False,
                "code_drift": "package_removed",
            }
        },
    )
    await record.activate()
    record._project_dir = None
    monkeypatch.setattr(
        type(Config.plugin_registry), "by_name", lambda self, name: record
    )

    with pytest.raises(BusinessStartupError) as raised:
        await activate_adapter_plugins({"maa_adapter": "auto-mas-maa-adapter"})

    assert raised.value.code == "BUSINESS_REQUIRED_PLUGIN_MISSING"
    assert [(item.plugin_name, item.reason) for item in raised.value.missing] == [
        ("maa_adapter", "not_installed")
    ]
