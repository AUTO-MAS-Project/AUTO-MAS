"""统一游戏配置、任务订阅与设备插件生命周期。"""

from __future__ import annotations

import asyncio
import os
from collections import deque
from collections.abc import Awaitable, Callable, Iterable
from contextvars import Context
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast, overload
from uuid import UUID

from app.config import ConfigCollection
from app.config.core.node import LockTicket
from app.config.signals import CollectionChangeEvent
from app.config.wire import config_contract
from app.execution_session.services import is_worker
from app.execution_session.services import service as _runtime_service
from app.models.config.game import (
    DEVICE_DELETED_REASON,
    GameDeviceEntry,
    GameEntry,
)
from app.models.config.game_binding import GameBindingOwner
from app.models.config.managed_emulator import ManagedEmulatorEntry
from app.models.config.plugin_emulator import EmulatorEntry
from app.plugin.base.emulator import EmulatorControl
from app.plugin.base.game import DeviceSubscribeError, GameAdapterPlugin, GameControl
from app.plugin.base.managed_emulator import ManagedEmulatorControl
from app.utils import get_logger

if TYPE_CHECKING:
    from app.task.game import BoundEmulator

logger = get_logger("游戏管理")


type _ReleaseRetry = Callable[[], Awaitable[None]]
type _ResourceKey = tuple[str, UUID | None, UUID | None]


@dataclass(eq=False)
class _ResourceRequest:
    resource: _ResourceKey
    subscriber_id: UUID
    ready: asyncio.Future[None]


