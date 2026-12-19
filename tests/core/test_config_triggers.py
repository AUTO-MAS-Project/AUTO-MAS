"""通过真实配置及背景任务验证命令身份、终态、准入和 owner 暂停。"""

import asyncio
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from pydantic import BaseModel, Field, PrivateAttr, ValidationError

from app.config import (
    ConfigCollection,
    ConfigEntry,
    ConfigGroup,
    Trigger,
    config_manager,
    trigger_field,
)
from app.config.core.manager import ConfigManager, TriggerUnavailable
from app.config.errors import ConfigAggregateError
from app.core.background_tasks import BackgroundTaskRegistry
from app.plugin.errors import PluginBusyError, PluginOperationError
from app.plugin.types import PluginState
from tests.core.test_plugin_cascade import cascade_plugins as cascade_plugins


class CommandConfig(ConfigEntry):
    class Action(ConfigGroup):
        run: Trigger = None
        fixed: Trigger = None

    action: Action = Field(default_factory=Action)
    _started: asyncio.Event = PrivateAttr(default_factory=asyncio.Event)
    _release: asyncio.Event = PrivateAttr(default_factory=asyncio.Event)
    _error: bool = PrivateAttr(default=False)
    _calls: int = PrivateAttr(default=0)

    @trigger_field("action.run")
    async def run_command(self):
        """记录触发器执行并等待测试放行，按测试设置决定是否抛出业务错误。"""
        self._calls += 1
        self._started.set()
        await self._release.wait()
        if self._error:
            raise ValueError("business failed")

    @trigger_field("action.fixed", finish_on_cancel=True)
    async def fixed_command(self):
        """复用相同业务行为，模拟取消后须等待结束的临界操作。"""
        await self.run_command()


SECRET = "sk-SECRET-token-123"


class _SecretModel(BaseModel):
    token: int


class LeakyConfig(ConfigEntry):
    """触发器抛带配置原值的校验错误：直接抛、包成插件错误、混在聚合错误里，以及普通错误。"""

    class Action(ConfigGroup):
        raw: Trigger = None
        wrapped: Trigger = None
        aggregate: Trigger = None
        plain: Trigger = None

    action: Action = Field(default_factory=Action)

    @trigger_field("action.raw")
    async def raw_command(self):
        _SecretModel.model_validate({"token": SECRET})

    @trigger_field("action.wrapped")
    async def wrapped_command(self):
        try:
            _SecretModel.model_validate({"token": SECRET})
        except ValidationError as exc:
            raise PluginOperationError(str(exc), payload={"name": "probe"}) from exc

    @trigger_field("action.aggregate")
    async def aggregate_command(self):
        try:
            _SecretModel.model_validate({"token": SECRET})
        except ValidationError as exc:
            raise ConfigAggregateError([exc, ValueError("other failed")]) from None

    @trigger_field("action.plain")
    async def plain_command(self):
        raise ValueError("business failed")


@pytest.mark.asyncio
async def test_trigger_failure_log_and_reason_omit_config_values(monkeypatch):
    """触发器失败告警与界面原因不带配置原值，只留错误类型、字段路径和错误类别；其余信息不少。"""
    from app.config.core import manager as manager_module

    lines: list[str] = []
    monkeypatch.setattr(
        manager_module, "trigger_logger", SimpleNamespace(warning=lines.append)
    )
    background = BackgroundTaskRegistry()
    config = LeakyConfig.build()
    await config.activate()
    dispatcher = ConfigManager()
    dispatcher.initialize_triggers(background, max_running=4)
    try:
        fields = ("raw", "wrapped", "aggregate", "plain")
        uids = {
            name: dispatcher.submit_trigger(
                config, group="action", field=name, value=True
            )
            for name in fields
        }
        assert await background.get_group("config-triggers").drain(2)
        described = "ValidationError: token（int_parsing）"
        assert sorted(lines) == sorted(
            [
                f"{config.uid} action.raw: {described}",
                f"{config.uid} action.wrapped: {described}",
                f"{config.uid} action.aggregate: {described}; ValueError: other failed",
                f"{config.uid} action.plain: business failed",
            ]
        )
        wrapped = background.public_result(uids["wrapped"])
        assert wrapped.error_code == "PluginOperationError"
        assert wrapped.message == described
        assert all(SECRET not in line for line in lines)
    finally:
        await dispatcher.shutdown_triggers()


