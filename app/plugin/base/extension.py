"""扩展插件基类。"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol

from app.config import ConfigNode
from app.plugin.types import LifecycleContext, PluginState

from .plugin import BasePlugin


class ExtensionRuntime(Protocol):
    """宿主注入的扩展登记能力，不暴露全局配置或插件管理器。"""

    def instances(self) -> Iterable[ConfigNode]:
        """提供当前扩展声明对应的配置实例，供插件生命周期遍历和清理。"""
        ...

    def precheck_locks(self) -> None:
        """检查配置实例的配置锁是否允许当前生命周期操作，存在占用时阻止继续。"""
        ...

    async def system_enable(self) -> None:
        """将扩展插件声明和配置实例接入宿主系统，完成插件业务启用前的公共接线。"""
        ...

    async def system_disable(self) -> None:
        """撤销扩展插件在宿主中的配置与类型接线，按生命周期上下文处理实例身份。"""
        ...

    async def system_rollback(
        self,
        during: PluginState,
        lifecycle_context: LifecycleContext,
        exc: BaseException,
    ) -> None:
        """按失败阶段、生命周期上下文和异常信息恢复宿主注册状态。"""
        ...


class ExtensionPlugin(BasePlugin):
    """由宿主绑定扩展运行时。纯服务插件没有配置登记。"""

    _extension_runtime: ExtensionRuntime | None = None

    def bind_runtime(self, runtime: ExtensionRuntime) -> None:
        """绑定宿主为当前扩展提供的运行时。"""
        self._extension_runtime = runtime

    def instances(self) -> Iterable[ConfigNode]:
        """返回本扩展拥有的配置实例。"""
        return self._extension_runtime.instances() if self._extension_runtime else ()

    def precheck_locks(self) -> None:
        """检查配置占用，避免拆卸正在使用的资源。"""
        if self._extension_runtime is not None:
            self._extension_runtime.precheck_locks()

    async def system_enable(self) -> None:
        """登记扩展配置类型及实例。"""
        if self._extension_runtime is not None:
            await self._extension_runtime.system_enable()

    async def system_disable(self) -> None:
        """撤销扩展配置登记。"""
        if self._extension_runtime is not None:
            await self._extension_runtime.system_disable()

    async def system_rollback(
        self,
        during: PluginState,
        lifecycle_context: LifecycleContext,
        exc: BaseException,
    ) -> None:
        """按失败阶段恢复宿主登记。"""
        if self._extension_runtime is not None:
            await self._extension_runtime.system_rollback(
                during, lifecycle_context, exc
            )
