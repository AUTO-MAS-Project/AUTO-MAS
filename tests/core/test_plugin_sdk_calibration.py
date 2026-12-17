"""用实际宿主复核 SDK 契约样例。"""

import json

import pytest
from auto_mas_core import BasePlugin

from app.core.config.upgrade import prepare_plugin_documents
from app.plugin.calls import CallGate
from app.plugin.errors import PluginError
from app.plugin.frontend import MountedFrontend
from app.plugin.runtime.core_version import CoreMetadataError, source_core_version
from app.plugin.services import ServiceRegistry
from packaging.version import Version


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


def test_source_core_version_prefers_static_pyproject_and_falls_back_when_dynamic(
    tmp_path,
):
    core_dir = tmp_path / "plugins" / "auto_mas_core"
    version_file = core_dir / "src" / "auto_mas_core" / "_version.py"
    version_file.parent.mkdir(parents=True)
    version_file.write_text('__version__ = "5.10.0b1"\n', encoding="utf-8")

    pyproject = core_dir / "pyproject.toml"
    pyproject.write_text(
        '[project]\nname = "auto_mas_core"\nversion = "5.10.0b2.dev3"\n',
        encoding="utf-8",
    )
    assert source_core_version(tmp_path) == Version("5.10.0b2.dev3")

    pyproject.write_text(
        '[project]\nname = "auto_mas_core"\ndynamic = ["version"]\n'
        "[tool.setuptools.dynamic]\n"
        'version = {attr = "auto_mas_core._version.__version__"}\n',
        encoding="utf-8",
    )
    assert source_core_version(tmp_path) == Version("5.10.0b1")

    version_file.write_text('__version__: str = "5.10.0b1"\n', encoding="utf-8")
    assert source_core_version(tmp_path) == Version("5.10.0b1")
    version_file.write_text(
        '__version__ = "5.10.0b1"\n__version__: str = "5.10.0b2"\n', encoding="utf-8"
    )
    with pytest.raises(CoreMetadataError):
        source_core_version(tmp_path)
    version_file.write_text('__version__ = "5.10.0b1"\n', encoding="utf-8")

    # 与 Runtime 的候选核验一致，拒绝冲突声明和没有声明动态版本的旧属性。
    for declaration in ('version = "5.10.0b2"\ndynamic = ["version"]\n', ""):
        pyproject.write_text(
            f"[project]\n{declaration}[tool.setuptools.dynamic]\n"
            'version = {attr = "auto_mas_core._version.__version__"}\n',
            encoding="utf-8",
        )
        with pytest.raises(CoreMetadataError):
            source_core_version(tmp_path)

    pyproject.write_text(
        '[project]\nname = "auto_mas_core"\nversion = "not-a-version"\n',
        encoding="utf-8",
    )
    with pytest.raises(CoreMetadataError, match="not-a-version"):
        source_core_version(tmp_path)