@pytest.mark.asyncio
async def test_config_ui_reports_committed_nodes_and_trigger_transitions(monkeypatch):
    class Target(CommandConfig):
        class Info(ConfigGroup):
            name: str = "old"

        info: Info = Field(default_factory=Info)

    changes: list[frozenset[UUID]] = []
    monkeypatch.setattr(config_manager, "_ui_listener", changes.append)
    collection = ConfigCollection[Target].build([Target])
    await collection.activate()
    uid = collection.add(Target)
    await collection.commit()
    target = collection[uid]
    expected = frozenset((collection.uid, uid))
    changes.clear()

    with pytest.raises(ValueError, match="rollback"):
        async with config_manager.transaction():
            async with config_manager.transaction(new_boundary=True):
                target.info.name = "rolled back"
                await target.commit()
            assert changes == []
            raise ValueError("rollback")
    assert target.info.name == "old"
    assert changes == []

    async with config_manager.transaction():
        target.info.name = "committed"
        await target.commit()
        assert changes == []
    assert changes == [expected]
    target.info.name = "committed"
    await target.commit()
    assert changes == [expected]

    first = await target.lock_s(cascade=False)
    second = await target.lock_s(cascade=False)
    await target.unlock(first)
    assert changes == [expected, expected]
    await target.unlock(second)
    assert changes == [expected, expected, expected]

    background = BackgroundTaskRegistry()
    dispatcher = ConfigManager()
    dispatcher.bind_ui_listener(changes.append)
    dispatcher.initialize_triggers(background, max_running=1)
    monkeypatch.setattr("app.config.core.entry.config_manager", dispatcher)
    changes.clear()
    try:
        with pytest.raises(ValueError, match="rollback trigger"):
            async with dispatcher.transaction():
                target.action.run = True
                assert target.action.run is None
                raise ValueError("rollback trigger")
        assert changes == []
        assert target.action.run is None

        async with dispatcher.transaction():
            target.action.run = True
            assert target.action.run is None
            assert changes == []
        task = target.action.run
        assert task is not None
        assert changes == [expected]
        await asyncio.wait_for(target._started.wait(), timeout=2)
        dispatcher.submit_trigger(target, group="action", field="run", value=False)
        assert target.action.run == task
        assert changes == [expected, expected]
        assert await background.get_group("config-triggers").drain(2)
        assert target.action.run is None
        assert changes == [expected, expected, expected]
    finally:
        target._release.set()
        await dispatcher.shutdown_triggers()
        await background.shutdown(timeout=2)


@pytest_asyncio.fixture
async def lifecycle_triggers(cascade_plugins, monkeypatch, tmp_path):
    """将真实插件和业务触发器接入同一配置管理器，隔离背景组并确保故障探针也能结束。"""
    from app.core import plugin
    from app.core.plugin import manager as plugin_module

    manager, records = await cascade_plugins({"lifecycle_probe": ()})
    record = records["lifecycle_probe"]
    await manager.enable(record)
    work = CommandConfig.build()
    await work.activate()
    background = BackgroundTaskRegistry()
    dispatcher = ConfigManager()
    dispatcher.register_root(record.root, tmp_path / "registry.yaml")
    dispatcher.register_root(work, tmp_path / "work.yaml")
    dispatcher.initialize_triggers(
        background, max_running=3, resolve_owner=lambda _: record.uid
    )
    monkeypatch.setattr(plugin, "Plugin", manager)
    monkeypatch.setattr(plugin_module, "config_manager", dispatcher)
    try:
        yield manager, record, work, dispatcher, background
    finally:
        work._release.set()
        await background.shutdown(timeout=2)
        await dispatcher.shutdown_triggers()
        if record.info.state == PluginState.ENABLED:
            await manager.disable(record)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["disable", "reload", "unload", "uninstall"])
async def test_busy_lifecycle_leaves_running_work_and_service_available(
    lifecycle_triggers, action
):
    """其他生命周期占用互斥期间，被拒绝的操作不能取消业务触发器或关闭服务准入。"""
    manager, record, work, dispatcher, background = lifecycle_triggers
    operation = dispatcher.write_trigger(
        config_uid=work.uid, group="action", field="run", value=True
    )
    await work._started.wait()
    async with manager._hold():
        with pytest.raises(PluginBusyError):
            await getattr(manager, action)(record)
        assert background.public_result(operation).state == "running"
        assert record.info.state == PluginState.ENABLED
        assert await manager.services.require("lifecycle_probe")() is record._plugin
    work._release.set()
    assert await background.get_group("config-triggers").drain(2)
    assert background.public_result(operation).state == "succeeded"


