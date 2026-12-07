"""相邻宿主用同一消费方式重放契约；目标 SDK 只读各自发行环境的 METADATA。"""

import json
from pathlib import Path

import pytest
from auto_mas_core import BasePlugin, PluginConfig
from packaging.version import Version

from app.plugin.calls import CallGate
from app.plugin.compliance.sdk_manifest import (
    actual_core_version,
    calibrate_sdk_change,
    dev_revision_advanced,
    load_sdk_manifest,
    sdk_export_diff,
)
from app.plugin.frontend import MountedFrontend
from app.plugin.services import ServiceRegistry


def _core(site: Path, version: str) -> Version:
    info = site / f"auto_mas_core-{version}.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text(f"Name: auto-mas-core\nVersion: {version}\n")
    actual = actual_core_version(site)
    assert actual is not None
    return actual


async def _observe(root: Path, change: str) -> dict[str, object]:
    sdk = root / "plugins/auto_mas_core/src/auto_mas_core"
    sdk.mkdir(parents=True)
    exports = ["BasePlugin"] if change == "SDK 导出" else ["BasePlugin", "PluginConfig"]
    (sdk / "__init__.py").write_text(f"__all__ = {exports!r}\n")

    private_module = "_internal_sum" if change == "内部重构" else "_helpers"
    (sdk / f"{private_module}.py").write_text("def value(): return 2\n")

    services = ServiceRegistry()
    services.register(
        "probe.read.v2" if change == "宿主服务" else "probe.read",
        (lambda: sum((1, 1))) if change == "内部重构" else (lambda: 2),
        owner="host",
    )
    consumer = BasePlugin()
    consumer.bind_services(services)
    method = consumer.services.get("probe.read")

    class Plugin(BasePlugin):
        async def teardown_blockers(self):
            return ["仍有任务"] if change == "生命周期" else []

    class Options(PluginConfig):
        enabled: bool = change != "配置语义"

    ui = root / "ui"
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
    mounted = MountedFrontend.load(
        root, "sample", "other" if change == "专项归属" else "sample", None, CallGate()
    )
    assert mounted is not None
    return {
        "宿主服务": method() if method else None,
        "生命周期": await Plugin().teardown_blockers(),
        "配置语义": Options.build(path=root / "options.yaml").enabled,
        "专项归属": [item.scriptType for item in mounted.bindings],
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("change", "revision"),
    [
        ("内部重构", "10"),
        ("SDK 导出", "10"),
        ("宿主服务", "9"),
        ("生命周期", "10"),
        ("配置语义", "9"),
        ("专项归属", "10"),
        ("宿主服务", "11"),
    ],
)
async def test_adjacent_sdk_contract_samples(tmp_path, change, revision):
    old, target = tmp_path / "old", tmp_path / "target"
    old_id = _core(old, "5.10.0b2.dev10")
    target_id = _core(target, f"5.10.0b2.dev{revision}")
    baseline = await _observe(old, "")
    assert baseline == {
        "宿主服务": 2,
        "生命周期": [],
        "配置语义": True,
        "专项归属": ["sample"],
    }
    observed = await _observe(target, change)
    samples = {
        "宿主服务": "probe.read()",
        "生命周期": "teardown_blockers()",
        "配置语义": "Options.enabled",
        "专项归属": "scriptType=sample",
    }
    failed = {
        category: sample
        for category, sample in samples.items()
        if observed[category] != baseline[category]
    }
    added, removed = sdk_export_diff(load_sdk_manifest(old), load_sdk_manifest(target))
    if added or removed:
        failed["SDK 导出"] = ", ".join(sorted(added | removed))

    result = calibrate_sdk_change(old_id, target_id, failed)
    if change == "内部重构":
        assert result.same_sdk_hot_update and not result.failed_samples
        assert result.guidance == "沿用现行 SDK"
    else:
        assert result.failed_samples == {
            change: {**samples, "SDK 导出": "auto_mas_core.PluginConfig"}[change]
        }
        assert not result.same_sdk_hot_update
        assert "整包升级" in result.guidance
        assert result.revision == ("PASS" if revision == "11" else "FAIL")
        if result.revision == "FAIL":
            assert ".devM" in result.guidance


def test_adjacent_core_identity_and_missing_target(tmp_path, monkeypatch):
    before = _core(tmp_path / "before", "5.10.0b2.dev9")
    after = _core(tmp_path / "after", "5.10.0b2.dev10")
    # 两端主程序同版，Core 来自实际目标。开发覆写不能补足缺件。
    for site in ("before", "after"):
        (tmp_path / site / "res").mkdir()
        (tmp_path / site / "res/version.json").write_text(
            '{"version":"v5.10.0-beta.2"}'
        )
    monkeypatch.setenv("AUTO_MAS_DEV_CORE_VERSION", str(before))
    result = calibrate_sdk_change(before, after, {})
    assert result.revision == "PASS" and not result.same_sdk_hot_update
    assert "整包升级" in result.guidance
    result = calibrate_sdk_change(before, actual_core_version(tmp_path / "missing"), {})
    assert (result.identity, result.revision, result.same_sdk_hot_update) == (
        "NOT_VERIFIED",
        "NOT_RUN",
        False,
    )
    assert "缺少实际 Core" in result.guidance
    assert not dev_revision_advanced(before, Version("5.10.0b3.dev10"))
