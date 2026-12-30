"""插件引导、配置所有权及公开调用收敛的隔离集成。"""

import asyncio
import json
import sys
from typing import cast

import pytest
from pydantic import Field

from app.config import ConfigCollection, ConfigGroup, config_manager
from app.core.plugin.manager import _PluginManager
from app.models.config import (
    PluginConfig,
    PluginMeta,
    PluginRecord,
    PluginRegistryCollection,
)
from app.plugin.base import BasePlugin, ScriptAdapterPlugin
from app.plugin.base.game import GameAdapterPlugin
from app.plugin.calls import CallGate
from app.plugin.errors import (
    PluginBusyError,
    PluginOperationError,
    PluginPrecheckError,
)
from app.plugin.types import PluginState


def test_disable_button_stays_available_for_intent_left_on_faulty_record():
    """故障记录只要还留着启用意图就可停用，否则用户没法让出错的插件下次别再拉起。"""
    faulty = PluginRecord.build(
        info={"plugin_name": "faulty", "state": "fault_runtime", "enabled": True}
    )
    spent = PluginRecord.build(
        info={"plugin_name": "spent", "state": "fault_runtime", "enabled": False}
    )

    def editable(record: PluginRecord) -> bool:
        """按插件中心取值方式读出停用按钮是否可点。"""
        hints = record._get_ui_hints()["info"]
        return next(h for h in hints if h.get("field") == "disable").get(
            "editable", False
        )

    assert editable(faulty) is True
    assert editable(spent) is False


