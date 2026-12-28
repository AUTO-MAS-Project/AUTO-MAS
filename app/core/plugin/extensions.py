"""宿主负责的扩展类型登记、锁检查与回滚。"""

from __future__ import annotations

import weakref
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from app.config import (
    ConfigCollection,
    ConfigEntry,
    ConfigNode,
    NodeState,
    config_manager,
)
from app.models.config import ToolEntry
from app.plugin.types import LifecycleContext, PluginState

if TYPE_CHECKING:
    from app.models.config import PluginRecord
    from app.plugin.base.game import GameAdapterPlugin, GameTypeDecl
    from app.plugin.base.script import ScriptAdapterPlugin, ScriptTypeDecl
    from app.plugin.base.tool import ToolPlugin


def _locked_subtree(node: ConfigNode) -> bool:
    return node.is_locked or any(
        _locked_subtree(child) for child in node.iter_children()
    )


async def _register_type[T: ConfigNode](
    collection: ConfigCollection[T], cls: type[T], previous: type[T] | None
) -> bool:
    """返回是否新增登记。清理回滚后，普通启用也可能需要替换本插件留下的旧类。"""
    if collection.activation_state == NodeState.INACTIVE:
        collection.register_initial_type(cls)
        return True

    if previous is not None and previous.__name__ != cls.__name__:
        raise ValueError(f"重载不能改变配置类名：{previous.__name__}")
    current = collection.entry_types.get(cls.__name__)
    if current is None:
        collection.add_type(cls)
    elif current is not previous:
        raise ValueError(f"Entry 类型名冲突: {cls.__name__!r} 已由其他类型占用")
    elif current is cls:
        return False
    else:
        collection.reload_type(cls)
    await collection.commit()
    return current is None


async def _remove_type[T: ConfigNode](
    collection: ConfigCollection[T], entry_cls: type[T]
) -> None:
    if collection.entry_types.get(entry_cls.__name__) is not entry_cls:
        return
    if collection.activation_state == NodeState.INACTIVE:
        collection.remove_initial_type(entry_cls)
    else:
        collection.remove_type(entry_cls)
        await collection.commit()


class _ExtensionRuntime:
    def __init__(
        self, plugin: GameAdapterPlugin | ScriptAdapterPlugin | ToolPlugin
    ) -> None:
        """保存插件名称及注册记录的弱引用，让宿主适配接线不延长插件实例的存活时间。"""
        self._record_ref = weakref.ref(plugin.record)
        self.plugin_name = plugin.plugin_name

    @property
    def record(self) -> PluginRecord:
        """取得仍存活的插件注册记录，记录已回收时明确报告接线失效。"""
        record = self._record_ref()
        if record is None:
            raise RuntimeError("插件注册表项已回收")
        return record

    @property
    def lifecycle_context(self) -> LifecycleContext:
        """将记录中的生命周期上下文转换为枚举，供注册与恢复流程选择对应语义。"""
        return LifecycleContext(self.record.info.lifecycle_context)


@dataclass
class GameRegistrationSnapshot:
    """游戏适配回滚记录：新增类型标志与重载前的类。"""

    previous: GameTypeDecl | None
    game_type_added: bool = False


@dataclass
class ScriptRegistrationSnapshot:
    """保存本插件上一次的声明和本次新增的类型。"""

    previous: ScriptTypeDecl | None
    script_type_added: bool = False
    plan_type_added: bool = False


