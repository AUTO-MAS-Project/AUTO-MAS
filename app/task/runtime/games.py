"""宿主持有真实设备的互斥票，子执行器在本地实例化同一插件的控制器。"""

from __future__ import annotations

import weakref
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


def remote_binding(owner: GameBindingOwner) -> tuple[UUID, UUID] | None:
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
        raise SessionUnsupported("未选择客户端设备")
    device_id = UUID(str(binding.device_id))
    if device_id not in game.devices:
        raise SessionUnsupported("客户端设备不存在或已删除")
    return game.uid, device_id


class GameReservations:
    def __init__(self) -> None:
        self.tickets: dict[str, LockTicket] = {}

    async def reserve(
        self, key: str, owner: GameBindingOwner, *, subscriber: UUID, usage: str
    ) -> Frame | None:
        from app.core import GameManager

        target = remote_binding(owner)
        if target is None:
            return None
        game_id, device_id = target
        entry, ticket = await GameManager.reserve_remote_client(
            game_id,
            device_id,
            subscriber_id=subscriber,
            usage=usage,
        )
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
        self.tickets[key] = ticket
        return frame

    async def release(self, key: str) -> None:
        from app.core import GameManager

        if ticket := self.tickets.pop(key, None):
            await GameManager.unsubscribe(ticket)


async def mount_client(data: Frame | None, *, scope: ExitStack) -> None:
    """首次挂载客户端，后续只在没有其他租约时同步宿主配置。"""
    if data is None:
        return
    from app.config.core.collection import CollectionOrderItem
    from app.core import Config, GameManager, Plugin

    from .config_client import ConfigClient

    client = ConfigClient.current() if "view" in data else None
    games = Config.GameConfig
    worker = cast(WorkerPlugin, Plugin)
    uid = data["uid"]
    entry = games.get(uid)
    if entry is not None and worker._has_game_lease(entry):
        # 托管仍持有同一客户端；内层设备归还时不能一并撤销外层配置。
        worker._bind_game(entry, data["game_type_key"], scope=scope)
        return
    if entry is None:
        module, name = data["config"]
        entry_type = getattr(import_module(module), name)
        module, name = data["control"]
        control = getattr(import_module(module), name)
        games.add_type(entry_type)
        await games.commit()
        if client is not None:
            entry = client.mount(
                cls=entry_type,
                view=data["view"],
                snapshot=data["snapshot"],
                parent=games,
            )
            games.data[entry.uid] = entry
            games.order.append(
                CollectionOrderItem(uid=entry.uid, type=entry_type.__name__)
            )
        else:
            games.add(entry_type, uid=uid, payload=data["snapshot"])
            await games.commit()
            entry = games[uid]
        GameManager.create_control(config=entry, control_class=control)
    elif client is not None:
        # 只复用控制器。每次授权创建新的配置代理，旧引用不能继承下一轮租约。
        control = entry._control
        entry = client.mount(
            cls=type(entry), view=data["view"], snapshot=data["snapshot"], parent=games
        )
        games.data[entry.uid] = entry
        entry._game_control = control
        control._config_ref = weakref.ref(entry)
    else:
        # 两次预约之间宿主可能修改启动参数。原地更新，保留控制器跟踪的进程。
        snapshot = type(entry).model_validate(data["snapshot"])
        await entry.update(snapshot, check_visibility=False)
    if client is not None:
        scope.callback(client.release, data["view"]["lease"])
    worker._bind_game(entry, data["game_type_key"], scope=scope)