@pytest.mark.asyncio
async def test_purge_confirmed_uninstalls_removes_all_records_and_configs(
    isolated_app_paths, monkeypatch, tmp_path
):
    """确认卸载后应同时清掉多条残留登记与配置，不能因删除节点后读取旧记录而中断。"""
    from app.core.i18n import PluginResources

    config = isolated_app_paths
    registry = PluginRegistryCollection.build(
        [PluginRecord], file=config.config_path / "plugins-test.yaml"
    )
    await registry.activate()
    monkeypatch.setattr(config, "plugin_registry", registry)
    for name in ("gone_a", "gone_b", "stay"):
        registry.add(
            PluginRecord,
            payload={
                "info": {
                    "plugin_name": name,
                    "package_name": name,
                    "source": "installed",
                    "state": "disabled",
                    "code_drift": "package_removed" if name != "stay" else "normal",
                }
            },
        )
    await registry.commit()
    plugin_config_dir = config.config_path / "plugins"
    plugin_config_dir.mkdir(parents=True)
    for name in ("gone_a", "gone_b", "stay"):
        (plugin_config_dir / f"{name}.yaml").write_text("x: 1", encoding="utf-8")

    app_root = tmp_path / "app-root"
    active_path = app_root / "runtime-state" / "operations" / "active.json"
    active_path.parent.mkdir(parents=True)
    operation_id = "01K9T1B000A1B2C3D4E5F6G7H8"
    active_path.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "handoffProtocol": 1,
                "writer": "electron",
                "operationId": operation_id,
                "status": "in_progress",
                "stage": "verifying_boot",
                "userDecisions": {
                    "confirmedUninstalls": ["gone_a", "gone_b"],
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("AUTO_MAS_APP_ROOT", str(app_root))
    monkeypatch.setenv("AUTO_MAS_OPERATION_ID", operation_id)
    removed_resources: list[str] = []

    async def remove_package(name: str) -> None:
        removed_resources.append(name)

    monkeypatch.setattr(PluginResources, "remove_package", remove_package)

    await _PluginManager()._purge_confirmed_uninstalls()

    assert [record.info.plugin_name for record in registry.values()] == ["stay"]
    assert sorted(path.name for path in plugin_config_dir.iterdir()) == ["stay.yaml"]
    assert sorted(removed_resources) == ["gone_a", "gone_b"]


@pytest.mark.asyncio
@pytest.mark.parametrize("managed", [False, True])
async def test_bootstrap_core_with_separate_source_and_user_directories(
    isolated_app_paths, monkeypatch, tmp_path, managed
):
    """验证源码与用户工作目录分离时仍能发现 core SDK，并将用户配置保存在工作目录。"""
    config = isolated_app_paths
    registry = PluginRegistryCollection.build(
        [PluginRecord], file=config.config_path / "plugins-test.yaml"
    )
    catalog = ConfigCollection[PluginMeta].build([PluginMeta])
    await registry.activate()
    await catalog.activate()
    monkeypatch.setattr(config, "plugin_registry", registry)
    monkeypatch.setattr(config, "plugin_catalog", catalog)
    monkeypatch.syspath_prepend(
        str(config.source_path / "plugins" / "auto_mas_core" / "src")
    )
    if managed:
        app_root = tmp_path / "runtime-root"
        state = app_root / "runtime-state" / "environment.json"
        state.parent.mkdir(parents=True)
        state.write_text(json.dumps({"status": "ready_to_start"}), encoding="utf-8")
        venv = app_root / "runtime" / "environment" / "venv"
        venv.mkdir(parents=True)
        (venv / "auto-mas-managed-plugins.marker").touch()
        monkeypatch.setenv("AUTO_MAS_APP_ROOT", str(app_root))
        monkeypatch.setattr(
            sys, "prefix", str(app_root / "runtime" / "environment" / "venv")
        )
    legacy = config.plugins_path / "pypi"
    manager = _PluginManager()
    try:
        await manager.initialize()
        core = registry.by_name("auto_mas_core")
        assert core is not None
        assert core.info.is_core
        assert core.info.enabled
        assert core.info.state == PluginState.ENABLED
        if managed:
            assert core.info.source == "local"
            assert not legacy.exists()
            assert not hasattr(manager, "install")
            assert not hasattr(manager, "uninstall")
        await manager.shutdown()
        assert core.info.enabled
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("plugin_name", "version", "minimum"),
    [
        ("maa_adapter", "0.1.9", "0.1.10"),
        ("whimbox_adapter", "0.1.2", "0.1.3"),
        ("okww_adapter", "0.1.0", "0.1.2"),
    ],
)
async def test_declared_adapter_minimum_blocks_load_and_enable_without_configs(
    plugin_name, version, minimum, monkeypatch
):
    from app.plugin.runtime import loader, version_plugins

    # 只模拟声明了迁移下限的宿主，不依赖当前版本是否仍处于迁移期。
    project = f'[tool.auto-mas.config-signal-minimums]\n{plugin_name} = "{minimum}"\n'
    monkeypatch.setattr(
        version_plugins,
        "_active_minimums",
        lambda: version_plugins.config_signal_minimums(project),
    )

    def unexpected_load(_record):
        pytest.fail("旧插件在版本检查前被导入")

    monkeypatch.setattr(loader, "load", unexpected_load)
    record = PluginRecord.build(
        info={
            "plugin_name": plugin_name,
            "import_name": plugin_name,
            "state": "disabled",
            "source": "installed",
            "version": version,
        }
    )
    await record.activate()
    manager = _PluginManager()
    with pytest.raises(PluginPrecheckError) as load_error:
        await manager.load(record)
    assert load_error.value.payload["minimum"] == minimum

    record._plugin_cls = ScriptAdapterPlugin
    with pytest.raises(PluginPrecheckError) as enable_error:
        await manager.enable(record)
    assert enable_error.value.payload["minimum"] == minimum
    assert record.info.state == PluginState.DISABLED
    assert record._plugin is None


@pytest.mark.asyncio
async def test_unlisted_adapter_with_retired_config_hook_cannot_enable():
    class ThirdPartyAdapter(ScriptAdapterPlugin):
        async def on_user_added(self, script, user):
            raise AssertionError("旧钩子不再被宿主调用")

    record = PluginRecord.build(
        info={"plugin_name": "third_party", "state": "disabled", "source": "local"}
    )
    await record.activate()
    record._plugin_cls = ThirdPartyAdapter

    with pytest.raises(PluginPrecheckError, match="仍使用已停用的托管配置钩子"):
        await _PluginManager().enable(record)
    assert record.info.state == PluginState.DISABLED
    assert record._plugin is None


@pytest.mark.asyncio
async def test_retained_service_method_stops_admission_and_waits_inflight():
    """验证外部持有的服务方法在插件停止时拒绝新调用，同时等待已进入调用结束。"""
    gate = CallGate()
    started, release = asyncio.Event(), asyncio.Event()

    async def service():
        """提供可由测试事件延迟完成的真实异步调用，供验证生命周期等待。"""
        started.set()
        await release.wait()
        return 42

    retained = gate.wrap(service)
    active = asyncio.create_task(retained())
    await started.wait()
    gate.accepting = False
    with pytest.raises(PluginBusyError):
        await retained()
    drain = asyncio.create_task(gate.drain())
    await asyncio.sleep(0)
    assert not drain.done()
    release.set()
    assert await active == 42
    await drain


