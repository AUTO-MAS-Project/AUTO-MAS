"""宿主持有真实设备的互斥票，子执行器在本地实例化同一插件的控制器。"""

from __future__ import annotations

import weakref
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from importlib import import_module
from typing import TYPE_CHECKING, cast
from uuid import UUID

from app.config.task_projection import task_snapshot
from app.execution_session.errors import SessionUnsupported
from app.execution_session.protocol import Frame
from app.task.runtime.services import WorkerPlugin

if TYPE_CHECKING:
    from contextlib import ExitStack

    from app.config import LockTicket
    from app.models.config.game_binding import GameBindingOwner

    from .config_client import ConfigClient


def remote_binding(
    owner: GameBindingOwner, *, allow_missing: bool = False
) -> tuple[UUID, UUID] | None:
    """只读解析当前绑定。账号继承沿用托管票据，实际竞争仍在预约时仲裁。"""
    from app.config import UiVisibility
    from app.core import Config

    if owner._ui_visibility("game", "game_id") == UiVisibility.HIDE:
        return None
    binding = owner.game
    if binding.game_id in ("-", "@parent"):
        return None
    game = Config.GameConfig.get(binding.game_id)
    if game is None or game.info.type != "client":
        raise SessionUnsupported("该执行会话仅支持客户端游戏")
    if binding.device_id == "-":
        if allow_missing:
            return None
        raise SessionUnsupported("未选择客户端设备")
    device_id = UUID(str(binding.device_id))
    if device_id not in game.devices:
        if allow_missing:
            return None
        raise SessionUnsupported("客户端设备不存在或已删除")
    return game.uid, device_id


class GameReservations:
    def __init__(self) -> None:
        self.tickets: dict[str, LockTicket] = {}
        self._script_target: tuple[UUID, UUID] | None = None

    async def reserve(
        self, key: str, owner: GameBindingOwner, *, subscriber: UUID, usage: str
    ) -> Frame | None:
        from app.core import Config, GameManager
        from app.plugin.base.game import DeviceSubscribeError

        # 准入阶段严格校验。预约时若绑定已消失，沿用上游的专项预检查路径。
        target = remote_binding(owner, allow_missing=True)
        if target is None:
            return None
        game_id, device_id = target
        game = Config.GameConfig[game_id]
        # 和分身内 L3 一致，同一设备沿用托管实际设置，不重复预约。
        if key != "script" and self._script_target == (game_id, device_id):
            return None
        try:
            entry, ticket = await GameManager.reserve_remote_client(
                game_id,
                device_id,
                subscriber_id=subscriber,
                usage=usage,
            )
        except DeviceSubscribeError as error:
            # 预约等待期间目标消失，仍须保留账号租约供专项预检查。
            if error.reason == "device_missing" and device_id not in game.devices:
                return None
            raise
        try:
            control = type(entry._control)
            frame = {
                "uid": str(entry.uid),
                "game_type_key": GameManager.game_type_key(entry),
                "device_id": str(device_id),
                "config": [type(entry).__module__, type(entry).__name__],
                "control": [control.__module__, control.__name__],
                "snapshot": task_snapshot(entry, "device"),
            }
        except BaseException:
            # 授权快照未交付，调用方尚未登记释放回调。
            await GameManager.unsubscribe(ticket)
            raise
        if key == "script":
            self._script_target = (entry.uid, device_id)
        self.tickets[key] = ticket
        return frame

    def detach(self, retry: Callable[[], Awaitable[None]]) -> AsyncExitStack:
        """仅转交仍在使用的设备票，原执行器的收尾回调不再持有它们。"""
        from app.core import GameManager

        cleanup = AsyncExitStack()
        for ticket in self.tickets.values():
            GameManager.mark_pending_release(ticket, retry)
            cleanup.push_async_callback(GameManager.unsubscribe, ticket)
        self._script_target = None
        self.tickets.clear()
        return cleanup

    async def release(self, key: str) -> None:
        from app.core import GameManager

        if key == "script":
            self._script_target = None
        if ticket := self.tickets.pop(key, None):
            await GameManager.unsubscribe(ticket)


async def mount_client(
    data: Frame | None, *, client: ConfigClient, scope: ExitStack
) -> None:
    """控制器留在设备所在进程，配置始终挂到宿主签发的租约。"""
    if data is None:
        return
    from app.core import Config, GameManager, Plugin

    games = Config.GameConfig
    worker = cast(WorkerPlugin, Plugin)
    uid = data["uid"]
    entry = games.get(uid)
    if entry is not None and worker._has_game_lease(entry):
        # 托管仍持有同一客户端；内层设备归还时不能一并撤销外层配置。
        worker._bind_game(entry, data["game_type_key"], scope=scope)
        return
    module, name = data["config"]
    entry_type = getattr(import_module(module), name)
    entry = client.mount(entry_type, data["view"], parent=games)
    scope.callback(client.release, data["view"]["lease"])

    # 控制器跟踪现场进程，独立于每次预约签发的配置引用。
    control = worker._game_controls.get(uid)
    if control is None:
        module, name = data["control"]
        worker._game_controls[uid] = GameManager.create_control(
            config=entry, control_class=getattr(import_module(module), name)
        )
    else:
        entry._game_control = control
        control._config_ref = weakref.ref(entry)
    worker._bind_game(entry, data["game_type_key"], scope=scope)
