"""必需插件：core 与存量配置引用的专项、游戏和工具插件（含版本下限）。"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from packaging.specifiers import SpecifierSet

from app.core.business_readiness import BusinessStartupError
from app.core.config.upgrade import _minimum_version
from app.core.plugin.required import (
    RequiredPlugin,
    collect_required_plugins,
    enable_discovered_required_plugins,
    ensure_required_plugins,
    evaluate_required_plugins,
    preload_missing_plugins,
)
from app.plugin.types import CORE_PLUGIN_NAME, PluginCodeDrift, PluginState
from app.utils import io

OPERATION_ID = "01K9T1S000B2C3D4E5F6G7H8J9"
# 存量配置引用 MAA 时的版本下限随宿主调整，用例按当前值核对。
MAA_MINIMUM = str(_minimum_version("maa_adapter"))


def _record(
    name: str,
    package: str,
    version: str = "1.0.0",
    *,
    enabled: bool = True,
    state: PluginState = PluginState.ENABLED,
    loaded: bool = True,
    source: str = "installed",
    removed: bool = False,
    auto_registered: bool = False,
) -> SimpleNamespace:
    return SimpleNamespace(
        info=SimpleNamespace(
            plugin_name=name,
            package_name=package,
            version=version,
            enabled=enabled,
            state=state,
            source=source,
            auto_registered=auto_registered,
            code_drift=(
                PluginCodeDrift.PACKAGE_REMOVED if removed else PluginCodeDrift.NORMAL
            ),
        ),
        _plugin_cls=object if loaded else None,
        _project_dir=None if removed else Path("."),
    )


def _write_scripts(config_path: Path, *types: str) -> None:
    order = [
        {"uid": f"6f2b1f31-9a44-4d13-8b9e-19f7d2c3a1{index:02d}", "type": kind}
        for index, kind in enumerate(types)
    ]
    io.write_file(
        config_path / "scripts.yaml",
        {"order": order, "data": {item["uid"]: {} for item in order}},
    )


def _core() -> SimpleNamespace:
    return _record(CORE_PLUGIN_NAME, "auto-mas-core", source="local")


def test_online_batch_checks_selected_wheel_before_ready(tmp_path, monkeypatch):
    """已启用目标必须恢复启用，新装允许正常停用，回退不再要求目标版本。"""
    from app.core import Config, Plugin

    config = tmp_path / "config"
    config.mkdir()
    monkeypatch.setenv("AUTO_MAS_APP_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTO_MAS_OPERATION_ID", OPERATION_ID)
    active = tmp_path / "runtime-state/operations/active.json"
    active.parent.mkdir(parents=True)
    name, package = "mod_avd_adapter", "auto-mas-mod-avd-adapter"
    selection = {"pluginName": name, "packageName": package, "version": "0.2.1"}
    batch = {
        "schemaVersion": 1,
        "handoffProtocol": 1,
        "writer": "electron",
        "operationId": OPERATION_ID,
        "stage": "verifying_boot",
        "status": "in_progress",
        "kind": "online_plugin_batch",
        "pluginBatch": {"selection": {"installs": [selection], "uninstalls": []}},
        "candidate": {"pluginPins": [{"packageName": package, "version": "1.0.0b5"}]},
        "failureEvidence": {"choices": [{"pluginName": name, "enabled": True}]},
    }
    active.write_text(json.dumps(batch))
    target = _record(
        name, package, "1.0.0b5", loaded=False, state=PluginState.FAULT_LOAD
    )
    records = [_core(), target, _record("unrelated", "other", loaded=False)]
    monkeypatch.setattr(Plugin, "_initialized", True)
    monkeypatch.setattr(Plugin, "startup_errors", {name: "ImportError"})
    monkeypatch.setattr(
        type(Config.plugin_registry), "values", lambda self: iter(records)
    )
    with pytest.raises(BusinessStartupError) as failure:
        ensure_required_plugins(config)
    assert [(m.plugin_name, m.reason) for m in failure.value.missing] == [
        (name, "load_failed")
    ]

    target._plugin_cls = object
    target.info.state = PluginState.DISABLED
    target.info.enabled = False
    monkeypatch.setattr(Plugin, "startup_errors", {})
    with pytest.raises(BusinessStartupError):
        ensure_required_plugins(config)
    batch["failureEvidence"]["choices"] = []
    active.write_text(json.dumps(batch))
    ensure_required_plugins(config)
    target.info.version = "0.2.1"
    with pytest.raises(BusinessStartupError) as failure:
        ensure_required_plugins(config)
    assert failure.value.missing[0].reason == "version_mismatch"
    batch["stage"] = "rolling_back"
    active.write_text(json.dumps(batch))
    ensure_required_plugins(config)
    batch["pluginBatch"]["lifecycle"] = {
        "running": {name: {"package": package, "version": "0.2.1"}}
    }
    active.write_text(json.dumps(batch))
    with pytest.raises(BusinessStartupError) as failure:
        ensure_required_plugins(config)
    assert failure.value.missing[0].plugin_name == name
    target.info.enabled = True
    target.info.state = PluginState.ENABLED
    ensure_required_plugins(config)


def test_collects_core_and_config_requirements(tmp_path):
    config_path = tmp_path / "config"
    config_path.mkdir()
    _write_scripts(config_path, "MaaConfig", "GeneralConfig")
    required = collect_required_plugins(config_path)
    by_key = {item.plugin_name: item for item in required}
    assert set(by_key) == {CORE_PLUGIN_NAME, "maa_adapter", "general_adapter"}
    assert by_key["general_adapter"].package_name == "auto-mas-general-adapter"
    assert by_key[CORE_PLUGIN_NAME].specifier is None
    maa = by_key["maa_adapter"]
    assert maa.package_name == "auto-mas-maa-adapter"
    # 下限来自本版本发行清单的 minVersion。
    assert str(maa.specifier) == f">={MAA_MINIMUM}"


def test_configured_game_adapters_are_required(tmp_path):
    """旧档无登记时保留官方回退，未知类型不凭空推断发行包。"""
    config_path = tmp_path / "config"
    config_path.mkdir()
    _write_scripts(config_path)
    io.write_file(
        config_path / "games.yaml",
        {
            "order": [
                {"uid": "g-mumu", "type": "MuMuGame"},
                {"uid": "g-third", "type": "ThirdPartyGame"},
            ],
            "data": {"g-mumu": {}, "g-third": {}},
        },
    )
    required = collect_required_plugins(config_path)
    games = [
        (item.plugin_name, item.package_name)
        for item in required
        if item.plugin_name != CORE_PLUGIN_NAME
    ]
    assert games == [("mumu_adapter", "auto-mas-mumu-adapter")]
    missing = evaluate_required_plugins(required, [_core()], load_errors={})
    assert [(item.plugin_name, item.reason) for item in missing] == [
        ("mumu_adapter", "not_installed")
    ]


def test_startup_uses_registered_owners_without_expanding_auto_install(tmp_path):
    """按集合区分同名类型。仅有历史登记、没有存量配置的工具不能拦截启动。"""
    from app.core.config.upgrade import required_game_plugins, required_minimum_versions

    games = {"one": "ThirdPartyGame", "two": "MuMuGame", "three": "ThirdPartyGame"}
    io.write_file(
        tmp_path / "games.yaml",
        {
            "order": [{"uid": uid, "type": kind} for uid, kind in games.items()],
            "data": {uid: {} for uid in games},
        },
    )
    io.write_file(
        tmp_path / "plugin_tools.yaml",
        {
            "order": [{"uid": "one", "type": "ThirdPartyGame"}],
            "data": {"one": {}},
        },
    )
    records = {
        "script": {"script": "ThirdPartyGame"},
        "custom": {"game": "ThirdPartyGame"},
        "other": {"game": "MuMuGame"},
        "counter": {"tool": "ThirdPartyGame"},
        "disabled": {"tool": "MuMuGame"},
    }
    io.write_file(
        tmp_path / "plugin_registry.yaml",
        {
            "order": [{"uid": uid, "type": "PluginRecord"} for uid in records],
            "data": {
                uid: {
                    "info": {
                        "plugin_name": uid,
                        "package_name": f"dist-{uid}",
                        "config_types": types,
                        "enabled": False,
                    }
                }
                for uid, types in records.items()
            },
        },
    )
    required = collect_required_plugins(tmp_path)
    assert [
        (r.plugin_name, r.package_name)
        for r in required
        if r.plugin_name != CORE_PLUGIN_NAME
    ] == [
        ("custom", "dist-custom"),
        ("other", "dist-other"),
        ("counter", "dist-counter"),
    ]
    assert "mumu_adapter" not in required_minimum_versions(tmp_path)
    assert not required_game_plugins(tmp_path)


def test_missing_plugin_listed_once_across_references():
    """同一插件被多处配置要求时，缺包清单只列一次，保留先核对出的那一项。"""
    first = RequiredPlugin(
        "maa_adapter",
        "auto-mas-maa-adapter",
        SpecifierSet(f">={MAA_MINIMUM}"),
    )
    second = RequiredPlugin("maa_adapter", "auto-mas-maa-adapter", None)
    # 已装版本低于下限：第一项核对出 version_mismatch，第二项只看启用状态。
    stale = _record(
        "maa_adapter", "auto-mas-maa-adapter", "0.1.3", state=PluginState.DISABLED
    )
    missing = evaluate_required_plugins(
        [first, second], [_core(), stale], load_errors={}
    )
    assert [(item.plugin_name, item.reason) for item in missing] == [
        ("maa_adapter", "version_mismatch")
    ]


@pytest.mark.parametrize(
    ("record", "reason"),
    [
        (None, "not_installed"),
        (_record("maa_adapter", "auto-mas-maa-adapter", removed=True), "not_installed"),
        (_record("maa_adapter", "auto-mas-maa-adapter", "0.1.3"), "version_mismatch"),
        (_record("maa_adapter", "auto-mas-maa-adapter", loaded=False), "load_failed"),
        (
            _record("maa_adapter", "auto-mas-maa-adapter", state=PluginState.DISABLED),
            "not_enabled",
        ),
        (
            _record(
                "maa_adapter",
                "auto-mas-maa-adapter",
                enabled=False,
                state=PluginState.DISABLED,
            ),
            "disabled",
        ),
        (
            _record(
                "maa_adapter",
                "auto-mas-maa-adapter",
                enabled=False,
                state=PluginState.DISABLED,
                auto_registered=True,
            ),
            "not_enabled",
        ),
    ],
)
def test_config_referenced_adapter_reasons(tmp_path, record, reason):
    config_path = tmp_path / "config"
    config_path.mkdir()
    _write_scripts(config_path, "MaaConfig")
    records = [_core(), *([record] if record is not None else [])]
    missing = evaluate_required_plugins(
        collect_required_plugins(config_path),
        records,
        load_errors={"maa_adapter": "ImportError"},
    )
    assert [(item.plugin_name, item.reason) for item in missing] == [
        ("maa_adapter", reason)
    ]
    if reason == "load_failed":
        assert missing[0].error_type == "ImportError"
    if reason == "version_mismatch":
        assert missing[0].installed_version == "0.1.3"
    if reason == "not_installed":
        assert missing[0].installed_version is None


def test_satisfied_requirements_report_nothing(tmp_path):
    config_path = tmp_path / "config"
    config_path.mkdir()
    _write_scripts(config_path, "MaaConfig")
    required = collect_required_plugins(config_path)
    records = [_core(), _record("maa_adapter", "auto-mas-maa-adapter", MAA_MINIMUM)]
    assert evaluate_required_plugins(required, records, load_errors={}) == []


def test_core_that_is_not_enabled_is_missing():
    records = [_record(CORE_PLUGIN_NAME, "auto-mas-core", loaded=False, source="local")]
    missing = evaluate_required_plugins(
        [RequiredPlugin(CORE_PLUGIN_NAME, None, None)], records, load_errors={}
    )
    assert [(item.plugin_name, item.reason) for item in missing] == [
        (CORE_PLUGIN_NAME, "load_failed")
    ]


def test_legacy_hsr_paths_require_no_star_rail_plugin(tmp_path):
    """旧 HSRConfig 升级时直接丢弃，不再要求任何星铁适配插件。"""
    config_path = tmp_path / "config"
    config_path.mkdir()
    uid = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a101"
    io.write_file(
        config_path / "scripts.yaml",
        {
            "order": [{"uid": uid, "type": "HSRConfig"}],
            "data": {uid: {"Info": {"M7APath": "D:/M7A"}}},
        },
    )
    records = [_core()]
    required = collect_required_plugins(config_path)
    assert [item.plugin_name for item in required] == [CORE_PLUGIN_NAME]
    assert evaluate_required_plugins(required, records, load_errors={}) == []


def test_preload_missing_plugins_merges_all_missing_kinds(tmp_path):
    """导入前中止时一并列出版本不符与其他尚未安装的必需插件。"""
    config_path = tmp_path / "config"
    config_path.mkdir()
    _write_scripts(config_path, "MaaConfig")
    io.write_file(
        config_path / "games.yaml",
        {
            "order": [{"uid": "g-mumu", "type": "MuMuGame"}],
            "data": {"g-mumu": {}},
        },
    )
    stale = _record("maa_adapter", "auto-mas-maa-adapter", "0.1.0")
    missing = preload_missing_plugins(config_path, [_core(), stale])
    assert [(item.plugin_name, item.reason) for item in missing] == [
        ("maa_adapter", "version_mismatch"),
        ("mumu_adapter", "not_installed"),
    ]


def test_required_minimum_versions_include_configured_games(tmp_path):
    """已配置游戏适配器的版本下限也纳入启动前准备与暂缓启用。"""
    from app.core.config.upgrade import required_minimum_versions

    io.write_file(
        tmp_path / "games.yaml",
        {
            "order": [{"uid": "g-mumu", "type": "MuMuGame"}],
            "data": {"g-mumu": {}},
        },
    )
    minimums = required_minimum_versions(tmp_path)
    assert minimums["mumu_adapter"] == _minimum_version("mumu_adapter")


@pytest.mark.asyncio
async def test_managed_startup_never_installs_in_process(monkeypatch):
    """受管启动缺必需插件时按插件加载失败结算，不在进程内调用安装。"""
    from app.core import Config
    from app.core.config import upgrade

    monkeypatch.setenv("AUTO_MAS_OPERATION_ID", OPERATION_ID)
    monkeypatch.setattr(
        type(Config.plugin_registry), "by_name", lambda self, name: None
    )
    with pytest.raises(BusinessStartupError) as raised:
        await upgrade.activate_adapter_plugins(
            {
                "maa_adapter": "auto-mas-maa-adapter",
                "baah_adapter": "auto-mas-baah-adapter",
            }
        )
    error = raised.value
    assert error.stage == "plugin_load"
    assert error.code == "BUSINESS_REQUIRED_PLUGIN_MISSING"
    assert [(item.plugin_name, item.reason) for item in error.missing] == [
        ("maa_adapter", "not_installed"),
        ("baah_adapter", "not_installed"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "plugin"), [("SRAConfig", "sra_adapter"), ("M7AConfig", "m7a_adapter")]
)
async def test_managed_startup_requires_only_referenced_star_rail_adapter(
    tmp_path, monkeypatch, kind, plugin
):
    """两种新托管独立接手，缺包只报告对应适配器。"""
    from app.core import Config
    from app.core.config import upgrade

    uid = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a401"
    io.write_file(
        tmp_path / "scripts.yaml",
        {
            "order": [{"uid": uid, "type": kind}],
            "data": {uid: {}},
        },
    )
    required = upgrade.required_adapter_plugins(tmp_path)
    assert set(required) == {plugin}

    monkeypatch.setenv("AUTO_MAS_OPERATION_ID", OPERATION_ID)
    monkeypatch.setattr(
        type(Config.plugin_registry), "by_name", lambda self, name: None
    )
    with pytest.raises(BusinessStartupError) as raised:
        await upgrade.activate_adapter_plugins(required)
    assert [(item.plugin_name, item.reason) for item in raised.value.missing] == [
        (plugin, "not_installed")
    ]


@pytest.mark.parametrize(
    "content",
    ["order: [\n", "order:\n- uid: 6f2b1f31-9a44-4d13-8b9e-19f7d2c3a101\ndata: {}\n"],
    ids=["invalid-yaml", "missing-type"],
)
def test_unreadable_config_is_left_to_config_activation(tmp_path, content):
    """配置读不了时不按缺插件处理，留给配置激活按迁移失败暴露。"""
    config_path = tmp_path / "config"
    config_path.mkdir()
    (config_path / "scripts.yaml").write_text(content, encoding="utf-8")
    required = collect_required_plugins(config_path)
    assert [item.plugin_name for item in required] == [CORE_PLUGIN_NAME]


SECRET = r"C:\Users\t11-probe\secret\plugin.py key=T11-FAKE-SECRET-0123456789abcdef"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("step", "reason", "error_type"),
    [
        ("load", "load_failed", "PluginPrecheckError"),
        ("enable", "not_enabled", "RuntimeError"),
        ("still_disabled", "not_enabled", None),
    ],
)
async def test_takeover_load_or_enable_failure_lists_plugin(
    monkeypatch, tmp_path, step, reason, error_type
):
    """旧档接手时已装好的必需插件加载或启用失败，按插件 ID 进缺包清单，不带异常正文。"""
    from app.core import Config, Plugin
    from app.core.config import upgrade
    from app.plugin.errors import PluginPrecheckError

    (tmp_path / "maa_adapter").mkdir()
    record = _record(
        "maa_adapter",
        "auto-mas-maa-adapter",
        MAA_MINIMUM,
        state=PluginState.DISABLED,
        loaded=step != "load",
    )
    record.info.import_name = "maa_adapter"
    record._project_dir = tmp_path

    async def load(target):
        raise PluginPrecheckError(f"无法导入插件包: {SECRET}")

    async def enable(target):
        if step == "enable":
            raise RuntimeError(f"启用失败：{SECRET}")

    monkeypatch.setattr(Plugin, "load", load)
    monkeypatch.setattr(Plugin, "enable", enable)
    monkeypatch.setattr(
        type(Config.plugin_registry), "by_name", lambda self, name: record
    )
    with pytest.raises(BusinessStartupError) as raised:
        await upgrade.activate_adapter_plugins({"maa_adapter": "auto-mas-maa-adapter"})
    error = raised.value
    assert (error.stage, error.code) == (
        "plugin_load",
        "BUSINESS_REQUIRED_PLUGIN_MISSING",
    )
    (item,) = error.missing
    assert (item.plugin_name, item.package_name, item.reason) == (
        "maa_adapter",
        "auto-mas-maa-adapter",
        reason,
    )
    assert item.installed_version == MAA_MINIMUM
    assert item.error_type == error_type
    assert SECRET not in json.dumps(item.to_health(), ensure_ascii=False)
    assert SECRET not in str(error)
    if error_type is not None:
        # 原异常留在原因链里供日志排查。
        assert type(error.__cause__).__name__ == error_type
    else:
        # 没有原异常时不写 from None，免得把可能的异常上下文一并压掉。
        assert error.__cause__ is None and not error.__suppress_context__


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "package"),
    [
        ("hypergryph_launcher", "auto-mas-hypergryph-launcher"),
        ("win_process_adapter", "auto-mas-win-process-adapter"),
        ("maa_adapter", "auto-mas-maa-adapter"),
        ("mumu_adapter", "auto-mas-mumu-adapter"),
        ("ldplayer_adapter", "auto-mas-ldplayer-adapter"),
        ("general_emulator_adapter", "auto-mas-general-emulator-adapter"),
        ("mod_avd_adapter", "auto-mas-mod-avd-adapter"),
    ],
)
async def test_upgrade_respects_explicit_disable(monkeypatch, tmp_path, name, package):
    """主动停用的适配器不能被迁移重新启用，缺失原因供启动修复页展示。"""
    from app.core import Config
    from app.core.config.upgrade import activate_adapter_plugins

    (tmp_path / name).mkdir()
    record = _record(name, package, enabled=False, state=PluginState.DISABLED)
    record.info.import_name = name
    record._project_dir = tmp_path
    monkeypatch.setattr(
        type(Config.plugin_registry), "by_name", lambda self, plugin_name: record
    )
    with pytest.raises(BusinessStartupError) as raised:
        await activate_adapter_plugins({name: package})
    assert [(item.plugin_name, item.reason) for item in raised.value.missing] == [
        (name, "disabled")
    ]
    assert not record.info.enabled


@pytest.mark.asyncio
async def test_missing_plugins_are_aggregated_without_installation(
    monkeypatch, tmp_path
):
    """启动时统一汇总缺失插件，不尝试在线安装。"""
    from app.core import Config, Plugin
    from app.core.config import upgrade
    from app.plugin.errors import PluginPrecheckError

    (tmp_path / "maa_adapter").mkdir()
    maa = _record(
        "maa_adapter",
        "auto-mas-maa-adapter",
        MAA_MINIMUM,
        state=PluginState.DISABLED,
        loaded=False,
    )
    maa.info.import_name = "maa_adapter"
    maa._project_dir = tmp_path
    records = {"maa_adapter": maa}

    async def load(target):
        raise PluginPrecheckError(f"无法导入插件包: {SECRET}")

    monkeypatch.setattr(Plugin, "load", load)
    monkeypatch.setattr(
        type(Config.plugin_registry), "by_name", lambda self, name: records.get(name)
    )
    with pytest.raises(BusinessStartupError) as raised:
        await upgrade.activate_adapter_plugins(
            {
                "maa_adapter": "auto-mas-maa-adapter",
                "baah_adapter": "auto-mas-baah-adapter",
            }
        )
    error = raised.value
    assert (error.stage, error.code) == (
        "plugin_load",
        "BUSINESS_REQUIRED_PLUGIN_MISSING",
    )
    assert [
        (item.plugin_name, item.reason, item.error_type) for item in error.missing
    ] == [
        ("maa_adapter", "load_failed", "PluginPrecheckError"),
        ("baah_adapter", "not_installed", None),
    ]
    assert SECRET not in str(error)
    assert SECRET not in json.dumps(
        [item.to_health() for item in error.missing], ensure_ascii=False
    )
    # 首个插件的原异常留在原因链里供日志排查。
    assert type(error.__cause__).__name__ == "PluginPrecheckError"


@pytest.mark.asyncio
async def test_discovered_enable_failure_does_not_hide_other_missing(
    monkeypatch, tmp_path
):
    """自动登记的插件启用失败不提前中止，与其他缺包在同一轮一起报出。"""
    from app.core import Config, Plugin

    config_path = tmp_path / "config"
    config_path.mkdir()
    _write_scripts(config_path, "MaaConfig")
    io.write_file(
        config_path / "games.yaml",
        {
            "order": [{"uid": "g-mumu", "type": "MuMuGame"}],
            "data": {"g-mumu": {}},
        },
    )
    auto = _record(
        "maa_adapter",
        "auto-mas-maa-adapter",
        MAA_MINIMUM,
        enabled=False,
        state=PluginState.DISABLED,
        auto_registered=True,
    )
    records = [_core(), auto]

    async def fail_enable(target):
        raise RuntimeError(f"启用失败：{SECRET}")

    monkeypatch.setattr(Plugin, "_initialized", True, raising=False)
    monkeypatch.setattr(Plugin, "startup_errors", {}, raising=False)
    monkeypatch.setattr(Plugin, "enable", fail_enable)
    monkeypatch.setattr(
        type(Config.plugin_registry), "values", lambda self: iter(records)
    )

    await enable_discovered_required_plugins(config_path)
    with pytest.raises(BusinessStartupError) as raised:
        ensure_required_plugins(config_path)
    error = raised.value
    assert [
        (item.plugin_name, item.reason, item.error_type) for item in error.missing
    ] == [
        ("maa_adapter", "not_enabled", "RuntimeError"),
        ("mumu_adapter", "not_installed", None),
    ]
    assert SECRET not in str(error)


def test_required_plugin_error_explains_base_s03_without_leaking_paths(
    tmp_path: Path, monkeypatch
):
    from app.core import Config, Plugin
    from app.core.plugin import required as required_module
    from app.plugin.errors import PluginPrecheckError

    config_path = tmp_path / "config"
    config_path.mkdir()
    record = _record(
        "maa_adapter",
        "auto-mas-maa-adapter",
        "0.2.0",
        loaded=False,
        state=PluginState.FAULT_LOAD,
    )
    secret_path = "C:/secret-dev-path/maa_adapter/pyproject.toml"
    monkeypatch.setattr(Plugin, "_initialized", True, raising=False)
    monkeypatch.setattr(Plugin, "startup_errors", {}, raising=False)
    monkeypatch.setattr(Plugin, "startup_sdk_mismatches", set(), raising=False)
    monkeypatch.setattr(
        required_module,
        "collect_required_plugins",
        lambda _path: [RequiredPlugin("maa_adapter", "auto-mas-maa-adapter", None)],
    )
    monkeypatch.setattr(
        type(Config.plugin_registry), "values", lambda self: iter([_core(), record])
    )
    Plugin._remember_startup_error(
        record,
        PluginPrecheckError(
            "blocked",
            payload={
                "findings": [
                    f"{secret_path}:1 [BLOCKER BASE-S03/CORE_VERSION_MISMATCH]"
                ]
            },
        ),
    )

    with pytest.raises(BusinessStartupError) as raised:
        ensure_required_plugins(config_path)
    message = str(raised.value)
    assert "BASE-S03" in message
    assert "plugin_compliance_check.py" in message
    assert secret_path not in message
