"""显式设备订阅与存量模拟器调用适配。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

from app.config import UiVisibility
from app.core.background_tasks import wait_until_settled
from app.models.config.game_binding import AccountGameBinding, GameBindingOwner
from app.plugin.base.emulator import EmulatorControl
from app.plugin.base.game import DeviceHandle, DeviceSubscribeError
from app.utils import get_logger

if TYPE_CHECKING:
    from pathlib import Path

    from app.config import LockTicket
    from app.models.emulator import (
        DeviceInfo,
        DeviceRef,
        DeviceStatus,
        EmulatorAdbInfo,
        HostAdb,
    )

logger = get_logger("游戏设备")


def game_target_id(owner: GameBindingOwner) -> str:
    """[即将移除][兼容旧专项] 只解析明确传入的配置；新代码直接读取配置或 handle。"""
    target = owner.game.game_id
    if target == "@parent":
        parent = owner.parent.parent if owner.parent is not None else None
        return str(parent.game.game_id) if isinstance(parent, GameBindingOwner) else "-"
    return str(target)


def game_device_id(
    owner: GameBindingOwner, *, device: DeviceHandle | None = None
) -> str:
    """[即将移除][兼容旧专项] 按配置解析设备；不从任务上下文借用设备。"""
    if device is not None:
        return str(device.device_uid)
    if owner.game.game_id == "@parent":
        parent = owner.parent.parent if owner.parent is not None else None
        return (
            str(parent.game.device_id) if isinstance(parent, GameBindingOwner) else "-"
        )
    return str(owner.game.device_id)


def game_is_emulator(owner: GameBindingOwner) -> bool:
    """[即将移除][兼容旧专项] 只读检查配置目标，读取本身不发起订阅。"""
    from app.core import Config

    target = game_target_id(owner)
    entry = Config.GameConfig.get(target) if target != "-" else None
    return entry is not None and entry.info.type == "emulator"


def _same_target(handle: DeviceHandle, binding) -> bool:
    return str(handle.control.config.uid) == str(binding.game_id) and str(
        handle.device_uid
    ) == str(binding.device_id)


def shares_script_device(handle: DeviceHandle | None, binding) -> bool:
    """同一设备沿用 L2 已应用的设置，不替账号重新订阅。"""
    if binding.game_id != "@parent" and (
        handle is None or not _same_target(handle, binding)
    ):
        return False
    return handle is None or handle.control._active_subscription(handle) is not None


def matches_device_binding(handle: DeviceHandle | None, binding) -> bool:
    if handle is None or not _same_target(handle, binding):
        return False
    try:
        return bool(handle.control._matches_device_expect(handle, binding.expect))
    except Exception:
        # 插件期望可能不支持值比较，交给正常订阅流程重新校验。
        return False


async def acquire_configured_device(
    config: GameBindingOwner,
    *,
    subscriber_id: UUID,
    usage: str,
    reserved: tuple[UUID, UUID] | None = None,
) -> tuple[LockTicket | None, DeviceHandle | None]:
    """在调用层取得完整绑定，交回独立票据与 handle；未完成申请由本调用补偿。

    不处理继承、模式或跨层资源，完整取得的订阅由调用层持有并配对释放。
    """
    from app.core import Config, GameManager

    binding = config.game
    if config._ui_visibility("game", "game_id") == UiVisibility.HIDE:
        return None, None
    if reserved is None:
        game_id, device_id = binding.game_id, binding.device_id
        if game_id == "-" or device_id == "-":
            return None, None
        if game_id == "@parent":
            raise ValueError("继承只能直接传入父任务 handle，不得重新订阅")
    else:
        game_id, device_id = reserved
    game = Config.GameConfig.get(game_id)
    # 设备可能被外部卸载。同编号恢复前保留选择，不占用游戏和串行锁。
    if reserved is None and game is not None and device_id not in game.devices:
        return None, None
    script = config
    if isinstance(binding, AccountGameBinding):
        parent = config.parent.parent if config.parent is not None else None
        if isinstance(parent, GameBindingOwner):
            script = parent
    if game is not None and GameManager.game_type_key(game) == "avd":
        if not Config.script_supports_mod_avd(script):
            raise DeviceSubscribeError(
                "当前专项不支持 ModAVD", reason="unsupported_game"
            )
    control, ticket = await GameManager.subscribe(
        UUID(str(game_id)), subscriber_id=subscriber_id
    )
    try:
        handle = await control.subscribe_device(
            ticket,
            UUID(str(device_id)),
            usage,
            binding.expect,
        )
    except BaseException as error:
        try:
            await wait_until_settled(
                asyncio.create_task(GameManager.unsubscribe(ticket))
            )
        except Exception as cleanup_error:
            logger.opt(exception=True).warning(
                f"设备申请失败后的游戏退订失败：{cleanup_error}"
            )
        # 排队时也可能发生移除。已获授权的子会话不得把授权异常降级为空设备。
        if (
            reserved is None
            and isinstance(error, DeviceSubscribeError)
            and error.reason == "device_missing"
            and device_id not in control.config.devices
        ):
            return None, None
        raise
    return ticket, handle


@dataclass(frozen=True)
class DeviceDetails:
    idx: str
    pid: int


class BoundEmulator:
    """[即将移除][兼容旧专项] 从显式 handle 适配旧操作与返回值，不另行订阅。"""

    def __init__(self, device: DeviceHandle) -> None:
        if not isinstance(device.control, EmulatorControl):
            raise TypeError("本次托管未选择模拟器实例")
        self.control = cast(Any, device.control)
        self.ticket = device.ticket
        self.device_uid = str(device.device_uid)

    def _uid(self, index: str | UUID | int) -> UUID:
        if str(index) != self.device_uid:
            raise ValueError("请求的设备与当前账号已订阅设备不一致")
        return UUID(self.device_uid)

    async def open(
        self,
        index: str | UUID | int,
        package_name: str = "",
        *,
        allow_mod_avd: bool = False,
        manual: bool = False,
    ) -> DeviceInfo:
        uid = self._uid(index)
        if self.resolve_device(index).emulator_type == "avd" and not allow_mod_avd:
            raise ValueError("当前专项不支持 ModAVD")
        await self.control.open(uid, package_name or None, ticket=self.ticket)
        return await self.control.device_info(uid)

    async def close(self, index: str | UUID | int) -> DeviceStatus:
        uid = self._uid(index)
        await self.control.close(uid, ticket=self.ticket)
        return (await self.control.device_info(uid)).status

    async def getInfo(
        self, index: str | UUID | int | None = None
    ) -> dict[str, DeviceInfo]:
        uid = UUID(self.device_uid) if index is None else self._uid(index)
        return {str(uid): await self.control.device_info(uid)}

    async def getStatus(self, index: str | UUID | int) -> DeviceStatus:
        return (await self.control.device_info(self._uid(index))).status

    async def setVisible(
        self, index: str | UUID | int, is_visible: bool
    ) -> DeviceStatus:
        uid = self._uid(index)
        operation = self.control.show if is_visible else self.control.hide
        await operation(uid, ticket=self.ticket)
        return (await self.control.device_info(uid)).status

    def get_adb_path(self) -> Path | None:
        method = getattr(self.control, "get_adb_path", None)
        return method() if method is not None else None

    def resolve_device(self, index: str | UUID | int) -> DeviceRef:
        return self.control.resolve_device(self._uid(index))

    def installation_root(self, index: str | UUID | int) -> Path:
        from pathlib import Path

        uid = self._uid(index)
        method = getattr(self.control, "installation_root", None)
        return (
            method(uid)
            if method is not None
            else Path(self.resolve_device(index).manager_path).parent
        )

    async def get_device_info(
        self, index: str | UUID | int
    ) -> dict[str, DeviceDetails]:
        uid = self._uid(index)
        ref = self.control.resolve_device(uid)
        info = await self.control.device_info(uid)
        return {str(uid): DeviceDetails(idx=ref.native_index, pid=info.process_id or 0)}

    async def avd_adb_info(self, index: str | UUID | int) -> EmulatorAdbInfo | None:
        uid = self._uid(index)
        method = getattr(self.control, "adb_info", None)
        return await method(uid) if method is not None else None

    async def maafw_adb_extra(self, index: str | UUID | int) -> dict[str, object]:
        uid = self._uid(index)
        method = getattr(self.control, "maafw_adb_extra", None)
        if method is None:
            raise NotImplementedError("此设备不提供 MaaFW ADB 扩展设置")
        return await method(uid)

    def supports_maafw_adb_extra_version(self, version: str | None) -> bool | None:
        method = getattr(self.control, "supports_maafw_adb_extra_version", None)
        return method(version) if method is not None else None

    async def host_adb(self, index: str | UUID | int) -> HostAdb | None:
        uid = self._uid(index)
        method = getattr(self.control, "host_adb", None)
        return await method(uid) if method is not None else None

    async def process_env(self, index: str | UUID | int) -> dict[str, str] | None:
        uid = self._uid(index)
        method = getattr(self.control, "process_env", None)
        return await method(uid) if method is not None else None