class _GameManager:
    """对外提供订阅、搜索；add 挂载由 Config 对 GameConfig 实例级 connect 本类方法。"""

    def __init__(self) -> None:
        """初始化发现结果、设备订阅、释放锁及串行准入记录。"""
        self._found: dict[UUID, Any] = {}
        self._subs: dict[LockTicket, GameEntry] = {}
        self._release_locks: dict[LockTicket, asyncio.Lock] = {}
        self._gate_tokens: dict[UUID, _ResourceRequest] = {}
        self._resource_owners: dict[_ResourceKey, _ResourceRequest] = {}
        self._resource_waiters: dict[_ResourceKey, deque[_ResourceRequest]] = {}

        self._pending_releases: dict[_ResourceRequest, _ReleaseRetry] = {}
        self._release_retries: dict[_ReleaseRetry, asyncio.Task[None]] = {}

    def mark_pending_release(self, ticket: LockTicket, retry: _ReleaseRetry) -> None:
        """只标记该远端票实际占用的设备和串行闸门；已有排队者也能触发复查。"""
        entry = self._subs.get(ticket)
        if entry is None:
            return
        resources = [
            sub.resource
            for sub in entry._control._subs.values()
            if sub.ticket == ticket
        ]
        if gate := self._gate_tokens.get(ticket.token):
            resources.append(gate)
        for owner in resources:
            if self._resource_owners.get(owner.resource) is owner:
                self._pending_releases[owner] = retry
                if self._resource_waiters.get(owner.resource):
                    self._retry_release(retry)

    def _retry_release(self, retry: _ReleaseRetry) -> asyncio.Task[None]:
        """同一执行器的多张设备票共享一次复查，不继承申请方的配置事务。"""
        if task := self._release_retries.get(retry):
            return task

        async def check() -> None:
            try:
                # 即使用立即执行的任务工厂，也要先完成整批票据移交和复查登记。
                await asyncio.sleep(0)
                await retry()
            except Exception:
                logger.exception("复查上次执行器退出状态失败")
            finally:
                self._release_retries.pop(retry, None)
                # 已归还的资源由正常 FIFO 交接；只唤醒还被原票阻塞的等待者。
                for owner, callback in tuple(self._pending_releases.items()):
                    if (
                        callback != retry
                        or self._resource_owners.get(owner.resource) is not owner
                    ):
                        continue
                    kind = "串行游戏资源" if owner.resource[0] == "serial" else "设备"
                    for pending in self._resource_waiters.pop(owner.resource, ()):
                        if not pending.ready.done():
                            pending.ready.set_exception(
                                DeviceSubscribeError(
                                    f"上一次执行器退出未确认，{kind}仍锁定，请稍后重试",
                                    reason="unconfirmed_worker",
                                )
                            )

        task = asyncio.create_task(check(), context=Context())
        self._release_retries[retry] = task
        return task

    def _wait_path(
        self, start: UUID, target: UUID
    ) -> list[tuple[UUID, _ResourceKey, UUID]] | None:
        """从当前占用及 FIFO 排队关系查找通向目标订阅者的等待路径。"""
        edges: dict[UUID, list[tuple[_ResourceKey, UUID]]] = {}
        for resource, requests in self._resource_waiters.items():
            owner = self._resource_owners.get(resource)
            predecessors = {owner.subscriber_id} if owner is not None else set()
            for request in requests:
                if request.ready.done():
                    continue
                edges.setdefault(request.subscriber_id, []).extend(
                    (resource, blocker)
                    for blocker in predecessors
                    if blocker != request.subscriber_id
                )
                predecessors.add(request.subscriber_id)
        pending: list[tuple[UUID, list[tuple[UUID, _ResourceKey, UUID]]]] = [
            (start, [])
        ]
        visited: set[UUID] = set()
        while pending:
            subscriber_id, path = pending.pop()
            if subscriber_id == target:
                return path
            if subscriber_id in visited:
                continue
            visited.add(subscriber_id)
            pending.extend(
                (blocker, [*path, (subscriber_id, resource, blocker)])
                for resource, blocker in edges.get(subscriber_id, ())
            )
        return None

    async def _acquire_resource(
        self, resource: _ResourceKey, subscriber_id: UUID
    ) -> _ResourceRequest:
        """在不让出执行的检查与登记后等待，取消时归还排队或已交接资源。"""
        owner = self._resource_owners.get(resource)
        if owner is not None and owner.subscriber_id == subscriber_id:
            raise DeviceSubscribeError(
                f"同一订阅者 {subscriber_id} 已持有互斥资源 {resource}；"
                "请复用已有 handle 或调整资源持有范围",
                reason="same_subscriber_conflict",
            )
        request = _ResourceRequest(
            resource, subscriber_id, asyncio.get_running_loop().create_future()
        )
        if owner is None:
            self._resource_owners[resource] = request
            return request
        blockers = {owner.subscriber_id}
        blockers.update(
            pending.subscriber_id
            for pending in self._resource_waiters.get(resource, ())
            if not pending.ready.done() and pending.subscriber_id != subscriber_id
        )
        for blocker in blockers:
            path = self._wait_path(blocker, subscriber_id)
            if path is not None:
                cycle = [(subscriber_id, resource, blocker), *path]
                description = "; ".join(
                    f"{subscriber} --[{key}]--> {waiting_for}"
                    for subscriber, key, waiting_for in cycle
                )
                raise DeviceSubscribeError(
                    f"订阅将形成等待环：{description}", reason="wait_cycle"
                )
        self._resource_waiters.setdefault(resource, deque()).append(request)
        try:
            if retry := self._pending_releases.get(owner):
                await asyncio.wait(
                    (request.ready, asyncio.shield(self._retry_release(retry))),
                    return_when=asyncio.FIRST_COMPLETED,
                )
            await request.ready
        except BaseException:
            # 取消等待与复查失败可能在同一轮事件循环内发生。
            if request.ready.done() and not request.ready.cancelled():
                request.ready.exception()
            self._release_resource(request)
            raise
        return request

    def _release_resource(self, request: _ResourceRequest) -> None:
        """仅归还本次申请，推进 FIFO 并拒绝同一订阅者的重复申请。"""
        resource = request.resource
        waiting = self._resource_waiters.get(resource)
        if self._resource_owners.get(resource) is not request:
            if waiting is not None and request in waiting:
                waiting.remove(request)
                if not waiting:
                    del self._resource_waiters[resource]
            return
        self._pending_releases.pop(request, None)
        del self._resource_owners[resource]
        if waiting is None:
            return
        while waiting:
            next_request = waiting.popleft()
            if next_request.ready.done():
                continue
            self._resource_owners[resource] = next_request
            next_request.ready.set_result(None)
            for pending in tuple(waiting):
                if pending.subscriber_id != next_request.subscriber_id:
                    continue
                waiting.remove(pending)
                if not pending.ready.done():
                    pending.ready.set_exception(
                        DeviceSubscribeError(
                            f"同一订阅者 {pending.subscriber_id} 已取得互斥资源 {resource}；"
                            "不得重复独立订阅，请复用已有 handle",
                            reason="same_subscriber_conflict",
                        )
                    )
            break
        if not waiting:
            del self._resource_waiters[resource]

    async def get_emulator_instance(
        self, uid: UUID | str, *, device=None
    ) -> BoundEmulator | None:
        """[即将移除][兼容旧专项] 从调用方显式 handle 提供旧模拟器操作面。"""
        from app.task.game import BoundEmulator

        if device is None or not isinstance(device.control, EmulatorControl):
            return None
        if str(device.control.config.uid) != str(uid):
            raise ValueError("所请求游戏与传入设备不一致")
        return BoundEmulator(device)

    @staticmethod
    def game_type_key(entry: GameEntry) -> str | None:
        """主机按插件登记查询，分身只读本轮授权的游戏类型键。"""
        from app.core import Plugin

        return Plugin.game_type_key(entry)

    @staticmethod
    def existing_installation(
        entry: GameEntry, *, exclude: UUID | None = None
    ) -> GameEntry | None:
        """发现及手动登记共用真实路径身份，避免升级后的安装再次导入。"""
        from app.core import Config

        path = getattr(entry.info, "path", None)
        if path is None:
            return None
        identity = os.path.normcase(str(Path(path).resolve()))
        for other in Config.GameConfig.values():
            other_path = getattr(other.info, "path", None)
            if (
                other.uid != exclude
                and type(other).__name__ == type(entry).__name__
                and other_path is not None
                and os.path.normcase(str(Path(other_path).resolve())) == identity
            ):
                return other
        return None

    async def create(self, type_key: str, data: dict) -> UUID:
        from app.core import Config, Plugin

        declaration = next(
            (
                Plugin.game_types[r.uid]
                for r in Plugin.list_plugins()
                if r.uid in Plugin.game_types
                and (plugin_class := r._plugin_cls) is not None
                and issubclass(plugin_class, GameAdapterPlugin)
                and plugin_class.game_type_key == type_key
            ),
            None,
        )
        if declaration is None:
            raise ValueError("游戏适配插件未启用")
        payload = (
            config_contract(declaration.game_class, mode="input", extra="forbid")
            .model_validate(data)
            .model_dump(exclude_unset=True)
        )
        candidate = declaration.game_class.model_validate(payload)
        if (
            data.get("info", {}).get("path")
            and getattr(candidate.info, "path", None) is None
        ):
            raise ValueError("游戏程序或安装路径无效")
        if self.existing_installation(candidate) is not None:
            raise ValueError("该安装路径已存在，请使用已有游戏目标")
        uid = Config.GameConfig.add(declaration.game_class, payload=payload)
        await Config.GameConfig.commit()
        return uid

    async def update(self, uid: UUID, data: dict) -> None:
        from app.core import Config

        entry = Config.GameConfig[uid]
        payload = (
            config_contract(type(entry), mode="input", extra="forbid")
            .model_validate(data)
            .model_dump(exclude_unset=True)
        )
        candidate = type(entry).model_validate(payload)
        # 纯触发器命令须允许复用或取消正在执行的任务，普通配置仍走安装写锁。
        if payload and all(
            isinstance(values, dict)
            and values
            and all((group, field) in entry._cfg_trigger_specs for field in values)
            for group, values in payload.items()
        ):
            await entry.update(candidate)
            return
        if (
            data.get("info", {}).get("path")
            and getattr(candidate.info, "path", None) is None
        ):
            raise ValueError("游戏程序或安装路径无效")
        if self.existing_installation(candidate, exclude=uid) is not None:
            raise ValueError("该安装路径已存在，请使用已有游戏目标")
        if entry.operations_busy:
            raise ValueError("游戏目标正在使用，不能修改安装配置")
        entry._require_write_access()
        ticket = None if entry.is_locked else await entry.lock_x(cascade=False)

        async def unlock() -> None:
            if ticket is not None:
                await entry.unlock(ticket)

        registered = False
        try:
            from app.config import config_manager

            async with config_manager.transaction():
                if ticket is not None:
                    config_manager.on_rollback(unlock)
                registered = True
                await entry.update(candidate)
                if ticket is not None:
                    config_manager.on_commit(unlock)
        finally:
            if not registered and ticket is not None:
                await entry.unlock(ticket)

    async def startup_maintenance(self) -> None:
        # 删除实例 / 目标时因占用未能清理的绑定在这里补做。
        await self.repair_dangling_bindings()

    async def rebuild_control(self, entry: GameEntry) -> GameControl:
        """事务内替换控制器，失败恢复原实例；成功后在事务外刷新并释放旧资源。"""
        from app.config import config_manager

        entry._require_write_access()
        previous = entry._control
        if previous.busy or any(
            previous.device_usage(device.uid) is not None
            for device in entry.devices.values()
        ):
            raise ValueError("设备正在使用，无法重建设备控制器")
        ticket = None if entry.is_locked else await entry.lock_x(cascade=False)
        replacement: GameControl | None = None

        async def rollback() -> None:
            entry._game_control = previous
            if ticket is not None:
                await entry.unlock(ticket)

        async def commit() -> None:
            cleanup_ticket = ticket
            try:
                # 外层保存也可能已解锁；刷新仅占用当前游戏，不持全局配置入口。
                entry._require_write_access()
                if cleanup_ticket is None and not entry.is_locked:
                    cleanup_ticket = await entry.lock_x(cascade=False)
                if replacement is not None and entry._game_control is replacement:
                    await replacement.refresh()
            finally:
                if cleanup_ticket is not None:
                    await entry.unlock(cleanup_ticket)

        registered = False
        try:
            async with config_manager.transaction():
                config_manager.on_rollback(rollback)
                registered = True
                replacement = self.create_control(
                    config=entry, control_class=type(previous)
                )
                from app.models.config.game import game_control_created

                await game_control_created.send_async(entry, control=replacement)
                config_manager.on_commit(commit)
        finally:
            if not registered and ticket is not None:
                await entry.unlock(ticket)
        return replacement

    async def close_devices(self) -> None:
        from app.core import Config

        async def close_installation(control: EmulatorControl) -> None:
            try:

                async def close_registered() -> None:
                    try:
                        await control.refresh()
                    except Exception as error:
                        logger.warning(f"读取设备失败，继续关闭已登记实例：{error}")
                    from app.models.config.game import TRIGGER_TICKET

                    for device in tuple(control.config.devices.values()):
                        try:
                            await control.close(device.uid, ticket=TRIGGER_TICKET)
                        except Exception as error:
                            logger.warning(f"关闭设备失败，继续其他实例：{error}")

                await asyncio.wait_for(close_registered(), timeout=30)
            except Exception as error:
                logger.warning(f"关闭模拟器安装失败，继续其他设备收尾：{error}")

        await asyncio.gather(
            *(
                close_installation(entry._control)
                for entry in Config.GameConfig.values()
                if isinstance(entry._control, EmulatorControl)
            )
        )

    async def update_device(self, uid: UUID, device_uid: UUID, data: dict) -> None:
        from app.core import Config

        entry = Config.GameConfig[uid]
        if data.keys() - {"action"} and (
            entry.actions_busy or entry._control.device_usage(device_uid) is not None
        ):
            raise ValueError("设备正在使用，不能修改连接参数")
        device = entry.devices[device_uid]
        payload = (
            config_contract(type(device), mode="input", extra="forbid")
            .model_validate(data)
            .model_dump(exclude_unset=True)
        )
        await device.update(type(device).model_validate(payload))

    async def write_settings(
        self,
        uid: UUID,
        device_uid: UUID,
        changes: dict[str, int],
        expected: dict[str, int | None] | None,
    ) -> None:
        from app.core import Config
        from app.models.config.game import TRIGGER_TICKET

        entry = Config.GameConfig[uid]
        if not isinstance(entry._control, ManagedEmulatorControl):
            raise ValueError("所选目标不是受控模拟器，不提供实例设置")
        if entry.actions_busy:
            raise ValueError("游戏目标正在使用，不能修改实例设置")
        ticket = await entry.try_lock_x(cascade=False)
        if ticket is None:
            raise ValueError("游戏目标正在使用，不能修改实例设置")
        try:
            await entry._control.save_settings(
                device_uid, changes, expected, ticket=TRIGGER_TICKET
            )
        finally:
            await entry.unlock(ticket)

    async def configure_devices(
        self,
        uid: UUID,
        action: Literal["settings", "stable_mode", "capture"],
        *,
        devices: list[UUID] | None = None,
        changes: dict[str, int] | None = None,
    ) -> dict[str, dict[str, Any]]:
        """同一安装下逐台操作，单台失败交回结果，其余实例继续。"""
        from app.core import Config
        from app.models.config.game import TRIGGER_TICKET

        entry = Config.GameConfig[uid]
        if not isinstance(entry._control, ManagedEmulatorControl):
            raise ValueError("所选目标不是受控模拟器，不提供实例设置")
        control = entry._control
        if entry.actions_busy:
            raise ValueError("游戏目标正在使用，不能修改实例设置")
        ticket = await entry.try_lock_x(cascade=False)
        if ticket is None:
            raise ValueError("游戏目标正在使用，不能修改实例设置")
        try:
            await control.refresh()
            selected = devices if devices is not None else list(entry.devices.keys())
            result: dict[str, dict[str, Any]] = {}
            for device_uid in selected:
                try:
                    device_uid = entry.devices[device_uid].uid
                    value: dict[str, Any] | list[str]
                    if action == "settings":
                        assert changes is not None
                        value = (
                            await control.save_settings(
                                device_uid, changes, None, ticket=TRIGGER_TICKET
                            )
                        ).to_dict()
                    elif action == "stable_mode":
                        value = await control.apply_stable_mode(
                            device_uid, ticket=TRIGGER_TICKET
                        )
                    elif action == "capture":
                        value = await control.capture_baseline(
                            device_uid, ticket=TRIGGER_TICKET
                        )
                    else:
                        raise ValueError("未知实例配置操作")
                    result[str(device_uid)] = {"ok": True, "data": value}
                except Exception as error:
                    logger.opt(exception=True).warning(f"实例配置操作失败：{error}")
                    result[str(device_uid)] = {"ok": False, "message": str(error)}
            return result
        finally:
            await entry.unlock(ticket)

    @staticmethod
    async def _clear_device_baseline(
        game: GameEntry, uid: UUID, *, required: bool
    ) -> None:
        if (
            not isinstance(game, ManagedEmulatorEntry)
            or str(uid) not in game.info.baselines
        ):
            return
        try:
            game._require_write_access()
        except ValueError:
            if required:
                raise ValueError("游戏仍在使用，暂不能恢复设备占位") from None
            logger.info("游戏正在使用，已删除设备的基准设置留待退订后清理")
            return
        game.info.baselines = {
            key: value for key, value in game.info.baselines.items() if key != str(uid)
        }
        await game.commit()

    @staticmethod
    async def on_devices_changed(
        sender: ConfigCollection, event: CollectionChangeEvent
    ) -> None:
        """设备删除后解除引用，保留游戏选择；同编号恢复前清完旧引用。

        占用中的引用延后清理；编号恢复前必须完成全部引用的清理。
        """
        from app.core import Config
        from app.models.script_access import script_users

        if is_worker() or not isinstance(sender.parent, GameEntry):
            return
        assert event.uid is not None
        uid = event.uid
        require_all = event.kind == "add"
        await _GameManager._clear_device_baseline(
            sender.parent, uid, required=require_all
        )

        for script in Config.ScriptConfig.values():
            owners = (script, *script_users(script).values())
            if not any(
                owner.game.game_id == sender.parent.uid and owner.game.device_id == uid
                for owner in owners
            ):
                continue
            try:
                script._require_write_access()
            except ValueError:
                if require_all:
                    raise ValueError(
                        "引用该编号的托管仍在使用，暂不能恢复设备占位"
                    ) from None
                logger.info("托管正在使用，设备删除绑定留待收尾后清理")
                continue
            for item in owners:
                owner = cast(GameBindingOwner, item)
                if (
                    owner.game.game_id == sender.parent.uid
                    and owner.game.device_id == uid
                ):
                    try:
                        owner._require_write_access()
                    except ValueError:
                        if require_all:
                            raise ValueError(
                                "引用该编号的账号仍在使用，暂不能恢复设备占位"
                            )
                        logger.info("账号正在使用，设备删除绑定留待收尾后清理")
                        continue
                    await owner.update(
                        type(owner).model_validate(
                            {
                                "game": {
                                    "device_id": "-",
                                    "unavailable_reason": DEVICE_DELETED_REASON,
                                }
                            }
                        ),
                        check_visibility=False,
                    )

    @staticmethod
    def _dangling_binding_patch(owner: GameBindingOwner) -> dict[str, str] | None:
        """盘上绑定指向已不存在的设备 / 目标时，给出与删除时处理一致的规整结果。

        设备条目不存在或已标记删除时，补做此前因占用而延后的清理。
        """
        from app.core import Config

        binding = owner.game
        if binding.game_id == "@parent":
            return None
        if binding.device_id == "-":
            return None
        cleared = {"game_id": "-", "device_id": "-", "unavailable_reason": ""}
        if binding.game_id == "-":
            # 目标已删除（ref 回落为「-」）：照删除整个目标时的口径清空。
            return cleared
        game = Config.GameConfig.get(binding.game_id)
        if game is None:
            return cleared
        device = game.devices.get(binding.device_id)
        if device is not None:
            return None
        return {"device_id": "-", "unavailable_reason": DEVICE_DELETED_REASON}

    async def repair_dangling_bindings(
        self, scripts: Iterable[Any] | None = None
    ) -> None:
        """把加载时放行的悬空绑定规整成「设备已删除」或未绑定。

        删除时因占用延后的清理，以及其它途径留下的悬空绑定，
        在启动维护与游戏退订后补做。
        不越过其他执行者的业务锁，持锁的任务可在自身收尾时清理；已规整的不再改动。
        """
        from app.config import config_manager
        from app.config.task_fields import _under_task_writes
        from app.core import Config
        from app.models.script_access import script_users

        # 分身只挂载已授权的游戏快照，未挂载不代表设备已经删除。
        if is_worker():
            return
        if scripts is None:
            for game in Config.GameConfig.values():
                if isinstance(game, ManagedEmulatorEntry):
                    active = {str(uid) for uid in game.devices.keys()}
                    for uid in set(game.info.baselines) - active:
                        await self._clear_device_baseline(
                            game, UUID(uid), required=False
                        )

        for script in list(
            Config.ScriptConfig.values() if scripts is None else scripts
        ):
            try:
                # 游戏绑定不能作为任务结果回写，退出本轮配置作用域后再清理。
                if _under_task_writes(script):
                    continue
                candidates = [
                    owner
                    for owner in (script, *script_users(script).values())
                    if isinstance(owner, GameBindingOwner)
                    and self._dangling_binding_patch(owner) is not None
                ]
                if not candidates:
                    continue
                async with config_manager.transaction(new_boundary=True):
                    # 排队期间用户可能已重新选择设备，或另一轮托管已取得锁。
                    try:
                        script._require_write_access()
                    except ValueError:
                        logger.info(
                            f"托管 {script.uid} 正在使用，悬空的游戏绑定留到下次规整"
                        )
                        continue
                    changed = False
                    for owner in candidates:
                        if owner.deleted:
                            continue
                        patch = self._dangling_binding_patch(owner)
                        if patch is None:
                            continue
                        await owner.update(
                            type(owner).model_validate({"game": patch}),
                            check_visibility=False,
                        )
                        changed = True
                    if not changed:
                        continue
                logger.info(
                    f"托管 {script.uid} 的游戏绑定指向已不存在的设备或目标，已规整"
                )
            except Exception as error:
                logger.warning(
                    f"规整托管 {getattr(script, 'uid', script)} 悬空的游戏绑定失败，"
                    f"留到下次：{type(error).__name__}: {error}"
                )

    @staticmethod
    def create_control(
        *, config: GameEntry, control_class: type[GameControl]
    ) -> GameControl:
        """启动激活和重载共用装配入口，策略始终读当前设置。"""
        control = control_class(config=config)
        config._game_control = control
        for kind in ("add", "remove"):
            type(config.devices).disconnect(
                _GameManager.on_devices_changed, phase="runtime", kind=kind
            )
            type(config.devices).connect(
                _GameManager.on_devices_changed, phase="runtime", kind=kind
            )
        return control

    @staticmethod
    async def on_add(sender: object, event: CollectionChangeEvent) -> None:
        """GameConfig 实例级 add / init_add：按已启用声明挂管理实例。

        设备类由游戏配置子类在字段上收窄；此处不再 ``add_type``。
        ``entry`` 缺失或无匹配声明视为异常，上抛以使当次事务失败。
        """
        _ = sender
        if not isinstance(event.entry, GameEntry):
            raise TypeError(f"非 GameEntry: {event.entry}")

        from app.core import Plugin

        for decl in Plugin.game_types.values():
            if isinstance(event.entry, decl.game_class):
                control = _GameManager.create_control(
                    config=event.entry, control_class=decl.control_class
                )
                from app.models.config.game import game_control_created

                await game_control_created.send_async(event.entry, control=control)
                break
        else:
            raise RuntimeError(f"未找到 {type(event.entry)} 对应的 GameTypeDecl")

    @staticmethod
    async def apply_block_ad(enabled: bool) -> None:
        """全局去广告开关变更 → 逐个游戏下发，各品牌自行决定做不做。

        开关是系统级的，作用面却在各品牌的宿主机侧（缓存目录占位等），故由主入口
        统一扇出，而不是等下一次启动实例时顺带处理 —— 用户关掉开关就该立刻生效。
        单个游戏失败不连累其余：这不是事务，只记警告。
        """
        from app.core import Config

        for entry in Config.GameConfig.values():
            try:
                await entry._control.set_block_ad(enabled)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"游戏 {entry.info.name} 去广告开关下发失败: {e}")

    @overload
    async def subscribe(
        self, uid: UUID, *, subscriber_id: UUID, kind: Literal["emulator"]
    ) -> tuple[EmulatorControl, LockTicket]:
        """校验目标为模拟器，取得主配置只读锁并返回模拟器控制器与释放票据。"""
        ...

    @overload
    async def subscribe(
        self, uid: UUID, *, subscriber_id: UUID, kind: Literal["client"]
    ) -> tuple[GameControl[GameEntry, GameDeviceEntry], LockTicket]:
        """校验目标为游戏客户端，取得主配置只读锁并返回控制器与释放票据。"""
        ...

    @overload
    async def subscribe(
        self, uid: UUID, *, subscriber_id: UUID, kind: None = None
    ) -> tuple[GameControl[GameEntry, GameDeviceEntry], LockTicket]:
        """订阅指定游戏主配置，不限定设备类别，返回控制器及本次订阅的释放票据。"""
        ...

    async def subscribe(
        self,
        uid: UUID,
        *,
        subscriber_id: UUID,
        kind: Literal["emulator", "client"] | None = None,
    ) -> tuple[GameControl[GameEntry, GameDeviceEntry] | EmulatorControl, LockTicket]:
        """对主配置加不覆盖子节点的只读锁，返回已挂载管理实例与解锁凭证。

        ``subscriber_id`` 为调用方提供的订阅者身份 UUID，设备申请沿用同一身份。
        任务场景使用本次任务信息树的根 UUID。
        ``kind`` 为 ``emulator`` / ``client`` 时校验 ``info.type`` 与 Control 类型；
        ``kind="emulator"`` 时静态类型收窄为 ``EmulatorControl``。
        """
        from app.core import Config

        entry = Config.GameConfig.get(uid)
        if entry is None:
            raise DeviceSubscribeError(
                f"订阅前找不到游戏：{uid}", reason="game_missing"
            )

        if kind is not None and entry.info.type != kind:
            raise TypeError(f"游戏 {uid} 类型为 {entry.info.type!r}，期望 {kind!r}")
        if kind == "emulator" and not isinstance(entry, EmulatorEntry):
            raise TypeError(f"游戏 {uid} 不是模拟器配置")

        # 不支持并行：先拿全局闸门再订设备（闸门在 subscribe 内、设备在调用方）
        gate = None
        if not entry.info.concurrent_execution:
            try:
                gate = await self._acquire_resource(
                    ("serial", None, None), subscriber_id
                )
            except DeviceSubscribeError as error:
                if error.reason != "same_subscriber_conflict":
                    raise
                # 同一任务已有托管凭证。不能释放父层票据或排队等待自己。
                current = next(
                    (
                        game.info.name
                        for ticket, game in self._subs.items()
                        if (held := self._gate_tokens.get(ticket.token)) is not None
                        and held.subscriber_id == subscriber_id
                    ),
                    "当前游戏",
                )
                raise DeviceSubscribeError(
                    f"串行设备冲突：已持有「{current}」，无法同时申请「{entry.info.name}」的设备。"
                    "请改用继承托管设备，或将这两个设备分开托管。",
                    reason=error.reason,
                ) from error
        try:
            if Config.GameConfig.get(uid) is not entry:
                raise DeviceSubscribeError(
                    f"等待订阅时游戏已删除或替换：{uid}", reason="game_changed"
                )
            control = entry._control
            ticket = await entry.lock_s(cascade=False)
        except BaseException:
            if gate is not None:
                self._release_resource(gate)
            raise
        self._subs[ticket] = entry
        self._release_locks[ticket] = asyncio.Lock()
        control._subscription_manager = self
        control._subscriber_ids[ticket] = subscriber_id
        if gate is not None:
            self._gate_tokens[ticket.token] = gate
        # 等待串行准入期间控制器可能已经重建，取锁后再取得当前对象。
        return control, ticket

    async def reserve_remote_client(
        self, game_id: UUID, device_id: UUID, *, subscriber_id: UUID, usage: str
    ) -> tuple[GameEntry, LockTicket]:
        """托管与账号覆写都在真实游戏锁下复核，不向子进程下发主机票据。"""
        control, ticket = await self.subscribe(
            game_id, subscriber_id=subscriber_id, kind="client"
        )
        try:
            await control._reserve_device(ticket, device_id, usage, None, remote=True)
            return control.config, ticket
        except BaseException:
            await self.unsubscribe(ticket)
            raise

    async def unsubscribe(self, ticket: LockTicket) -> None:
        """尝试还原后解锁；还原异常交给托管收尾，不阻断后续任务。"""
        lock = self._release_locks.get(ticket)
        if lock is None:
            return
        async with lock:
            entry = self._subs.get(ticket)
            if entry is None:
                return
            try:
                try:
                    await entry._control.unsubscribe_all(ticket)
                finally:
                    # 备份与下次重试归插件；配置恢复失败不能长期占用调度资源。
                    await entry.unlock(ticket)
                    entry._control._subscriber_ids.pop(ticket, None)
                    del self._subs[ticket]
                    del self._release_locks[ticket]
            finally:
                gate = self._gate_tokens.pop(ticket.token, None)
                if gate is not None:
                    self._release_resource(gate)
                await self.repair_dangling_bindings()

    async def search(self) -> dict[str, dict[str, Any]]:
        """逐一调用已启用插件声明的 search，暂存未激活实例并返回目录。"""
        from app.core.plugin import Plugin

        found: dict[UUID, Any] = {}
        catalog: dict[str, dict[str, Any]] = {}
        for uid, decl in tuple(Plugin.game_types.items()):
            try:
                rows = await Plugin.search_game_adapter(uid, decl)
            except Exception as error:
                logger.opt(exception=True).warning(
                    f"{decl.game_class.__name__} 发现安装失败：{error}"
                )
                continue
            for entry in rows:
                if type(entry) is not decl.game_class:
                    logger.warning(
                        f"{decl.game_class.__name__} 返回了不属于本适配器的发现结果"
                    )
                    continue
                if self.existing_installation(entry) is not None:
                    continue
                found[entry.uid] = entry
                catalog[str(entry.uid)] = {
                    "name": entry.info.name,
                    "type": entry.info.type,
                    "path": entry.model_dump(context={"audience": "api"})
                    .get("info", {})
                    .get("path"),
                    "concurrent_execution": entry.info.concurrent_execution,
                }
        self._found = found
        return catalog

    async def add_found(self, uid: UUID) -> GameEntry:
        """在一次提交中导入搜索结果及其配置。"""
        from app.core import Config

        if uid not in self._found:
            raise KeyError(f"搜索结果不存在或已过期: {uid}")
        if uid in Config.GameConfig:
            raise ValueError(f"游戏已存在: {uid}")
        found = self._found[uid]
        if not isinstance(found, GameEntry):
            raise TypeError(f"非 GameEntry: {type(found)}")
        if self.existing_installation(found) is not None:
            raise ValueError("该安装路径已存在，请使用已有游戏目标")

        Config.GameConfig.add(
            type(found),
            uid=uid,
            payload=found.model_dump(context={"audience": "persist"}),
        )
        await Config.GameConfig.commit()
        entry = Config.GameConfig[uid]
        self._found.pop(uid)
        return entry


GameManager = _runtime_service("game_manager", _GameManager)
