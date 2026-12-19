"""宿主持有真实设备的互斥票，子执行器在本地实例化同一插件的控制器。"""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, cast
from uuid import UUID

from .errors import SessionUnsupported
from .protocol import Frame
from .services import WorkerPlugin

if TYPE_CHECKING:
    from contextlib import ExitStack

    from app.config import LockTicket
    from app.models.config.game_binding import GameBindingOwner


class GameReservations:
    def __init__(self) -> None:
        self.tickets: dict[str, LockTicket] = {}

    async def reserve(
        self, key: str, owner: GameBindingOwner, *, subscriber: UUID, usage: str
    ) -> Frame | None:
        from app.config import UiVisibility
        from app.core import Config, GameManager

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
        entry, ticket = await GameManager.reserve_remote_client(
            game.uid,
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
                "snapshot": entry.model_dump(
                    mode="json", context={"audience": "export"}
                ),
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
    """复用已挂载的配置与控制器，类型键只在当前授权范围内可查。"""
    if data is None:
        return
    from app.core import Config, GameManager, Plugin

    games = Config.GameConfig
    uid = data["uid"]
    if uid not in games:
        module, name = data["config"]
        entry_type = getattr(import_module(module), name)
        module, name = data["control"]
        control = getattr(import_module(module), name)
        games.add_type(entry_type)
        await games.commit()
        games.add(entry_type, uid=uid, payload=data["snapshot"])
        await games.commit()
        GameManager.create_control(config=games[uid], control_class=control)
    worker = cast(WorkerPlugin, Plugin)
    worker._bind_game(games[uid], data["game_type_key"], scope=scope)