@pytest.mark.asyncio
async def test_self_drain_does_not_exclude_independent_child_call():
    """自禁用仍须等待在当前调用中创建的独立任务，不能把继承上下文当作同一调用。"""
    gate = CallGate()
    started, release = asyncio.Event(), asyncio.Event()

    async def child():
        """保持独立服务调用在途，供父调用请求排空。"""
        started.set()
        await release.wait()

    async def parent():
        """创建独立调用后请求自排空，必须等子调用退出才能继续。"""
        task = asyncio.create_task(gate.wrap(child)())
        try:
            await started.wait()
            gate.accepting = False
            with pytest.raises(TimeoutError):
                async with asyncio.timeout(0.05):
                    await gate.drain()
            release.set()
            await task
            async with asyncio.timeout(1):
                await gate.drain()
        finally:
            release.set()
            await task

    await gate.wrap(parent)()


@pytest.mark.asyncio
async def test_config_save_failure_keeps_owned_root_registered(
    isolated_app_paths, monkeypatch
):
    """禁用写盘失败后再次启用保留设置。"""
    from app.utils.common import io

    class Settings(PluginConfig):
        class Data(ConfigGroup):
            value: str = "original"

        data: Data = Field(default_factory=Data)

    class Example(BasePlugin):
        config_class = Settings

    registry = PluginRegistryCollection.build([PluginRecord])
    await registry.activate()
    monkeypatch.setattr(isolated_app_paths, "plugin_registry", registry)
    uid = registry.add(
        PluginRecord,
        payload={
            "info": {
                "plugin_name": "example",
                "package_name": "example",
                "source": "installed",
                "state": "disabled",
            }
        },
    )
    await registry.commit()
    record = registry[uid]
    record._plugin_cls = Example
    manager = _PluginManager()
    await manager.enable(record)
    await config_manager.flush()
    root = record._config
    assert isinstance(root, Settings)
    path = isolated_app_paths.config_path / "plugins/example.yaml"
    write = io.write_file

    def fail(*args, **kwargs):
        """模拟磁盘空间不足导致配置写入失败。"""
        raise OSError("disk full")

    monkeypatch.setattr(io, "write_file", fail)
    root.data.value = "user unsaved setting"
    await root.commit()
    with pytest.raises(PluginOperationError, match="disk full"):
        await manager.disable(record)
    assert record._config is root
    assert config_manager.get_file(root) == path
    monkeypatch.setattr(io, "write_file", write)
    try:
        await manager.enable(record)
        assert isinstance(record._config, Settings)
        assert record._config.data.value == "user unsaved setting"
        await config_manager.flush()
        assert io.read_dict_file(path)["data"]["value"] == "user unsaved setting"
        assert (
            sum(
                config_manager.get_file(item) == path
                for item in config_manager.iter_persist_roots()
            )
            == 1
        )
    finally:
        if uid in registry and record.info.state == PluginState.ENABLED:
            await manager.disable(record)


@pytest.mark.asyncio
async def test_i18n_sources_keep_disabled_resources_and_remove_full_namespace(tmp_path):
    """验证插件停用仍保留语言资源，完整移除时删除该插件命名空间的全部消息。"""
    import json

    from app.core.i18n import LOCALE_FILES, I18nManager
    from app.plugin.types import plugin_locale

    core = tmp_path / "core"
    plugin = tmp_path / "plugin"
    core.mkdir()
    plugin.mkdir()
    for filename in LOCALE_FILES.values():
        (core / filename).write_text(
            json.dumps({"core.label": "Host"}), encoding="utf-8"
        )
    path = plugin / "en.json"
    path.write_text(json.dumps({"plugins.example.title": "Plugin"}), encoding="utf-8")
    manager = I18nManager(core)
    manager.set_plugin_sources({"example": plugin})
    first, revision = await manager.get_messages("en-US")
    assert (
        cast(dict[str, dict[str, str]], first["plugins"])["example"]["title"]
        == "Plugin"
    )
    token = plugin_locale.set("ja-JP")
    try:
        assert manager.plugin_text("example", "title") == "Plugin"
    finally:
        plugin_locale.reset(token)
    # 禁用不移除可读来源；卸载或代码来源移除才改变 source 集合。
    assert (await manager.get_messages("en-US"))[1] == revision
    manager.set_plugin_sources({})
    removed, second_revision = await manager.get_messages("en-US")
    assert second_revision != revision
    assert "plugins" not in removed
    assert manager.plugin_text("example", "title") == "plugins.example.title"
    assert cast(dict[str, str], removed["core"])["label"] == "Host"


