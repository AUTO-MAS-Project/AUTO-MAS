"""必需插件：core、存量配置引用的专项（含版本下限）与本批操作要求的插件。"""

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from packaging.specifiers import SpecifierSet

from app.core.business_readiness import BusinessStartupError
from app.core.config.upgrade import _minimum_version
from app.core.plugin.required import (
    RequiredPlugin,
    collect_required_plugins,
    evaluate_required_plugins,
    read_operation_requirements,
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
) -> SimpleNamespace:
    return SimpleNamespace(
        info=SimpleNamespace(
            plugin_name=name,
            package_name=package,
            version=version,
            enabled=enabled,
            state=state,
            source=source,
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


def test_collects_core_config_and_operation_requirements(tmp_path):
    config_path = tmp_path / "config"
    config_path.mkdir()
    _write_scripts(config_path, "MaaConfig", "GeneralConfig")
    required = collect_required_plugins(
        config_path,
        operation_requirements=["auto-mas-maaend-adapter>=1.0.0.dev1"],
    )
    by_key = {
        (item.source, item.plugin_name or item.package_name): item for item in required
    }
    assert by_key[("core", CORE_PLUGIN_NAME)].specifier is None
    maa = by_key[("config", "maa_adapter")]
    assert maa.package_name == "auto-mas-maa-adapter"
    # 下限来自本版本发行清单的 minVersion。
    assert str(maa.specifier) == f">={MAA_MINIMUM}"
    batch = by_key[("operation", "auto-mas-maaend-adapter")]
    assert batch.plugin_name is None
    assert str(batch.specifier) == ">=1.0.0.dev1"


def test_configured_game_adapters_are_required(tmp_path):
    """v2.3 已配置的游戏按官方映射要求对应适配插件；不认识的游戏类型不要求。"""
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
    required = collect_required_plugins(config_path, operation_requirements=[])
    games = [
        (item.plugin_name, item.package_name, item.source)
        for item in required
        if item.source != "core"
    ]
    assert games == [("mumu_adapter", "auto-mas-mumu-adapter", "config")]
    missing = evaluate_required_plugins(required, [_core()], load_errors={})
    assert [(item.plugin_name, item.reason) for item in missing] == [
        ("mumu_adapter", "not_installed")
    ]


def test_missing_package_listed_once_across_sources(tmp_path):
    """存量配置和本批要求同一个包时，缺包清单只列一次，保留存量配置那一项。"""
    config_path = tmp_path / "config"
    config_path.mkdir()
    _write_scripts(config_path, "MaaConfig")
    required = collect_required_plugins(
        config_path,
        operation_requirements=[f"auto-mas-maa-adapter>={MAA_MINIMUM}"],
    )
    assert [item.source for item in required if item.source != "core"] == [
        "config",
        "operation",
    ]
    # 已装版本低于两处要求，两处都会核对出 version_mismatch。
    stale = _record("maa_adapter", "auto-mas-maa-adapter", "0.1.3")
    missing = evaluate_required_plugins(required, [_core(), stale], load_errors={})
    assert [(item.package_name, item.reason, item.source) for item in missing] == [
        ("auto-mas-maa-adapter", "version_mismatch", "config")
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
    ],
)
def test_config_referenced_adapter_reasons(tmp_path, record, reason):
    config_path = tmp_path / "config"
    config_path.mkdir()
    _write_scripts(config_path, "MaaConfig")
    records = [_core(), *([record] if record is not None else [])]
    missing = evaluate_required_plugins(
        collect_required_plugins(config_path, operation_requirements=[]),
        records,
        load_errors={"maa_adapter": "ImportError"},
    )
    assert [(item.plugin_name, item.reason, item.source) for item in missing] == [
        ("maa_adapter", reason, "config")
    ]
    if reason == "load_failed":
        assert missing[0].error_type == "ImportError"
    if reason == "version_mismatch":
        assert missing[0].installed_version == "0.1.3"
        assert missing[0].required_version == f">={MAA_MINIMUM}"


def test_satisfied_requirements_report_nothing(tmp_path):
    config_path = tmp_path / "config"
    config_path.mkdir()
    _write_scripts(config_path, "MaaConfig")
    required = collect_required_plugins(
        config_path, operation_requirements=["auto-mas-maa-adapter>=0.1.4"]
    )
    records = [_core(), _record("maa_adapter", "auto-mas-maa-adapter", MAA_MINIMUM)]
    assert evaluate_required_plugins(required, records, load_errors={}) == []


def test_core_that_is_not_enabled_is_missing():
    records = [_record(CORE_PLUGIN_NAME, "auto-mas-core", loaded=False, source="local")]
    missing = evaluate_required_plugins(
        [RequiredPlugin(CORE_PLUGIN_NAME, None, None, "core")], records, load_errors={}
    )
    assert [(item.plugin_name, item.reason) for item in missing] == [
        (CORE_PLUGIN_NAME, "load_failed")
    ]


def test_engines_inferred_from_paths_are_not_required(tmp_path):
    """HSR 引擎按托管里填的路径推断、不接手托管类型，停用或卸载都不拦启动。"""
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
    records = [
        _core(),
        _record("hsr_adapter", "auto-mas-hsr-adapter"),
        _record(
            "hsr_m7a", "auto-mas-hsr-m7a", enabled=False, state=PluginState.DISABLED
        ),
    ]
    required = collect_required_plugins(config_path, operation_requirements=[])
    assert evaluate_required_plugins(required, records, load_errors={}) == []


def test_operation_library_requirement_is_checked_against_installed_distributions():
    """本批要求里不是插件的库按当前环境的发行版判断，不当作缺插件。"""
    required = [
        RequiredPlugin(None, "packaging", None, "operation"),
        RequiredPlugin(None, "auto-mas-not-installed-anywhere", None, "operation"),
    ]
    missing = evaluate_required_plugins(required, [], load_errors={})
    assert [(item.package_name, item.reason) for item in missing] == [
        ("auto-mas-not-installed-anywhere", "not_installed")
    ]


def test_managed_library_requirement_is_checked_in_managed_site_only(
    tmp_path, monkeypatch
):
    """受管启动只在受管 venv 的 site-packages 里查本批要求的库，宿主环境里的同名包不算。"""
    import site

    monkeypatch.setenv("AUTO_MAS_OPERATION_ID", OPERATION_ID)
    monkeypatch.setattr(site, "getsitepackages", lambda *a, **kw: [str(tmp_path)])
    required = [RequiredPlugin(None, "packaging", None, "operation")]
    missing = evaluate_required_plugins(required, [], load_errors={})
    assert [(item.package_name, item.reason) for item in missing] == [
        ("packaging", "not_installed")
    ]
    info = tmp_path / "packaging-99.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: packaging\nVersion: 99.0\n", encoding="utf-8"
    )
    required = [RequiredPlugin(None, "packaging", SpecifierSet(">=99"), "operation")]
    assert evaluate_required_plugins(required, [], load_errors={}) == []