@pytest.mark.asyncio
async def test_disable_gives_up_when_trigger_outlasts_drain_limit(
    lifecycle_triggers, monkeypatch
):
    """配置触发器一直不收尾：停用在同一上限内以「插件系统忙」拒绝，插件照常接单、触发器不受影响。"""
    from app.core.plugin import manager as plugin_module

    monkeypatch.setattr(plugin_module, "_PAUSE_DRAIN_TIMEOUT", 0.3)
    manager, record, work, dispatcher, background = lifecycle_triggers
    operation = dispatcher.write_trigger(
        config_uid=work.uid, group="action", field="fixed", value=True
    )
    await work._started.wait()
    plugin = record._plugin
    async with asyncio.timeout(5):
        with pytest.raises(PluginBusyError) as caught:
            await manager.disable(record)
    assert caught.value.message == "插件系统忙，请稍后重试"
    assert record.info.state == PluginState.ENABLED
    assert record._plugin is plugin
    assert await manager.services.require("lifecycle_probe")() is plugin
    assert background.public_result(operation).state == "running"
    # 暂停已撤回：这个插件的配置操作照常受理。
    second = CommandConfig.build()
    await second.activate()
    dispatcher.submit_trigger(second, group="action", field="run", value=True)
    second._release.set()
    work._release.set()
    assert await background.get_group("config-triggers").drain(2)
    assert background.public_result(operation).state == "succeeded"
    await manager.disable(record)
    assert record.info.state == PluginState.DISABLED


@pytest.mark.asyncio
async def test_duplicate_busy_failure_and_repeatable_result():
    """验证同一触发器去重、容量拒绝、失败记录以及完成结果可重复查询。"""
    background = BackgroundTaskRegistry()
    first, second = CommandConfig.build(), CommandConfig.build()
    await first.activate()
    await second.activate()
    dispatcher = ConfigManager()
    dispatcher.initialize_triggers(background, max_running=1)
    try:
        uid = dispatcher.submit_trigger(first, group="action", field="run", value=True)
        assert (
            dispatcher.submit_trigger(first, group="action", field="run", value=True)
            == uid
        )
        with pytest.raises(TriggerUnavailable, match="busy"):
            dispatcher.submit_trigger(second, group="action", field="run", value=True)
        await first._started.wait()
        first._error = True
        first._release.set()
        assert await background.get_group("config-triggers").drain(2)
        assert first._calls == 1
        assert background.public_result(uid).state == "failed"
        assert background.public_result(uid).error_code == "ValueError"
        assert background.public_result(uid).state == "failed"
    finally:
        await dispatcher.shutdown_triggers()


@pytest.mark.asyncio
async def test_prestart_cancel_and_protected_owner_pause():
    """验证开始前取消和插件暂停会正确等待临界操作，暂停期间拒绝新请求。"""
    background = BackgroundTaskRegistry()
    entry = CommandConfig.build()
    await entry.activate()
    owner = uuid4()
    dispatcher = ConfigManager()
    dispatcher.initialize_triggers(
        background, max_running=1, resolve_owner=lambda _: owner
    )
    try:
        uid = dispatcher.submit_trigger(entry, group="action", field="run", value=True)
        assert (
            dispatcher.submit_trigger(entry, group="action", field="run", value=False)
            == uid
        )
        assert await background.get_group("config-triggers").drain(1)
        assert background.public_result(uid).state == "cancelled"
        assert entry._calls == 0
        uid = dispatcher.submit_trigger(
            entry, group="action", field="fixed", value=True
        )
        await entry._started.wait()
        entered = asyncio.Event()

        async def pause():
            """进入插件暂停上下文并断言新增操作被拒绝，再通知测试已完成在途操作等待。"""
            async with dispatcher.pause_trigger_owners([owner]):
                entered.set()
                with pytest.raises(TriggerUnavailable, match="owner_stopping"):
                    dispatcher.submit_trigger(
                        entry, group="action", field="run", value=True
                    )

        waiter = asyncio.create_task(pause())
        await asyncio.sleep(0)
        assert not entered.is_set()
        entry._release.set()
        await waiter
        assert background.public_result(uid).state == "succeeded"
        uid = dispatcher.submit_trigger(entry, group="action", field="run", value=True)
        assert await background.get_group("config-triggers").drain(1)
        assert background.public_result(uid).state == "succeeded"
    finally:
        await dispatcher.shutdown_triggers()