@pytest.mark.asyncio
async def test_game_reload_preserves_device_identity_and_rebinds_signals(monkeypatch):
    """验证游戏插件重载保留配置及设备身份，同时重新绑定生命周期信号。"""

    from app.config import DualKeyCollection, collection
    from app.core import Config
    from app.core.game_manager import GameManager
    from app.core.plugin import Plugin
    from app.core.plugin.extensions import GameAdapterRuntime
    from app.models.config import GameDeviceEntry, GameEntry, ScriptEntry
    from app.plugin.base.game import GameControl, GameTypeDecl
    from app.plugin.types import LifecycleContext

    class Device(GameDeviceEntry):
        pass

    class Game(GameEntry):
        devices: DualKeyCollection[Device] = collection(  # pyright: ignore[reportIncompatibleVariableOverride]
            Device, collection_type=DualKeyCollection
        )

    class Control(GameControl):
        async def refresh(self):
            """记录控制器已执行刷新，供验证重载后控制器接线。"""
            self.refreshed = True

        async def open(self, *args, **kwargs):
            """提供测试控制器的空启动实现，本用例只验证注册与重载。"""
            pass

        async def close(self, *args, **kwargs):
            """提供测试控制器的空关闭实现，避免引入真实设备操作。"""
            pass

        async def show(self, *args, **kwargs):
            """提供测试控制器的空显示实现，满足游戏控制协议。"""
            pass

        async def hide(self, *args, **kwargs):
            """提供测试控制器的空隐藏实现，满足游戏控制协议。"""
            pass

        async def minimize(self, *args, **kwargs):
            """提供测试控制器的空最小化实现，满足窗口控制协议。"""
            pass

        async def maximize(self, *args, **kwargs):
            """提供测试控制器的空最大化实现，满足窗口控制协议。"""
            pass

    games = ConfigCollection[GameEntry].build([Game])
    await games.activate()
    uid = games.add(Game, payload={"info": {"name": "retained"}})
    await games.commit()
    old = games[uid]
    device_uid = old.devices.add(Device)
    await old.devices.commit()
    old_control = GameManager.create_control(config=old, control_class=Control)
    new_device = type("Device", (GameDeviceEntry,), {})
    new_game = type(
        "Game",
        (GameEntry,),
        {
            "__annotations__": {"devices": DualKeyCollection[new_device]},
            "devices": collection(new_device, collection_type=DualKeyCollection),
        },
    )
    record = PluginRecord.build(
        info={"plugin_name": "example", "lifecycle_context": LifecycleContext.RELOAD}
    )
    await record.activate()

    async def search():
        """返回空发现列表，使重载测试不访问真实设备。"""
        return []

    class Adapter(GameAdapterPlugin):
        game_type_key = "example"
        decl = GameTypeDecl(new_game, new_device, Control, search)

    plugin = Adapter(record=record)
    monkeypatch.setattr(Config, "GameConfig", games)
    monkeypatch.setitem(
        Plugin.game_types, record.uid, GameTypeDecl(Game, Device, Control, search)
    )
    received = []

    async def removed(sender, event):
        """记录配置移除信号的设备标识，供检查重载后的信号绑定次数。"""
        received.append(event.uid)

    empty_scripts = ConfigCollection[ScriptEntry].build([ScriptEntry])
    await empty_scripts.activate()
    monkeypatch.setitem(config_manager._collections, "ScriptConfig", empty_scripts)
    type(old.devices).connect(removed, kind="remove")
    try:
        await GameAdapterRuntime(plugin).system_enable()
        current = games[uid]
        assert isinstance(current, new_game) and current is not old
        assert current.info.name == "retained"
        assert list(current.devices.keys()) == [device_uid]
        assert isinstance(current.devices[device_uid], new_device)
        assert current._game_control is not old_control
        assert isinstance(current._game_control, Control)
        assert current._game_control.refreshed
        current.devices.remove(device_uid)
        await current.devices.commit()
        assert received == [device_uid]
    finally:
        type(old.devices).disconnect(removed, kind="remove")