def test_redirected_operation_requirements_fail_closed(tmp_path, monkeypatch):
    """求解输入所在目录被联接或符号链接重定向时拒读，与 active.json 同一位置校验。"""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "solver-input.json").write_text(
        json.dumps({"operationId": OPERATION_ID, "requirements": []}),
        encoding="utf-8",
    )
    operations = tmp_path / "app" / "runtime-state" / "operations"
    operations.mkdir(parents=True)
    link = operations / OPERATION_ID
    if os.name == "nt":
        from _winapi import CreateJunction

        CreateJunction(str(outside), str(link))
    else:
        link.symlink_to(outside, target_is_directory=True)
    monkeypatch.setenv("AUTO_MAS_APP_ROOT", str(tmp_path / "app"))
    monkeypatch.setenv("AUTO_MAS_OPERATION_ID", OPERATION_ID)
    with pytest.raises(BusinessStartupError) as raised:
        read_operation_requirements(tmp_path)
    assert raised.value.stage == "plugin_load"
    assert "ValueError" in str(raised.value)


def test_reads_operation_requirements_for_current_operation(tmp_path, monkeypatch):
    operation = tmp_path / "runtime-state" / "operations" / OPERATION_ID
    operation.mkdir(parents=True)
    (operation / "solver-input.json").write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "operationId": OPERATION_ID,
                "requirements": ["auto-mas-maa-adapter>=0.1.4"],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("AUTO_MAS_APP_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTO_MAS_OPERATION_ID", OPERATION_ID)
    assert read_operation_requirements(tmp_path / "unused") == [
        "auto-mas-maa-adapter>=0.1.4"
    ]
    monkeypatch.delenv("AUTO_MAS_OPERATION_ID")
    assert read_operation_requirements(tmp_path / "unused") == []