class GameAdapterRuntime(_ExtensionRuntime):
    def __init__(self, plugin: GameAdapterPlugin) -> None:
        """绑定游戏、设备和控制器声明，并初始化宿主注册失败时使用的回滚快照。"""
        super().__init__(plugin)
        self.decl = plugin.decl
        self.game_class = plugin.game_class
        self.device_class = plugin.device_class
        self.control_class = plugin.control_class
        self._system_rollback: GameRegistrationSnapshot | None = None

    def instances(self) -> Iterable[ConfigNode]:
        """从宿主游戏配置集合中筛选属于当前游戏插件的实例，供生命周期处理。"""
        from app.core import Config

        return tuple(
            entry
            for entry in Config.GameConfig.values()
            if isinstance(entry, self.game_class)
        )

    def precheck_locks(self) -> None:
        """用本类创建的游戏配置若已锁定，则无法停用或重载。"""
        from app.core import Config
        from app.plugin.errors import PluginPrecheckError

        game_class = self.game_class
        for entry in Config.GameConfig.values():
            if not isinstance(entry, game_class) or not _locked_subtree(entry):
                continue
            raise PluginPrecheckError(
                f"用 {game_class.__name__} 创建的游戏配置 {entry.uid} 已锁定，"
                f"无法禁用/重载/卸载",
                payload={
                    "plugin": self.plugin_name,
                    "game_uid": str(entry.uid),
                    "script_type": game_class.__name__,
                },
            )

    async def system_enable(self) -> None:
        """按语境登记或重载游戏配置类；reload 时保留游戏及嵌套设备身份。

        顺序：快照 → 类型表 → ``Plugin.game_types``。
        成功后保留 ``_system_rollback``，供同一次 enable 在 system_enable 之后失败时回滚。
        """
        from app.core import Config
        from app.core.game_manager import GameManager
        from app.core.plugin import Plugin

        if (
            self.lifecycle_context == LifecycleContext.RELOAD_CASCADE
            and self.record.uid in Plugin.game_types
        ):
            return
        game_class = self.game_class
        device_class = self.device_class
        control_class = self.control_class

        rb = GameRegistrationSnapshot(Plugin.game_types.get(self.record.uid))
        self._system_rollback = rb
        rb.game_type_added = await _register_type(
            Config.GameConfig,
            game_class,
            rb.previous.game_class if rb.previous else None,
        )
        if not rb.game_type_added:
            for entry in list(Config.GameConfig.values()):
                if not isinstance(entry, game_class):
                    continue
                # 父配置重建时已按新声明还原嵌套设备及 UID；单独动态登记的类型才另行换类。
                existing = entry.devices.entry_types.get(device_class.__name__)
                if existing is not None and existing is not device_class:
                    entry.devices.reload_type(device_class)
                    await entry.devices.commit()
                ctrl = GameManager.create_control(
                    config=entry, control_class=control_class
                )
                from app.models.config.game import game_control_created

                await game_control_created.send_async(entry, control=ctrl)
                await ctrl.refresh()
        elif Config.GameConfig.activation_state == NodeState.ACTIVE:
            for entry in list(Config.GameConfig.values()):
                if not isinstance(entry, game_class):
                    continue
                if device_class.__name__ not in entry.devices.entry_types:
                    entry.devices.add_type(device_class)
                    await entry.devices.commit()
                existing_control = entry._game_control
                if existing_control is None:
                    existing_control = GameManager.create_control(
                        config=entry, control_class=control_class
                    )
                    from app.models.config.game import game_control_created

                    await game_control_created.send_async(
                        entry, control=existing_control
                    )

        assert self.decl is not None
        Plugin.game_types[self.record.uid] = self.decl

    async def system_disable(self) -> None:
        """普通禁用：类型表 → 目录 → 清快照。重载语境三步都不做。"""
        from app.core import Config
        from app.core.plugin import Plugin

        if self.lifecycle_context in {
            LifecycleContext.RELOAD,
            LifecycleContext.RELOAD_CASCADE,
        }:
            return

        # ── 1. 类型表 ──
        await _remove_type(Config.GameConfig, self.game_class)
        # ── 2. 搜索/展示目录（仅本适配写入，也仅此处与 rollback 摘掉）──
        Plugin.game_types.pop(self.record.uid, None)
        # ── 3. 清快照 ──
        self._system_rollback = None

    async def system_rollback(
        self,
        during: PluginState,
        lifecycle_context: LifecycleContext,
        exc: BaseException,
    ) -> None:
        """按 ``_system_rollback`` 对称回退；终态顺序与 disable 一致：类型表 → 目录 → 清快照。"""
        _ = exc
        from app.core import Config
        from app.core.plugin import Plugin

        rb = self._system_rollback
        if during == PluginState.ENABLING:
            if rb is None or lifecycle_context == LifecycleContext.RELOAD_CASCADE:
                return
            games = Config.GameConfig
            if rb.game_type_added:
                await _remove_type(games, self.game_class)
            elif (
                rb.previous
                and games.entry_types.get(self.game_class.__name__) is self.game_class
            ):
                from app.core.game_manager import GameManager

                games.reload_type(rb.previous.game_class)
                await games.commit()
                for entry in games.values():
                    if isinstance(entry, rb.previous.game_class):
                        GameManager.create_control(
                            config=entry, control_class=rb.previous.control_class
                        )
            if rb.previous:
                Plugin.game_types[self.record.uid] = rb.previous
            else:
                Plugin.game_types.pop(self.record.uid, None)
            self._system_rollback = None
            return

        if during in {PluginState.DISABLING, PluginState.UNLOADING}:
            await self.system_disable()


