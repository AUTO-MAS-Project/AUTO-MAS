"""游戏适配：上界外的实现由插件声明类型键、配置类、设备类、管理类与搜索方法；系统段管理类型表。"""

from __future__ import annotations

import asyncio
import inspect
import weakref
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar, Generic, TypeVar, cast
from uuid import UUID

from app.config import config_manager
from app.config.core.node import LockTicket
from app.models.config.game import TRIGGER_TICKET, GameDeviceEntry, GameEntry
from app.utils import get_logger

from .extension import ExtensionPlugin

if TYPE_CHECKING:
    from pathlib import Path

    from app.core.game_manager import _GameManager, _ResourceRequest
    from app.models.emulator import InstanceSettings
    from app.plugin.base.emulator import EmulatorControl
    from app.plugin.base.managed_emulator import ManagedEmulatorControl

TGame = TypeVar("TGame", bound=GameEntry, covariant=True)
TDevice = TypeVar("TDevice", bound=GameDeviceEntry, covariant=True)
logger = get_logger("游戏设备")


class DeviceSubscribeError(RuntimeError):
    """实例订阅错误：未订阅或被他人占用。``usage`` 为当前占用者的用途说明。"""

    def __init__(
        self,
        message: str,
        *,
        usage: str | None = None,
        reason: str | None = None,
    ) -> None:
        """保存设备订阅失败原因及可选的占用用途，供调度方说明资源不可用的原因。"""
        super().__init__(message)
        self.usage = usage
        self.reason = reason


@dataclass
class DeviceSubscription:
    """一次设备订阅的操作票据、订阅者身份、用途和期望。"""

    ticket: LockTicket
    usage: str
    subscriber_id: UUID
    resource: _ResourceRequest
    expect: object | None = None
    remote: bool = False
    releasing: bool = False
    _release_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)


@dataclass
class DeviceHandle:
    """薄封装中间层：持凭证 + 实例 uid，转发时把两者补上。

    **只负责传参，不含任何校验** —— 校验在每个 Control 方法入口，
    故绕过本类直接调 ``ctrl.open(uid, ticket=...)`` 一样被挡。

    覆盖游戏通行操作、模拟器原稿操作和受控设置。品牌专有操作直接向
    ``control`` 传入 ``device_uid`` 和 ``ticket``，不再派生句柄类型。
    """

    control: GameControl[GameEntry, GameDeviceEntry]
    ticket: LockTicket
    device_uid: UUID
    _released: bool = field(default=False, init=False)

    async def open(self, package: str | None = None) -> None:
        """携带当前订阅票据启动绑定设备，确保控制器能校验操作归属。"""
        if package is None:
            await self.control.open(self.device_uid, ticket=self.ticket)
        else:
            await cast("EmulatorControl", self.control).open(
                self.device_uid, package, ticket=self.ticket
            )

    async def close(self) -> None:
        """携带当前订阅票据关闭绑定设备。"""
        await self.control.close(self.device_uid, ticket=self.ticket)

    async def show(self) -> None:
        """携带当前订阅票据显示绑定设备窗口。"""
        await self.control.show(self.device_uid, ticket=self.ticket)

    async def hide(self) -> None:
        """携带当前订阅票据隐藏绑定设备窗口。"""
        await self.control.hide(self.device_uid, ticket=self.ticket)

    async def minimize(self) -> None:
        """携带当前订阅票据最小化绑定设备窗口。"""
        await self.control.minimize(self.device_uid, ticket=self.ticket)

    async def maximize(self) -> None:
        """携带当前订阅票据最大化绑定设备窗口。"""
        await self.control.maximize(self.device_uid, ticket=self.ticket)

    async def launch_app(self, package: str) -> None:
        await cast("EmulatorControl", self.control).launch_app(
            self.device_uid, package, ticket=self.ticket
        )

    async def open_store(self) -> None:
        await cast("EmulatorControl", self.control).open_store(
            self.device_uid, ticket=self.ticket
        )

    async def delete_instance(self) -> None:
        await cast("EmulatorControl", self.control).delete_instance(
            self.device_uid, ticket=self.ticket
        )

    async def install_app(self, path: Path) -> None:
        await cast("EmulatorControl", self.control).install_app(
            self.device_uid, path, ticket=self.ticket
        )

    async def read_settings(self) -> InstanceSettings:
        return await cast("ManagedEmulatorControl", self.control).read_settings(
            self.device_uid
        )

    async def write_settings(
        self, changes: dict[str, int], expected: dict[str, int | None] | None
    ) -> dict[str, int]:
        return await cast("ManagedEmulatorControl", self.control).write_settings(
            self.device_uid, changes, expected, ticket=self.ticket
        )

    async def save_settings(
        self, changes: dict[str, int], expected: dict[str, int | None] | None
    ) -> InstanceSettings:
        return await cast("ManagedEmulatorControl", self.control).save_settings(
            self.device_uid, changes, expected, ticket=self.ticket
        )

    async def capture_baseline(self) -> dict[str, int]:
        return await cast("ManagedEmulatorControl", self.control).capture_baseline(
            self.device_uid, ticket=self.ticket
        )

    async def apply_stable_mode(self) -> list[str]:
        return await cast("ManagedEmulatorControl", self.control).apply_stable_mode(
            self.device_uid, ticket=self.ticket
        )

    async def release(self) -> None:
        """退订本实例。重复调用无副作用。"""
        if self._released:
            return
        await self.control.unsubscribe_device(self)
        self._released = True