@pytest.mark.asyncio
@pytest.mark.parametrize("waiting", ["cancel", "pause", "shutdown"])
async def test_trigger_cleanup_precedes_lifecycle_return(waiting):
    """取消、插件停用和程序退出都等待字段完成回收。"""
    background = BackgroundTaskRegistry()
    config = CommandConfig.build()
    await config.activate()
    owner = uuid4()
    manager = ConfigManager()
    manager.initialize_triggers(
        background, max_running=1, resolve_owner=lambda _: owner
    )
    uid = manager.submit_trigger(config, group="action", field="run", value=True)
    await asyncio.wait_for(config._started.wait(), 1)
    try:
        if waiting == "cancel":
            assert (
                manager.submit_trigger(config, group="action", field="run", value=False)
                == uid
            )
            assert await background.get_group("config-triggers").drain(1)
        elif waiting == "pause":
            async with manager.pause_trigger_owners([owner]):
                assert config.action.run is None
        else:
            await manager.shutdown_triggers()
        assert config.action.run is None
        if waiting == "shutdown":
            assert background.public_result(uid) is None
        else:
            assert background.public_result(uid).state == "cancelled"
    finally:
        await manager.shutdown_triggers()


@pytest.mark.asyncio
async def test_field_cancel_waits_for_protected_handler_and_skips_null(monkeypatch):
    from app.config.core import entry

    config = CommandConfig.build()
    await config.activate()
    background = BackgroundTaskRegistry()
    manager = ConfigManager()
    manager.initialize_triggers(background, max_running=1)
    monkeypatch.setattr(entry, "config_manager", manager)
    try:
        assert config.write_trigger("action", "fixed", False) is None
        uid = config.write_trigger("action", "fixed", True)
        await asyncio.wait_for(config._started.wait(), 1)
        await config.update(CommandConfig.model_validate({"action": {"fixed": None}}))
        assert background.public_result(uid).state == "running"
        await config.update(CommandConfig.model_validate({"action": {"fixed": False}}))
        await asyncio.sleep(0)
        assert config.action.fixed == uid
        assert background.public_result(uid).state == "cancelling"
        hints = {hint["field"]: hint for hint in config.ui.hints["action"]}
        assert hints["fixed"]["state"] == "cancelling"
        assert not hints["fixed"]["cancellable"] and hints["run"]["cancellable"]
        assert config.write_trigger("action", "fixed", True) == uid
        config._release.set()
        assert await background.get_group("config-triggers").drain(1)
        assert config.action.fixed is None
        assert background.public_result(uid).state == "cancelled"
        assert config._calls == 1
    finally:
        config._release.set()
        await manager.shutdown_triggers()


@pytest.mark.asyncio
async def test_public_summaries_do_not_fill_execution_slots_or_cross_groups():
    background = BackgroundTaskRegistry()
    public = background.register_group(
        "public", max_running=1, max_retained=1, public_capacity=2
    )
    private = background.register_group("private", max_running=1, max_retained=1)
    other = background.register_group(
        "other", max_running=1, max_retained=1, public_capacity=1
    )

    async def complete(group):
        handle = group.spawn(
            lambda: asyncio.sleep(0, result="private"), retain_result=False
        )
        assert handle is not None
        assert await handle.wait_done(1)
        return handle.uid

    hidden = private.spawn(lambda: asyncio.sleep(0, result="internal"))
    assert hidden and background.public_result(hidden.uid) is None
    assert await hidden.wait_done(1)
    assert background.public_result(hidden.uid) is None
    assert (await hidden.wait_take()).unwrap() == "internal"
    isolated = await complete(other)
    first, second = await complete(public), await complete(public)
    assert background.public_result(first).state == "succeeded"
    third = await complete(public)
    assert background.public_result(first) is None
    assert background.public_result(second).state == "succeeded"
    assert background.public_result(third).state == "succeeded"
    for _ in range(250):
        await complete(public)
    assert background.public_result(third) is None
    assert background.public_result(isolated).state == "succeeded"
    await background.shutdown()
    assert background.public_result(isolated) is None


