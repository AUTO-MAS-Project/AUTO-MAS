"""主进程持有运行树和资源票据，按本轮授权提供任务服务。"""

import asyncio
import secrets
from contextlib import AsyncExitStack
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from app.config.task_projection import task_snapshot
from app.execution_session.errors import SessionUnavailable, SessionUnsupported
from app.execution_session.manager import SessionLease
from app.execution_session.protocol import Frame
from app.execution_session.transport import WorkerChannel
from app.execution_session.types import WorkerLaunchSpec
from app.models.notification import report_view

from . import mirror
from .config_host import ConfigSession
from .games import GameReservations
from .operations import dispatch_service
from .outcome import check_terminal
from .plugins import (
    collect_service_plugins,
    collect_worker_game_modules,
    collect_worker_import_roots,
    collect_worker_local_plugins,
)

if TYPE_CHECKING:
    from app.config import LockTicket
    from app.models.config import GlobalConfig, ScriptEntry, UserEntry
    from app.models.schema import DownloadRequest
    from app.models.task import TaskScriptItem


def sanitize_proxy_address(raw: str | None) -> str | None:
    """仅放行不含凭据的规范代理地址，带 userinfo 或非法格式一律剥离为 None。"""
    from app.core.config.manager import normalize_proxy_address

    normalized = normalize_proxy_address(raw)
    if not normalized:
        return None
    try:
        parsed = urlsplit(normalized)
    except ValueError:
        return None
    if (
        not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        return None
    return normalized


def sanitize_global_setting(setting: "GlobalConfig") -> Frame:
    """构建子执行器可用的只读全局设置快照，严格剥离全部凭据与通道密钥。"""
    payload = task_snapshot(
        setting, "global", excluded_groups=report_view.SOURCE_GROUPS
    )
    payload.update(report_view.global_view(setting))
    update = payload.get("Update")
    if isinstance(update, dict):
        update.pop("MirrorChyanCDK", None)
        update.pop("LastUpdateHistory", None)
        update["ProxyAddress"] = (
            sanitize_proxy_address(setting.Update.ProxyAddress) or ""
        )
    payload.pop("Replay", None)
    data = payload.get("Data")
    if isinstance(data, dict):
        data.pop("ShareAppearanceUploads", None)
    return payload


def project_worker_script(entry: "ScriptEntry") -> Frame:
    return task_snapshot(entry, "script")


class RemoteL3Runner(WorkerChannel):
    def __init__(self, script: "TaskScriptItem", entry: "ScriptEntry"):
        self.script = script
        self.entry = entry
        self._script_token = entry._lock_x
        self.config = ConfigSession(self.dispatch)
        self._user_views: dict[str, str] = {}
        self._game_views: dict[str, str] = {}
        super().__init__()
        self.games = GameReservations()
        self._cleanup = AsyncExitStack()
        self._download_owner = f"worker:{script.uid}:{secrets.token_hex(16)}"
        self._downloads: dict[str, DownloadRequest] = {}
        self._held: dict[str, tuple[UserEntry, LockTicket]] = {}
        self._game_leases: dict[str, str] = {}
        self._failed_game_leases: dict[str, str] = {}

    async def _release(self, uid: str) -> None:
        entry, ticket = self._held[uid]
        # 账号授权立即撤销。L3 独立持有设备到本段派发结束，不保留账号锁或路径。
        try:
            if key := self._user_views.pop(uid, None):
                await self.config.detach(key)
        finally:
            await entry.unlock(ticket)
            del self._held[uid]

    async def _lock_user(self, uid: str) -> bool | str:
        if uid in self._held or uid in self._failed_game_leases:
            raise SessionUnavailable("账号已持锁")
        user = self.script.users[uid]
        entry = self.entry.users.get(user.info.user_id)
        if entry is None or (user._config_ref and user._config_ref() is not entry):
            return False
        ticket = await entry.try_lock_x(cascade=True)
        if ticket is None:
            return "busy"
        self._held[uid] = entry, ticket
        if self.entry.users.get(user.info.user_id) is not entry:
            await self._release(uid)
            return False
        return True

    async def _failed_user_resource(self, uid: str, error: Exception) -> Frame:
        from app.task.history_core import record_resource_failure

        try:
            await record_resource_failure(
                self.script, self.script.users[uid], stage="账号", error=error
            )
        finally:
            await self._release(uid)
        return {"unsupported": str(error)}

    async def _snapshot_user(self, uid: str) -> Frame:
        from app.core import Notify

        entry, _ = self._held[uid]
        payload = task_snapshot(entry, "account")
        try:
            view = self.config.attach(
                entry,
                current=lambda: (
                    self.entry.users.get(entry.uid) is entry and uid in self._held
                ),
                token=self._held[uid][1].token,
                projection=payload,
                inputs=report_view.mount_task_policy(
                    type(entry), payload, report_view.task_policy(entry)
                ),
            )
        except SessionUnsupported as error:
            return await self._failed_user_resource(uid, error)
        self._user_views[uid] = view["lease"]
        return {
            "view": view,
            "statistics": bool(Notify.user_statistic_targets(entry)),
        }

    def _bind_game(self, owner: str, payload: Frame | None) -> None:
        if payload is None:
            return
        from app.core import Config

        game = Config.GameConfig[payload["uid"]]
        view = self.config.attach(
            game,
            projection=payload["snapshot"],
            inputs=payload.pop("snapshot"),
            current=lambda: (
                owner in self.games.tickets and Config.GameConfig.get(game.uid) is game
            ),
            shared=True,
        )
        self._game_views[owner] = view["lease"]
        payload["view"] = view

    async def _acquire_user_game(self, uid: str) -> Frame:
        from app.plugin.base.game import DeviceSubscribeError

        held = self._held.get(uid)
        if held is None or uid in self._game_leases:
            raise SessionUnavailable("账号租约无效或已申请设备")
        entry, ticket = held
        user = self.script.users[uid]
        if (
            self.entry.users.get(user.info.user_id) is not entry
            or entry._lock_x != ticket.token
        ):
            raise SessionUnavailable("账号租约已失效")
        try:
            game = await self.games.reserve(
                uid, entry, subscriber=self.script.root.uid, usage=user.info.name
            )
        except (SessionUnsupported, DeviceSubscribeError) as error:
            generation = self._user_views[uid]
            failure = await self._failed_user_resource(uid, error)
            # 快照可能仍挂在分身；只允许它收尾，不再授权历史、通知或设备。
            self._failed_game_leases[uid] = generation
            return failure
        self._game_leases[uid] = self._user_views[uid]
        self._bind_game(uid, game)
        return {"game": game}

    async def _release_user_game(self, uid: str) -> None:
        if (key := self._game_views.pop(uid, None)) and key in self.config.leases:
            await self.config.detach(key)
        await self.games.release(uid)
        self._game_leases.pop(uid, None)

    async def _release_held_user(self, uid: str) -> None:
        if uid in self._held:
            await self._release(uid)

    async def _release_download(self, key: str) -> None:
        from app.core import Downloads
        from app.utils.common.fluxdown_cli import FluxdownCancelUnconfirmed

        if self._downloads.pop(key, None) is None:
            return
        if not await Downloads.release(key, owner=self._download_owner, scoped=True):
            raise FluxdownCancelUnconfirmed("执行器下载未确认停写")

    async def dispatch(
        self, method: str, data: Frame, *, scope: list[str] | None = None
    ) -> object:
        # 配置代理在事务内代调服务时复用原执行者的授权；普通管道调用显式携带本轮范围。
        if scope is None:
            scope = self.config.scope.get(None)
        held = self._held
        if scope is not None:
            held = {}
            for uid, key in self._user_views.items():
                if key in scope:
                    self.config.leases[key].check()
                    held[uid] = self._held[uid]
        if method in {"acquire_user_game", "release_user_game", "release_user"}:
            uid = data["uid"]
            generation = (
                self._game_leases.get(uid)
                if method == "release_user_game"
                else self._user_views.get(uid) or self._failed_game_leases.get(uid)
            )
            if not generation or data.get("lease") != generation:
                raise SessionUnavailable("账号租约已失效")

        if method == "download":
            from app.core import Downloads
            from app.models.schema import DownloadRequest
            from app.utils.common.fluxdown_cli import FluxdownCancelUnconfirmed

            request = DownloadRequest.model_validate(data["request"])
            key = request.cache_key
            registered = self._downloads.get(key)
            if registered is None and data["start"] is True:
                if not Downloads.request(
                    request, owner=self._download_owner, scoped=True
                ):
                    raise SessionUnavailable("下载资源忙")
                self._downloads[key] = registered = request
                self._cleanup.push_async_callback(self._release_download, key)
            if registered is None or registered != request:
                raise SessionUnavailable("执行器未登记该下载请求")
            snapshot = Downloads.query(registered, owner=self._download_owner)
            if snapshot.writer_unconfirmed:
                raise FluxdownCancelUnconfirmed("执行器下载未确认停写")
            return snapshot.model_dump(mode="json")
        if method == "notice":
            from app.core import Publisher
            from app.core.ws import protocol
            from app.models.schema import WSTaskNoticeData

            task = self.script.task_info
            if task is None:
                raise SessionUnavailable("托管已脱离任务树")
            await Publisher.send(
                id=task.task_id,
                type=protocol.TASK_NOTICE,
                data=WSTaskNoticeData.model_validate(data["notice"]),
            )
            return None
        if method == "try_group":
            keys = data["uids"]
            if len(set(keys)) != len(keys) or self._held:
                raise SessionUnavailable("批次账号重复或尚未释放")
            rows = {}
            async with AsyncExitStack() as partial:
                for key in keys:
                    locked = await self._lock_user(key)
                    if locked == "busy":
                        return "busy"
                    if locked:
                        partial.push_async_callback(self._release_held_user, key)
                    rows[key] = None
                # 全组锁成功后再生成快照；避免后续账号忙时重复结算前缀失败。
                for key in keys:
                    if key in self._held:
                        rows[key] = await self._snapshot_user(key)
                partial.pop_all()
            return rows
        if method == "used_slots":
            from app.core import Plugin

            selected = frozenset(data["users"])
            if not selected or not selected.issubset(
                str(entry.uid) for entry, _ in held.values()
            ):
                raise SessionUnavailable("共享槽查询超出账号租约")
            with Plugin.execution_adapter(self.entry) as (decl, _):
                if decl.shared_slots is None:
                    raise SessionUnsupported("专项未声明共享槽查询")
                return sorted(decl.shared_slots(self.entry, selected))
        if method == "try_user":
            uid = data["uid"]
            locked = await self._lock_user(uid)
            if locked is not True:
                return "busy" if locked == "busy" else None
            try:
                return await self._snapshot_user(uid)
            except BaseException:
                await self._release_held_user(uid)
                raise
        if method == "acquire_user_game":
            return await self._acquire_user_game(data["uid"])
        if method == "release_user_game":
            uid = data["uid"]
            if uid not in self._game_leases:
                raise SessionUnavailable("设备租约已失效")
            await self._release_user_game(uid)
            return None
        if method.startswith("cfg."):
            return await self.config.dispatch(method, data)
        if method == "release_user":
            uid = data["uid"]
            if uid in self._failed_game_leases:
                del self._failed_game_leases[uid]
            elif uid not in self._held:
                raise SessionUnavailable("账号租约已失效")
            else:
                await self._release(uid)
            return None
        return await dispatch_service(self.script, held, method, data)

    async def handle_message(self, message: Frame) -> Frame | None:
        if message["type"] == "close_owner":
            await self.config.dispatch("cfg.close_owner", message)
            return None
        match message["type"]:
            case "recovery":
                from app.core.script_update_recovery import RecoveryIncident
                from app.task.script_update import record_recovery_event

                record_recovery_event(
                    RecoveryIncident(
                        **{
                            **message["event"],
                            "script_id": str(self.entry.uid),
                            "script_type": self.script.info.script_type,
                        }
                    )
                )
            case "call":
                from app.utils.common.fluxdown_cli import (
                    FluxdownCancelUnconfirmed,
                )

                reply = {"type": "reply", "id": message["id"]}
                try:
                    reply["value"] = await self.dispatch(
                        message["method"],
                        message["data"],
                        scope=message["data"].get("account_leases", []),
                    )
                except FluxdownCancelUnconfirmed:
                    raise
                except Exception:
                    reply["error"] = "主进程处理执行器请求失败"
                return reply
            case "terminal":
                check_terminal(message)
                return
            case _:
                mirror.apply(self.script, message)
        return None

    def concurrent(self, message: Frame) -> bool:
        return message["type"] == "close_owner" or (
            message["type"] == "call" and message["method"].startswith("cfg.")
        )

    def watch_progress(self, progress):
        return self.config.watch_progress(progress)

    async def on_connected(self, send):
        self.config.send = send

    async def on_disconnected(self):
        await self.config.close()
        self._user_views.clear()

    def _collection_views(self, game_modules: set[str]) -> Frame:
        """只发根集合的操作入口。已有成员只按可见引用或实际租约开放。"""
        from app.config import ConfigCollection
        from app.core import Config, Plugin
        from app.models.config.game import GameEntry
        from app.models.config.plan import PlanEntry

        decl = Plugin.script_decl(self.entry)
        types: dict[str, set[type]] = {
            "ScriptConfig": {type(self.entry)},
            "PlanConfig": {PlanEntry, decl.plan_type}
            if decl and decl.plan_type
            else {PlanEntry},
            "GameConfig": {GameEntry},
        }
        result = {}
        for name, allowed in types.items():
            collection = getattr(Config, name, None)
            if not isinstance(collection, ConfigCollection):
                continue
            if name == "GameConfig":
                allowed.update(
                    cls
                    for cls in collection.entry_types.values()
                    if cls.__module__.split(".", 1)[0] in game_modules
                )

            def current(key=name, root=collection) -> bool:
                return getattr(Config, key) is root

            result[name] = self.config.attach(
                collection,
                current=current,
                root_types=allowed,
                shared=True,
            )
        return result

    async def run(
        self, lease: SessionLease, module: str, spec: WorkerLaunchSpec
    ) -> None:
        if lease.session.target != self.script.info.execution_session:
            raise SessionUnavailable("租约与托管执行位置不符")
        async with self._cleanup:
            game = await self.games.reserve(
                "script",
                self.entry,
                subscriber=self.script.root.uid,
                usage=self.script.info.name,
            )
            self._cleanup.push_async_callback(self.games.release, "script")
            try:
                await self._run_worker(lease, module, spec, game)
            finally:
                for uid in self._held:
                    self._cleanup.push_async_callback(self._release, uid)
                # 分身断开时仍需回收已经结束账号留下的设备预约。
                for uid in self._game_leases:
                    self._cleanup.push_async_callback(self._release_user_game, uid)

    async def _run_worker(
        self,
        lease: SessionLease,
        module: str,
        spec: WorkerLaunchSpec,
        game: Frame | None,
    ) -> None:
        from app.core import Config

        plugin_name, service_plugins, plugin_config = collect_service_plugins(
            self.entry
        )
        used_plugins = [
            name
            for name in (plugin_name, *(item["name"] for item in service_plugins))
            if name
        ]
        game_modules = collect_worker_game_modules(self.entry, self.script, game)
        from app.core.background_tasks import wait_until_settled
        from app.utils.common.log_flow.contracts import PluginSourceRoot
        from app.utils.common.log_flow.runtime_env import capture_catalog
        from app.utils.common.log_flow.session import LogFlowSession, SessionOpenError

        installed: set[str] = set()
        local_plugins = collect_worker_local_plugins(
            used_plugins, game_modules, installed=installed
        )
        catalog = capture_catalog(
            tuple(PluginSourceRoot.model_validate(item) for item in local_plugins),
            tuple(sorted(installed)),
        )
        setting_snapshot = (
            sanitize_global_setting(Config.setting)
            if hasattr(Config, "setting")
            else {}
        )
        proxy = (
            sanitize_proxy_address(Config.setting.Update.ProxyAddress)
            if hasattr(Config, "setting")
            else None
        )
        config_snapshot = project_worker_script(self.entry)
        request: Frame = {
            "plugin_imports": catalog.model_dump(mode="json") if catalog else None,
            "game": game,
            "global_statistics": report_view.global_statistics_enabled(Config.setting),
            "type": "run",
            "module": module,
            "plugin_name": plugin_name,
            "service_plugins": service_plugins,
            "plugin_config": plugin_config,
            "version": getattr(Config, "VERSION", ""),
            "proxy": proxy,
            "setting": setting_snapshot,
            "local_plugins": local_plugins,
            # 任务计划程序启动的解释器不会继承宿主挂载的 SDK、插件库与本地源码插件目录。
            "import_roots": collect_worker_import_roots(local_plugins),
            "tree": mirror.snapshot(self.script, self.config),
            "paths": {
                **{
                    name: str(getattr(spec, name))
                    for name in ("source_root", "work_path", "data_path", "cwd")
                },
                "config_path": str(
                    getattr(Config, "config_path", spec.work_path / "config")
                ),
                "resource_path": str(
                    getattr(Config, "resource_path", spec.source_root / "res")
                ),
            },
        }
        from app.config import ConfigEntry

        self._bind_game("script", game)
        request["config_session"] = self.config.epoch
        request["collections"] = self._collection_views(game_modules)
        if used_plugins:
            from app.core import Plugin

            for record in Plugin.list_plugins():
                name = record.info.plugin_name
                plugin_config = record._config
                if name not in used_plugins or not isinstance(
                    plugin_config, ConfigEntry
                ):
                    continue
                payload = task_snapshot(
                    plugin_config, "service", excluded_groups=report_view.SOURCE_GROUPS
                )

                def current_plugin(r=record, cfg=plugin_config) -> bool:
                    return r._config is cfg

                request.setdefault("plugin_configs", {})[name] = self.config.attach(
                    plugin_config,
                    current=current_plugin,
                    shared=True,
                    allowed=payload,
                    inputs=payload,
                    projection=payload,
                )
        if plugin_name in request.get("plugin_configs", {}):
            request.pop("plugin_config", None)
        for service in service_plugins:
            if service["name"] in request.get("plugin_configs", {}):
                service.pop("config", None)
        request["script_view"] = self.config.attach(
            self.entry,
            token=self._script_token,
            projection=config_snapshot,
            inputs=report_view.mount_task_policy(
                type(self.entry), config_snapshot, report_view.task_policy(self.entry)
            ),
            current=lambda: (
                self._script_token is not None
                and Config.ScriptConfig.get(self.script.info.script_id) is self.entry
            ),
        )
        if isinstance(getattr(Config, "setting", None), ConfigEntry):
            setting = Config.setting
            allowed = {
                name: dict(fields)
                for name, fields in setting_snapshot.items()
                if isinstance(fields, dict) and name not in report_view.SOURCE_GROUPS
            }
            allowed.get("Update", {}).pop("ProxyAddress", None)
            request["setting_view"] = self.config.attach(
                setting,
                current=lambda: Config.setting is setting,
                allowed=allowed,
                inputs=request.pop("setting"),
                shared=True,
            )
        # 从快照到取得读租约之间没有 await。远端可能随时再派生分析进程。
        try:
            reader = LogFlowSession.acquire_environment_reader()
        except SessionOpenError as exc:
            raise SessionUnavailable("插件环境正在变更，暂时无法启动执行器") from exc
        try:
            await self.exchange(lease, spec, request)
        finally:
            process = self.unconfirmed_worker
            if process is None:
                reader.release()
            else:
                # 管道和账号授权随本轮结束，设备互斥必须持续到进程树退出。
                # 只保留票据与进程，不让延迟回调持有整个任务树。
                devices = self.games.detach(reader.retry)
                self._game_leases.clear()

                async def release_devices() -> None:
                    await wait_until_settled(asyncio.create_task(devices.aclose()))

                reader.defer(
                    lambda: WorkerChannel._force_stop_worker(process),
                    after_exit=release_devices,
                )


async def run_remote_script(
    lease: SessionLease,
    script: "TaskScriptItem",
    entry: "ScriptEntry",
    module: str,
    spec: WorkerLaunchSpec,
    *,
    stop: asyncio.Event | None = None,
) -> None:
    runner = RemoteL3Runner(script, entry)
    if stop is not None:
        runner.stop = stop
    await runner.run(lease, module, spec)