class GameControl(ABC, Generic[TGame, TDevice]):
    """挂在游戏配置私有属性上的管理实例。只弱引用配置，删除后随配置一起回收。"""

    def device_usage(self, uid: UUID) -> str | None:
        sub = self._subs.get(uid)
        return sub.usage if sub is not None else None

    def _active_subscription(self, handle: DeviceHandle) -> DeviceSubscription | None:
        sub = self._subs.get(handle.device_uid)
        if (
            handle._released
            or handle.device_uid not in self.config.devices
            or sub is None
            or sub.ticket != handle.ticket
            or sub.releasing
        ):
            return None
        return sub

    def _matches_device_expect(
        self, handle: DeviceHandle, expect: object | None
    ) -> bool:
        """独立设备在不同账号之间交接时，核对票据实际应用的设置。"""
        sub = self._active_subscription(handle)
        return sub is not None and sub.expect == expect

    @property
    def maintenance_snapshot(self) -> dict:
        return {}

    async def maintenance(self, action: str) -> dict:
        raise NotImplementedError("此适配器没有维护入口")

    def __init__(self, config: TGame | None = None) -> None:
        """弱引用绑定游戏配置并建立设备订阅表，使运行时占用状态独立于持久化配置。"""
        self._config_ref: weakref.ReferenceType[TGame] | None = (
            weakref.ref(config) if config is not None else None
        )
        # 实例订阅登记：device uid → 订阅记录。只在内存 —— 描述实时并发，
        # 不是持久状态；崩溃后残留计数会把还原永久卡住。
        self._subs: dict[UUID, DeviceSubscription] = {}
        self._subscription_manager: _GameManager | None = None
        self._subscriber_ids: dict[LockTicket, UUID] = {}

    @property
    def config(self) -> TGame:
        """返回仍存活的配置；弱引用未设或对象已回收则上抛，使管理器进入废弃态。"""
        ref = self._config_ref
        entry = ref() if ref is not None else None
        if entry is None:
            raise RuntimeError("游戏配置已回收")
        return entry

    @property
    def busy(self) -> bool:
        """是否有单次操作在执行。UI 显隐读它决定按钮是否 ``DISABLE``。

        忙标记只在控制器这一处：操作排在哪个执行器上由控制器自己知道，
        配置那边再存一份必然两处不一致。默认 ``False`` —— 不串行化操作的
        品牌无需重写；串行的品牌（如 MuMu 的单任务执行器）重写成读自己的
        执行态。与实例订阅无关：被别的任务订阅不使按钮变灰，用户权限最高。
        """
        return False

    @asynccontextmanager
    async def operation_scope(self, lock: asyncio.Lock) -> AsyncIterator[None]:
        """保留适配器原有串行范围并通知控制器忙闲转换。"""
        config = self.config
        await lock.acquire()
        try:
            config_manager.runtime_committed(config)
            yield
        finally:
            with config_manager.runtime_transaction(config):
                lock.release()

    def _subscription_sources(
        self, device_uid: UUID
    ) -> tuple[GameEntry | GameDeviceEntry, ...]:
        config = self._config_ref() if self._config_ref is not None else None
        if config is None:
            return ()
        if (
            not config.deleted
            and (device := config.devices.get(device_uid)) is not None
        ):
            return (device,)
        return (config,)

    # ── 实例订阅：校验、订阅、退订。基类一手办完，子类不必重写 ──

    def check_subscription(self, device_uid: UUID, ticket: LockTicket) -> None:
        """每个带实例身份的 Control 方法入口都调；子类 ``super()`` 一行带过。

        触发器票直通；任务票须已订阅该实例，否则上抛 ``DeviceSubscribeError``
        并带出当前占用者的用途说明（若有）。
        """
        if ticket is TRIGGER_TICKET:
            return
        sub = self._subs.get(device_uid)
        if sub is None:
            raise DeviceSubscribeError(f"实例 {device_uid} 未订阅")
        if sub.ticket != ticket:
            raise DeviceSubscribeError(
                f"实例 {device_uid} 已被占用: {sub.usage}", usage=sub.usage
            )

    async def subscribe_device(
        self,
        ticket: LockTicket,
        device_uid: UUID,
        usage: str,
        expect: object | None = None,
    ) -> DeviceHandle:
        """沿用游戏票据的订阅者身份等待设备，拒绝重复互斥占用及等待环。

        取得设备后执行品牌准备并返回句柄，失败时尝试恢复并归还占用。
        继承直接传递已有 handle，不重新调用此入口。
        """
        await self._reserve_device(ticket, device_uid, usage, expect, remote=False)
        return DeviceHandle(control=self, ticket=ticket, device_uid=device_uid)

    async def _reserve_device(
        self,
        ticket: LockTicket,
        device_uid: UUID,
        usage: str,
        expect: object | None,
        *,
        remote: bool,
    ) -> None:
        """共享资源仲裁。远端仅登记占用，品牌准备和还原均由目标会话执行。"""
        if ticket is TRIGGER_TICKET:
            raise DeviceSubscribeError("触发器票不参与实例订阅")

        manager = self._subscription_manager
        subscriber_id = self._subscriber_ids.get(ticket)
        if manager is None or subscriber_id is None:
            raise DeviceSubscribeError(
                "游戏订阅票据未登记或已经释放", reason="ticket_invalid"
            )
        config = self.config
        if device_uid not in config.devices:
            raise DeviceSubscribeError(
                f"订阅前设备不存在或已删除：{device_uid}", reason="device_missing"
            )
        resource = await manager._acquire_resource(
            ("device", config.uid, device_uid), subscriber_id
        )
        if (
            device_uid not in config.devices
            or self._subscriber_ids.get(ticket) != subscriber_id
        ):
            manager._release_resource(resource)
            raise DeviceSubscribeError(
                f"等待订阅时设备已删除或游戏票据已释放：{device_uid}",
                reason="device_missing"
                if device_uid not in config.devices
                else "ticket_invalid",
            )

        sub = DeviceSubscription(
            ticket=ticket,
            usage=usage,
            expect=expect,
            subscriber_id=subscriber_id,
            resource=resource,
            remote=remote,
        )
        with config_manager.runtime_transaction(
            *self._subscription_sources(device_uid)
        ):
            self._subs[device_uid] = sub
        if remote:
            return
        try:
            await self._on_device_subscribed(device_uid, expect)
        except BaseException:
            with suppress(Exception):
                await self._release_subscription(device_uid, sub)
            raise

    async def unsubscribe_device(self, handle: DeviceHandle) -> None:
        """恢复并释放本次设备订阅，不连带归还游戏票据。"""
        sub = self._subs.get(handle.device_uid)
        if sub is None or sub.ticket != handle.ticket:
            return
        await self._release_subscription(handle.device_uid, sub)

    async def _release_subscription(
        self, device_uid: UUID, sub: DeviceSubscription
    ) -> None:
        """尝试品牌收尾后摘登记，配置恢复失败不保留运行占用。"""
        async with sub._release_lock:
            if self._subs.get(device_uid) is not sub:
                return
            sub.releasing = True
            try:
                if not sub.remote:
                    await self._on_device_unsubscribed(device_uid)
            except Exception:
                logger.exception(f"设备 {device_uid} 收尾失败，保留恢复材料供下次尝试")
                raise
            finally:
                with config_manager.runtime_transaction(
                    *self._subscription_sources(device_uid)
                ):
                    del self._subs[device_uid]
                assert self._subscription_manager is not None
                self._subscription_manager._release_resource(sub.resource)

    async def unsubscribe_all(self, ticket: LockTicket) -> None:
        """退订该票名下**全部**实例。``GameManager.unsubscribe`` 调用。

        逐台独立收尾：某台失败不影响其余台，末尾统一上抛第一个异常。
        """
        first: BaseException | None = None
        for device_uid, sub in [
            (uid, sub) for uid, sub in self._subs.items() if sub.ticket == ticket
        ]:
            try:
                await self._release_subscription(device_uid, sub)
            except (Exception, asyncio.CancelledError) as e:
                if first is None:
                    first = e
        if first is not None:
            raise first

    # ── 品牌钩子：默认无动作，只有需要改实例状态的品牌才重写 ──

    async def _on_device_subscribed(
        self, device_uid: UUID, expect: object | None
    ) -> None:
        """品牌准备；有残留备份时先尝试恢复，失败保留原备份再继续本轮准备。"""

    async def _on_device_unsubscribed(self, device_uid: UUID) -> None:
        """品牌收尾；恢复失败保留备份并上抛，物理资源占用须在 finally 释放。"""

    # ── 通行操作面。``ticket`` 必传：触发器给 TRIGGER_TICKET，任务给订阅票 ──
    # 每个实现都在入口调 ``check_subscription``：中间层只传参，绕过它直接调
    # 裸方法一样要被挡住。

    async def set_block_ad(self, enabled: bool) -> None:
        """全局「屏蔽模拟器广告」开关切换时由 ``GameManager`` 统一下发。

        **非抽象**：没有宿主机侧广告处理的品牌不实现，默认什么都不做。
        只做与实例运行状态无关的部分（例如宿主机侧缓存目录占位）——
        必须等实例起来才能做的屏蔽动作留在品牌自己的启动路径里。
        无实例身份、不改游戏配置，故不校验凭据。
        """
        _ = enabled

    @abstractmethod
    async def refresh(self) -> None:
        """刷新设备信息，直接写入配置的 devices，不返回。无实例身份，不校验凭据。"""

    @abstractmethod
    async def open(self, device_uid: UUID, *, ticket: LockTicket) -> None:
        """启动。"""

    @abstractmethod
    async def close(self, device_uid: UUID, *, ticket: LockTicket) -> None:
        """关闭。"""

    @abstractmethod
    async def show(self, device_uid: UUID, *, ticket: LockTicket) -> None:
        """显示。"""

    @abstractmethod
    async def hide(self, device_uid: UUID, *, ticket: LockTicket) -> None:
        """隐藏。"""

    @abstractmethod
    async def minimize(self, device_uid: UUID, *, ticket: LockTicket) -> None:
        """最小化。"""

    @abstractmethod
    async def maximize(self, device_uid: UUID, *, ticket: LockTicket) -> None:
        """最大化。"""


