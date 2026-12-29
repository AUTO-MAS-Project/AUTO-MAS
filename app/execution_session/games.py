"""宿主持有真实设备的互斥票，子执行器在本地实例化同一插件的控制器。"""

from __future__ import annotations

import weakref
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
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
        self._script_target: tuple[UUID, UUID, object] | None = None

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
        # 实际 handle 在分身内，宿主只按托管预约时的目标和期望判断。
        if key != "script" and self._script_target is not None:
            game_id, device, expect = self._script_target
            if (game.uid, device_id) == (game_id, device):
                try:
                    if expect == binding.expect:
                        return None
                except Exception:
                    # 插件期望不可比较时仍走正常预约。
                    pass
        script_expect = binding.expect if key == "script" else None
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
        if key == "script":
            self._script_target = (entry.uid, device_id, script_expect)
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