class ScriptAdapterRuntime(_ExtensionRuntime):
    def __init__(self, plugin: ScriptAdapterPlugin) -> None:
        """绑定脚本、用户和计划声明，初始化脚本配置注册的回滚快照。"""
        super().__init__(plugin)
        self.decl = plugin.decl
        self.script_type = plugin.script_type
        self.plan_type = plugin.plan_type
        self._system_rollback: ScriptRegistrationSnapshot | None = None

    def instances(self) -> Iterable[ConfigNode]:
        """从宿主脚本配置集合中筛选属于当前专项插件的实例，供卸载、重载等流程处理。"""
        from app.core import Config

        return tuple(
            entry
            for entry in Config.ScriptConfig.values()
            if type(entry) is self.script_type
        )

    def precheck_locks(self) -> None:
        """托管、账号或计划仍被任务占用时，整次拆卸在预检阶段拒绝。"""
        from app.core import Config
        from app.plugin.errors import PluginPrecheckError

        for collection, cls, label, key in (
            (Config.ScriptConfig, self.script_type, "脚本", "script_uid"),
            (Config.PlanConfig, self.plan_type, "计划表", "plan_uid"),
        ):
            if cls is None:
                continue
            for entry in collection.values():
                if type(entry) is cls and _locked_subtree(entry):
                    raise PluginPrecheckError(
                        f"{label}配置 {entry.uid} 已锁定，无法禁用/重载/卸载",
                        payload={"plugin": self.plugin_name, key: str(entry.uid)},
                    )

    async def system_enable(self) -> None:
        """登记脚本类型、计划类型与类型目录。

        顺序：快照 → 类型表 → ``Plugin.script_types``。用户类型域由 script_type 类体
        声明（见 ``_validate_decl``），``UserExpander`` 经 ``Plugin.script_types`` 的 decl 取，
        故此处既不补挂 add_type 也不另立索引。
        成功后保留 ``_system_rollback``，供同一次 enable 在本方法之后失败时回滚。
        """
        from app.core import Config
        from app.core.plugin import Plugin

        ctx = self.lifecycle_context
        if (
            ctx == LifecycleContext.RELOAD_CASCADE
            and self.record.uid in Plugin.script_types
        ):
            return
        script_type = self.script_type
        script_type.bind_runtime_signals()
        # [兼容旧专项] 根集合仍以旧专项联合类型公开；这里仅操作动态类型表。
        scripts = cast(ConfigCollection[ConfigEntry], Config.ScriptConfig)
        plans = cast(ConfigCollection[ConfigEntry], Config.PlanConfig)

        rb = ScriptRegistrationSnapshot(Plugin.script_types.get(self.record.uid))
        self._system_rollback = rb
        rb.script_type_added = await _register_type(
            scripts, script_type, rb.previous.script_type if rb.previous else None
        )
        if self.plan_type is not None:
            rb.plan_type_added = await _register_type(
                plans, self.plan_type, rb.previous.plan_type if rb.previous else None
            )

        # ── 2. 类型目录（仅本适配写入，也仅 disable / rollback 摘掉）──
        assert self.decl is not None
        Plugin.script_types[self.record.uid] = self.decl

    async def system_disable(self) -> None:
        """普通禁用：类型表 → 目录 → 清快照。重载语境三步都不做。"""
        from app.core import Config
        from app.core.plugin import Plugin

        if self.lifecycle_context in {
            LifecycleContext.RELOAD,
            LifecycleContext.RELOAD_CASCADE,
        }:
            return

        script_type = self.script_type
        script_type.bind_runtime_signals()
        # [兼容旧专项] 根集合仍以旧专项联合类型公开；这里仅操作动态类型表。
        scripts = cast(ConfigCollection[ConfigEntry], Config.ScriptConfig)
        plans = cast(ConfigCollection[ConfigEntry], Config.PlanConfig)
        async with config_manager.transaction():
            await _remove_type(scripts, script_type)
            if self.plan_type is not None:
                await _remove_type(plans, self.plan_type)
        # ── 2. 类型目录 ──
        Plugin.script_types.pop(self.record.uid, None)
        # ── 3. 清快照 ──
        self._system_rollback = None

    async def system_rollback(
        self,
        during: PluginState,
        lifecycle_context: LifecycleContext,
        exc: BaseException,
    ) -> None:
        """按 ``_system_rollback`` 对称回退（设计 §7.4）；终态顺序与 disable 一致。"""
        _ = exc
        from app.core import Config
        from app.core.plugin import Plugin

        rb = self._system_rollback
        script_type = self.script_type
        script_type.bind_runtime_signals()
        # [兼容旧专项] 根集合仍以旧专项联合类型公开；这里仅操作动态类型表。
        scripts = cast(ConfigCollection[ConfigEntry], Config.ScriptConfig)
        plans = cast(ConfigCollection[ConfigEntry], Config.PlanConfig)

        if during == PluginState.ENABLING:
            if rb is None or lifecycle_context == LifecycleContext.RELOAD_CASCADE:
                return
            async with config_manager.transaction():
                if rb.script_type_added:
                    await _remove_type(scripts, script_type)
                elif (
                    rb.previous
                    and scripts.entry_types.get(script_type.__name__) is script_type
                ):
                    scripts.reload_type(rb.previous.script_type)
                    await scripts.commit()
                if self.plan_type is not None:
                    if rb.plan_type_added:
                        await _remove_type(plans, self.plan_type)
                    elif (
                        rb.previous
                        and rb.previous.plan_type
                        and plans.entry_types.get(self.plan_type.__name__)
                        is self.plan_type
                    ):
                        plans.reload_type(rb.previous.plan_type)
                        await plans.commit()
            if rb.previous:
                Plugin.script_types[self.record.uid] = rb.previous
            else:
                Plugin.script_types.pop(self.record.uid, None)
            self._system_rollback = None
            return

        if during in {PluginState.DISABLING, PluginState.UNLOADING}:
            await self.system_disable()


