"""插件开发者通用基类。"""

from __future__ import annotations

import weakref
from types import MappingProxyType
from typing import TYPE_CHECKING, ClassVar, Mapping

from app.plugin.types import LifecycleContext, PluginState

if TYPE_CHECKING:
    from fastapi import APIRouter

    from app.core.background_tasks import BackgroundTaskGroup
    from app.models.config import PluginConfig, PluginRecord
    from app.plugin.services import ServiceResolver
    from app.plugin.ws_relay import PluginWsRelay


class BasePlugin:
    """所有插件共享的业务生命周期契约。"""

    requires: ClassVar[tuple[str, ...]] = ()
    wants: ClassVar[tuple[str, ...]] = ()
    provides_services: ClassVar[Mapping[str, str]] = MappingProxyType({})
    config_class: ClassVar[type[PluginConfig] | None] = None
    api_router: ClassVar[APIRouter | None] = None
    services: ServiceResolver

    def __init__(
        self, config: PluginConfig | None = None, record: PluginRecord | None = None
    ) -> None:
        # 仅 enable 时由 Manager 构造注入；load 阶段不建实例。
        # record 只存弱引用，避免与 PluginRecord._plugin 形成不可回收环。
        """绑定插件配置和注册记录的弱引用，预留启用阶段由宿主分配的能力。"""
        self.config = config
        self._background_tasks: BackgroundTaskGroup | None = None
        self._ws_relay: PluginWsRelay | None = None
        self._record_ref: weakref.ReferenceType[PluginRecord] | None = (
            weakref.ref(record) if record is not None else None
        )

    def bind_services(self, services: ServiceResolver) -> None:
        """业务钩子执行前绑定服务查询能力，构造签名保持不变。"""
        self.services = services

    def bind_background_tasks(self, group: BackgroundTaskGroup) -> None:
        """每个启用实例绑定独立任务组，实际执行归宿主背景管理器。"""
        self._background_tasks = group

    @property
    def background_tasks(self) -> BackgroundTaskGroup:
        """取得宿主为当前插件分配的背景任务组，尚未绑定时拒绝提交插件后台工作。"""
        if self._background_tasks is None:
            raise RuntimeError("插件未绑定背景任务组")
        return self._background_tasks

    def bind_ws_relay(self, relay: PluginWsRelay) -> None:
        """绑定宿主为当前插件提供的消息中继。"""
        self._ws_relay = relay

    @property
    def ws_relay(self) -> PluginWsRelay:
        """取得宿主为当前插件分配的 WebSocket 转接入口。"""
        if self._ws_relay is None:
            raise RuntimeError("插件未绑定 WebSocket 转接入口")
        return self._ws_relay

    @property
    def record(self) -> PluginRecord:
        """注册表项；未注入或已回收则上抛（实例只在注册项存活期内有用）。"""
        ref = self._record_ref
        record = ref() if ref is not None else None
        if record is None:
            raise RuntimeError("插件注册表项已回收")
        return record

    @property
    def lifecycle_context(self) -> LifecycleContext:
        """读 record 上的语境。"""
        return LifecycleContext(self.record.info.lifecycle_context)

    @property
    def plugin_name(self) -> str:
        """注册名；服务 owner 仍由 Manager 用 record 填写。"""
        return self.record.info.plugin_name or type(self).__name__

    async def pre_enable(self) -> None:
        """启用前的业务预检。"""

    async def pre_reload(self) -> None:
        """重载前的业务预检。"""

    async def pre_disable(self) -> None:
        """禁用前的业务预检。"""

    async def pre_unload(self) -> None:
        """卸载前的业务预检。"""

    async def teardown_blockers(self) -> list[str]:
        """拆卸前的「能不能拆」：返回不能停的原因，空列表表示可以。

        停用、重载、卸载、卸包以及安装升级在动任何实例之前，对要拆的整棵树（本插件和
        依赖它的全部下游）逐个调用一次；任一插件返回非空，整个操作被拒绝，原因显示给用户。
        每次操作问两遍：第一遍在暂停之前，整棵树的调用准入还开着、可能有调用在途，这时拒绝就
        一个调用门都不关；第二遍在调用准入已关闭、在途调用已结束之后，关上两遍之间的窗口。
        只读、要快，不得发起生命周期操作，不得等待本插件的服务调用；抛出异常也按拒绝处理。
        """
        return []

    async def on_enable(self) -> None:
        """启用业务资源。"""

    async def on_reload(self) -> None:
        """重载业务资源（换类前打旧实例；不能替代 on_disable/on_enable）。"""

    async def on_disable(self) -> None:
        """释放启用期间创建的业务资源。"""

    async def on_unload(self) -> None:
        """释放卸载期间的业务资源。"""

    async def on_teardown(self) -> None:
        """进程退出时的业务收尾，不替代 ``on_disable``。"""

    async def on_fail_cleanup(
        self,
        during: PluginState,
        lifecycle_context: LifecycleContext,
        exc: BaseException,
    ) -> None:
        """生命周期失败后的业务资源清理。

        Args:
            during: 真正出错的叶子操作过渡语义（如 ``ENABLING``/``DISABLING``），
                与展示用 ``info.state``（内嵌时可仍为父 ××中）解耦。
            lifecycle_context: Manager 从 ``PluginRecord.info.lifecycle_context``
                读出的快照（唯一真相源）。
            exc: 触发失败分支的原异常。
        """