@dataclass(frozen=True)
class GameTypeDecl:
    """游戏适配统一声明：子类以 ClassVar ``decl`` 一次交出。"""

    game_class: type[GameEntry]
    device_class: type[GameDeviceEntry]
    control_class: type[GameControl[GameEntry, GameDeviceEntry]]
    search: Callable[[], Awaitable[Sequence[GameEntry]]]
    resolve_installation: Callable[[str], str | None] | None = None


class GameAdapterPlugin(ExtensionPlugin, ABC):
    """登记游戏适配类型；重载使用 reload_type 保留游戏与设备身份。"""

    game_type_key: ClassVar[str] = ""
    # 子类重写 decl；game_class 等是外部读取面。
    decl: ClassVar[GameTypeDecl | None] = None

    def __init__(self, config: Any = None, record: Any = None) -> None:
        """初始化插件基础状态，校验专项已提供具体游戏、设备和控制器实现，再保存类型声明。"""
        super().__init__(config=config, record=record)

        if (
            self.decl is None
            or self.decl.game_class is GameEntry
            or self.decl.device_class is GameDeviceEntry
            or self.decl.control_class is GameControl
            or inspect.isabstract(self.decl.control_class)
            or not callable(self.decl.search)
        ):
            raise ValueError(
                "游戏适配须以 decl 声明收窄的 game_class、device_class、"
                "具体 control_class 与 search"
            )
        self.game_class = self.decl.game_class
        self.device_class = self.decl.device_class
        self.control_class = self.decl.control_class

    def instances(self) -> Iterable[GameEntry]:
        # 适配运行时只返回本声明注册的游戏配置实例。
        return cast(Iterable[GameEntry], super().instances())