@dataclass(frozen=True)
class ToolRegistration:
    key: str
    tool_class: type[ToolEntry]


async def ensure_tool_entry(
    tools: ConfigCollection[ToolEntry], cls: type[ToolEntry]
) -> None:
    """冷启动恢复和热启用共用单实例约束。"""
    entries = [entry for entry in tools.values() if type(entry) is cls]
    if len(entries) > 1:
        raise ValueError(f"工具配置重复：{cls.__name__}")
    if not entries:
        tools.add(cls)
        await tools.commit()


class ToolPluginRuntime(_ExtensionRuntime):
    def __init__(self, plugin: ToolPlugin) -> None:
        super().__init__(plugin)
        cls = plugin.decl.tool_class
        key = plugin.tool_type_key
        # 仅提供自定义页面的插件也能直接声明 ToolEntry，按类型键隔离存储身份。
        if cls is ToolEntry:
            cls = type(f"ToolEntry_{key}", (ToolEntry,), {})
        self.tool = ToolRegistration(key, cls)
        self.previous: ToolRegistration | None = None

    def instances(self) -> Iterable[ConfigNode]:
        from app.core import Config

        return tuple(
            item
            for item in Config.ToolConfig.values()
            if type(item) is self.tool.tool_class
        )

    def precheck_locks(self) -> None:
        from app.plugin.errors import PluginPrecheckError

        for entry in self.instances():
            if _locked_subtree(entry):
                raise PluginPrecheckError(f"工具配置 {entry.uid} 正在使用")

    async def system_enable(self) -> None:
        from app.core import Config, Plugin

        tools = Config.ToolConfig
        uid = self.record.uid
        cls = self.tool.tool_class
        if (
            self.lifecycle_context == LifecycleContext.RELOAD_CASCADE
            and uid in Plugin.tool_types
        ):
            self.tool = Plugin.tool_types[uid]
            return
        for owner, registration in Plugin.tool_types.items():
            if owner != uid and (
                registration.key == self.tool.key
                or registration.tool_class.__name__ == cls.__name__
            ):
                raise ValueError(
                    f"工具类型键或配置类名重复：{self.tool.key} / {cls.__name__}"
                )
        self.previous = Plugin.tool_types.get(uid)
        if self.previous and (
            self.previous.key != self.tool.key
            or self.previous.tool_class.__name__ != cls.__name__
        ):
            raise ValueError("重载不能改变工具类型键或配置类名")
        async with config_manager.transaction():
            await _register_type(
                tools, cls, self.previous.tool_class if self.previous else None
            )
            if tools.activation_state == NodeState.ACTIVE:
                await ensure_tool_entry(tools, cls)
        Plugin.tool_types[uid] = self.tool

    async def system_disable(self) -> None:
        from app.core import Config, Plugin

        if self.lifecycle_context in {
            LifecycleContext.RELOAD,
            LifecycleContext.RELOAD_CASCADE,
        }:
            return
        await _remove_type(Config.ToolConfig, self.tool.tool_class)
        Plugin.tool_types.pop(self.record.uid, None)

    async def system_rollback(
        self,
        during: PluginState,
        lifecycle_context: LifecycleContext,
        exc: BaseException,
    ) -> None:
        from app.core import Config, Plugin

        uid = self.record.uid
        if (
            during != PluginState.ENABLING
            or lifecycle_context == LifecycleContext.RELOAD_CASCADE
            or Plugin.tool_types.get(uid) is not self.tool
        ):
            return
        tools = Config.ToolConfig
        if self.previous:
            tools.reload_type(self.previous.tool_class)
            await tools.commit()
            Plugin.tool_types[uid] = self.previous
        else:
            await _remove_type(tools, self.tool.tool_class)
            Plugin.tool_types.pop(uid, None)