@pytest.mark.asyncio
async def test_trigger_receipt_reuse_cancel_and_nested_rollback(monkeypatch):
    config = CommandConfig.build()
    await config.activate()
    registry = BackgroundTaskRegistry()
    dispatcher = ConfigManager()
    dispatcher.initialize_triggers(registry, max_running=1)
    monkeypatch.setattr(config_manager, "_trigger_group", dispatcher._trigger_group)
    start = CommandConfig.model_validate({"action": {"run": True}})
    try:
        with config_manager.collect_trigger_tasks(config) as tasks:
            with pytest.raises(ValueError, match="rollback"):
                async with config_manager.transaction():
                    await config.update(start)
                    raise ValueError("rollback")
            assert tasks == {} and config.action.run is None
            async with config_manager.transaction():
                async with config_manager.transaction(new_boundary=True):
                    await config.update(start)
                assert not tasks
        assert tasks == {"action.run": config.action.run}
        await asyncio.wait_for(config._started.wait(), 1)
        with config_manager.collect_trigger_tasks(config) as reused:
            await asyncio.create_task(config.update(start))
            assert not reused
            await config.update(start)
        assert reused == tasks and config._calls == 1
        with config_manager.collect_trigger_tasks(config) as cancelled:
            await config.update(
                CommandConfig.model_validate({"action": {"run": False}})
            )
        assert cancelled == tasks
        assert await registry.get_group("config-triggers").drain(1)
        assert registry.public_result(tasks["action.run"]).state == "cancelled"
    finally:
        config._release.set()
        await registry.shutdown()


@pytest.mark.asyncio
async def test_active_triggers_and_install_progress_message():
    """运行中的配置触发器可列出分组/字段，背景任务状态带出安装步骤文本。"""
    from app.plugin.uv import progress

    background = BackgroundTaskRegistry()
    config = CommandConfig.build()
    await config.activate()
    dispatcher = ConfigManager()
    dispatcher.initialize_triggers(background, max_running=1)
    try:
        uid = dispatcher.submit_trigger(config, group="action", field="run", value=True)
        await asyncio.wait_for(config._started.wait(), 2)
        assert dispatcher.active_triggers() == [
            (config.uid, "action", "run", uid, False)
        ]
        progress.begin("正在准备安装插件…")
        assert background.public_result(uid).message == "正在准备安装插件…"
        progress.note("正在下载 foo（1 MB）…")
        assert background.public_result(uid).message == "正在下载 foo（1 MB）…"
        progress.on_uv_line(
            "Downloading bar (2MiB)\nInstalled 2 packages in 1ms\n + a==1\n + b==2\n"
        )
        assert background.public_result(uid).message == "正在写入依赖（2/2）：b==2"
        progress.end()
        assert background.public_result(uid).message is None
        config._release.set()
        assert await background.get_group("config-triggers").drain(2)
        assert background.public_result(uid).state == "succeeded"
        assert dispatcher.active_triggers() == []
    finally:
        progress.end()
        config._release.set()
        await dispatcher.shutdown_triggers()


@pytest.mark.asyncio
async def test_active_plugin_installations_keep_waiting_restart_record(monkeypatch):
    """下载已结束但等待重启的安装记录仍要出现在全局下载入口。"""
    from app.api import plugin as plugin_api
    from app.plugin.uv import environment

    meta_id, installation_id = uuid4(), uuid4()
    record = SimpleNamespace(
        progress=SimpleNamespace(
            state="waiting_restart",
            metaId=meta_id,
            message="插件依赖已准备，需要重启后端完成安装",
            installationId=installation_id,
        )
    )
    monkeypatch.setattr(plugin_api.config_manager, "active_triggers", lambda: [])
    monkeypatch.setattr(environment, "read_installation", lambda: record)

    result = await plugin_api.get_active_plugin_installations()

    assert len(result.data) == 1
    assert result.data[0].configUid == meta_id
    assert result.data[0].message == "插件依赖已准备，需要重启后端完成安装"
    assert result.data[0].state == "waiting_restart"
    assert result.data[0].installationId == installation_id
    assert result.data[0].cancelling is False

    # 同一条目仍在运行触发器时以运行态为准，不重复返回待重启记录。
    monkeypatch.setattr(
        plugin_api.config_manager,
        "active_triggers",
        lambda: [(meta_id, "info", "install", uuid4(), False)],
    )
    running = await plugin_api.get_active_plugin_installations()
    assert [(item.configUid, item.state) for item in running.data] == [
        (meta_id, "running")
    ]
