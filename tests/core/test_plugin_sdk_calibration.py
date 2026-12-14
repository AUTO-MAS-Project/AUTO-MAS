"""用实际宿主复核 SDK 契约样例。"""

import json

import pytest
from auto_mas_core import BasePlugin

from app.core.config.upgrade import prepare_plugin_documents
from app.plugin.calls import CallGate
from app.plugin.errors import PluginError
from app.plugin.frontend import MountedFrontend
from app.plugin.services import ServiceRegistry


def test_required_host_service_call():
    services = ServiceRegistry()
    consumer = BasePlugin()
    consumer.bind_services(services)
    services.register("host.probe", str.upper, owner="host")
    assert consumer.services.require("host.probe")("ready") == "READY"
    services.unregister_owner("host")
    with pytest.raises(PluginError, match="host.probe"):
        consumer.services.require("host.probe")


def test_config_contract_preserves_legacy_adapter_data(tmp_path):
    document = tmp_path / "ScriptConfig.json"
    uid = "8a955e91-c621-482f-99bd-b29e9ebed50f"
    document.write_text(
        json.dumps(
            {
                "instances": [{"uid": uid, "type": "MaaPluginConfig"}],
                uid: {"Info": {"Name": "Existing"}, "users": {"instances": []}},
            }
        )
    )
    prepare_plugin_documents(tmp_path)
    converted = json.loads(document.read_text(encoding="utf-8"))
    assert converted["instances"] == [{"uid": uid, "type": "MaaConfig"}]
    assert converted[uid]["Info"]["Name"] == "Existing"


def test_frontend_mount_enforces_script_ownership(tmp_path):
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "panel.js").write_text("void 0")
    (ui / "manifest.json").write_text(
        json.dumps(
            {
                "manifestVersion": 1,
                "pages": {"script": {"web": {"entry": "panel.js", "panelApi": 2}}},
                "bindings": [{"surface": "script", "scriptType": "sample"}],
            }
        )
    )
    owned = MountedFrontend.load(tmp_path, "sample", "sample", None, CallGate())
    foreign = MountedFrontend.load(tmp_path, "sample", "other", None, CallGate())
    assert owned is not None and [binding.scriptType for binding in owned.bindings] == [
        "sample"
    ]
    assert foreign is not None and not foreign.bindings and foreign.diagnostics
