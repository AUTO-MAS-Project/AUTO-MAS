"""用实际宿主和合规入口复核 SDK 契约样例。"""

import json
from shutil import copytree

import pytest
from auto_mas_core import BasePlugin
from packaging.version import Version

from app.core.config.upgrade import prepare_plugin_documents
from app.plugin.calls import CallGate
from app.plugin.compliance import run_compliance_check
from app.plugin.compliance.sdk_manifest import (
    ROOT,
    SDK_SOURCE,
    CoreMetadataError,
    load_sdk_manifest,
    sdk_revision_status,
    source_core_version,
)
from app.plugin.errors import PluginError
from app.plugin.frontend import MountedFrontend
from app.plugin.services import ServiceRegistry
from tests.wheel_support import library_wheel


def test_check_reads_target_release_core_metadata(tmp_path, monkeypatch):
    released = source_core_version(ROOT)
    info = tmp_path / f"auto_mas_core-{released}.dist-info"
    info.mkdir()
    metadata = info / "METADATA"
    metadata.write_text(
        f"Metadata-Version: 2.1\nName: auto-mas-core\nVersion: {released}\n"
    )
    wheel = library_wheel(tmp_path)
    monkeypatch.setenv("AUTO_MAS_DEV_CORE_VERSION", "99.0")
    report = run_compliance_check([wheel], target_core_site=tmp_path)
    assert report.host_core_version == str(released)
    assert not report.blocked
    metadata.write_text("Metadata-Version: 2.1\nName: auto-mas-core\nVersion: 99.0\n")
    with pytest.raises(CoreMetadataError, match="不一致"):
        run_compliance_check([wheel], target_core_site=tmp_path)


def test_source_sdk_export_change_requires_revision(tmp_path, monkeypatch):
    before = load_sdk_manifest(ROOT, production=True)
    staged = tmp_path / SDK_SOURCE
    copytree(
        ROOT / SDK_SOURCE, staged, ignore=lambda _, names: {"__pycache__"} & set(names)
    )
    (tmp_path / "plugins/auto_mas_core/pyproject.toml").write_text(
        (ROOT / "plugins/auto_mas_core/pyproject.toml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    exports = sorted(before.root_exports - {"BasePlugin"})
    assert "BasePlugin" in before.root_exports
    (staged / "__init__.py").write_text(f"__all__ = {exports!r}\n")
    monkeypatch.setenv("AUTO_MAS_DEV_CORE_VERSION", "99.0")
    after = load_sdk_manifest(tmp_path, production=True)
    assert before.root_exports - after.root_exports == {"BasePlugin"}
    assert (
        sdk_revision_status(
            Version(before.host_core_version),
            source_core_version(tmp_path),
            contract_changed=True,
        )
        == "FAIL"
    )


@pytest.mark.parametrize(
    ("before", "after", "changed", "status"),
    [
        ("5.10.0b2.dev9", "5.10.0b2.dev10", True, "PASS"),
        ("5.10.0b2.dev10", "5.10.0b2.dev9", False, "FAIL"),
        ("5.10.0b3.dev1", "5.10.0b2.dev10", False, "FAIL"),
        ("5.10.0b2", "5.10.0b1", False, "FAIL"),
        ("5.10.0b2", "5.10.0b2", False, "NOT_APPLICABLE"),
        ("5.10.0b2", "5.10.0b3", True, "NOT_APPLICABLE"),
    ],
)
def test_sdk_revision_status(before, after, changed, status):
    assert (
        sdk_revision_status(Version(before), Version(after), contract_changed=changed)
        == status
    )


def test_required_host_service_call():
    services = ServiceRegistry()
    consumer = BasePlugin()
    consumer.bind_services(services)
    services.register("host.probe", str.upper, owner="host")
    assert consumer.services.require("host.probe")("ready") == "READY"
    services.unregister_owner("host")
    with pytest.raises(PluginError, match="host.probe"):
        consumer.services.require("host.probe")


def test_lifecycle_failure_is_reported_by_runtime_probe(tmp_path):
    package = tmp_path / "src" / "sdk_sample"
    package.mkdir(parents=True)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "sdk-sample"\nversion = "1"\n'
        'keywords = ["auto-mas-plugin", "auto-mas-id:sdk_sample"]\n'
        'dependencies = ["auto-mas-core>=0.1.0"]\n'
    )
    (package / "__init__.py").write_text(
        "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
        "class Plugin(BasePlugin):\n"
        "    async def on_enable(self):\n"
        "        raise RuntimeError('sample hook failed')\n"
        "PLUGIN = Plugin\n"
    )
    report = run_compliance_check(
        [tmp_path], candidate_origin="official", run_runtime=True
    )
    assert report.stage_status == {"static": "PASS", "runtime": "FAIL"}
    assert report.rule_coverage["BASE-R03"] == "FAIL"
    assert any(
        f.rule == "BASE-R03" and "sample hook failed" in f.error
        for f in report.findings
    )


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