def test_mismatched_operation_requirements_fail_closed(tmp_path, monkeypatch):
    operation = tmp_path / "runtime-state" / "operations" / OPERATION_ID
    operation.mkdir(parents=True)
    (operation / "solver-input.json").write_text(
        json.dumps({"operationId": "01K9T1S000B2C3D4E5F6G7H8JA", "requirements": []}),
        encoding="utf-8",
    )
    monkeypatch.setenv("AUTO_MAS_APP_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTO_MAS_OPERATION_ID", OPERATION_ID)
    with pytest.raises(BusinessStartupError) as raised:
        read_operation_requirements(tmp_path)
    assert raised.value.stage == "plugin_load"


def test_missing_operation_requirements_file_means_no_batch_requirements(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("AUTO_MAS_APP_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTO_MAS_OPERATION_ID", OPERATION_ID)
    assert read_operation_requirements(tmp_path) == []


@pytest.mark.asyncio
async def test_managed_startup_never_installs_in_process(monkeypatch):
    """受管启动缺必需插件时按插件加载失败结算，不在进程内调用安装。"""
    from app.core import Config, Plugin
    from app.core.config import upgrade

    async def forbidden_install(*args, **kwargs):
        raise AssertionError("受管启动不得在进程内装包")

    monkeypatch.setenv("AUTO_MAS_OPERATION_ID", OPERATION_ID)
    monkeypatch.setattr(Plugin, "install", forbidden_install)
    monkeypatch.setattr(
        type(Config.plugin_registry), "by_name", lambda self, name: None
    )
    with pytest.raises(BusinessStartupError) as raised:
        await upgrade.install_adapter_plugins(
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
    assert error.missing[0].required_version == f">={MAA_MINIMUM}"


@pytest.mark.asyncio
async def test_managed_startup_does_not_require_inferred_hsr_engines(
    tmp_path, monkeypatch
):
    """受管 v2.2 接手 HSR：按托管路径推断的引擎缺失只记警告，托管插件仍按必需核对。"""
    from app.core import Config, Plugin
    from app.core.config import upgrade

    async def forbidden_install(*args, **kwargs):
        raise AssertionError("受管启动不得在进程内装包")

    uid = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a401"
    io.write_file(
        tmp_path / "scripts.yaml",
        {
            "order": [{"uid": uid, "type": "HSRConfig"}],
            "data": {uid: {"Info": {"M7APath": "D:/M7A", "SRAPath": "D:/SRA"}}},
        },
    )
    required = upgrade.required_adapter_plugins(tmp_path)
    assert upgrade.HSR_ENGINE_PLUGINS <= required.keys(), required

    monkeypatch.setenv("AUTO_MAS_OPERATION_ID", OPERATION_ID)
    monkeypatch.setattr(Plugin, "install", forbidden_install)
    monkeypatch.setattr(
        type(Config.plugin_registry), "by_name", lambda self, name: None
    )
    with pytest.raises(BusinessStartupError) as raised:
        await upgrade.install_adapter_plugins(required)
    assert [(item.plugin_name, item.reason) for item in raised.value.missing] == [
        ("hsr_adapter", "not_installed")
    ]
    # 只缺引擎时不拦启动。
    await upgrade.install_adapter_plugins(
        {name: required[name] for name in upgrade.HSR_ENGINE_PLUGINS}
    )


def _write_solver_input(app_root: Path, requirements: list[str]) -> None:
    operation = app_root / "runtime-state" / "operations" / OPERATION_ID
    operation.mkdir(parents=True)
    (operation / "solver-input.json").write_text(
        json.dumps({"operationId": OPERATION_ID, "requirements": requirements}),
        encoding="utf-8",
    )


def test_batch_keeps_disabled_and_unrelated_faulty_plugins_startable(
    tmp_path, monkeypatch
):
    """本批求解输入含全部未卸载插件；停用的和与本批无关、加载失败的插件不拦就绪。"""
    from app.core import Config, Plugin
    from app.core.plugin.required import ensure_required_plugins

    config_path = tmp_path / "config"
    config_path.mkdir()
    _write_solver_input(
        tmp_path,
        [
            "auto-mas-mumu-adapter>=0.2.0",
            "auto-mas-ldplayer-adapter>=0.2.0",
        ],
    )
    monkeypatch.setenv("AUTO_MAS_APP_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTO_MAS_OPERATION_ID", OPERATION_ID)
    records = [
        _core(),
        _record(
            "mumu_adapter",
            "auto-mas-mumu-adapter",
            "0.2.0",
            enabled=False,
            state=PluginState.DISABLED,
        ),
        _record(
            "ldplayer_adapter",
            "auto-mas-ldplayer-adapter",
            "0.2.0",
            loaded=False,
            state=PluginState.FAULT_LOAD,
        ),
    ]
    monkeypatch.setattr(
        type(Config.plugin_registry), "values", lambda self: iter(records)
    )
    monkeypatch.setattr(type(Plugin), "initialized", property(lambda self: True))
    ensure_required_plugins(config_path, tmp_path)


def test_batch_still_requires_installed_and_matching_versions(tmp_path):
    required = collect_required_plugins(
        tmp_path,
        operation_requirements=[
            "auto-mas-mumu-adapter>=0.3.0",
            "auto-mas-ldplayer-adapter>=0.2.0",
        ],
    )
    records = [
        _core(),
        _record("mumu_adapter", "auto-mas-mumu-adapter", "0.2.0", enabled=False),
        _record("ldplayer_adapter", "auto-mas-ldplayer-adapter", removed=True),
    ]
    missing = evaluate_required_plugins(required, records, load_errors={})
    assert [(item.package_name, item.reason) for item in missing] == [
        ("auto-mas-mumu-adapter", "version_mismatch"),
        ("auto-mas-ldplayer-adapter", "not_installed"),
    ]


def test_restore_startup_ignores_failed_batch_requirements(tmp_path, monkeypatch):
    """回退恢复带同一操作编号启动旧环境，不能拿失败批次的要求去核对旧环境。"""
    _write_solver_input(tmp_path, ["auto-mas-maa-adapter>=9.0.0"])
    monkeypatch.setenv("AUTO_MAS_APP_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTO_MAS_OPERATION_ID", OPERATION_ID)
    monkeypatch.setenv("AUTO_MAS_RESTORE_MANIFEST", str(tmp_path / "restore.json"))
    assert read_operation_requirements(tmp_path) == []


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
    required = collect_required_plugins(config_path, operation_requirements=[])
    assert [item.source for item in required] == ["core"]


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

    async def forbidden_install(*args, **kwargs):
        raise AssertionError("插件已装好，不应再装")

    monkeypatch.setattr(Plugin, "install", forbidden_install)
    monkeypatch.setattr(Plugin, "load", load)
    monkeypatch.setattr(Plugin, "enable", enable)
    monkeypatch.setattr(
        type(Config.plugin_registry), "by_name", lambda self, name: record
    )
    with pytest.raises(BusinessStartupError) as raised:
        await upgrade.install_adapter_plugins({"maa_adapter": "auto-mas-maa-adapter"})
    error = raised.value
    assert (error.stage, error.code) == (
        "plugin_load",
        "BUSINESS_REQUIRED_PLUGIN_MISSING",
    )
    (item,) = error.missing
    assert (item.plugin_name, item.package_name, item.reason, item.source) == (
        "maa_adapter",
        "auto-mas-maa-adapter",
        reason,
        "config",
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
