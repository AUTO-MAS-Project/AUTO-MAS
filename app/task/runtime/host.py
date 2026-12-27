"""主进程持有运行树和资源票据，按本轮授权提供任务服务。"""

import secrets
from contextlib import AsyncExitStack
from typing import TYPE_CHECKING
from urllib.parse import urlsplit
from uuid import UUID

from app.config.task_projection import _has_projected_reference, task_snapshot
from app.config.task_values import RuntimePaths, runtime_paths
from app.execution_session.errors import SessionUnavailable, SessionUnsupported
from app.execution_session.manager import SessionLease
from app.execution_session.protocol import Frame
from app.execution_session.transport import WorkerChannel
from app.execution_session.types import WorkerLaunchSpec
from app.models.notification import report_view

from . import mirror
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
        self._script_paths: RuntimePaths = frozenset()
        self._user_paths: dict[str, RuntimePaths] = {}
        super().__init__()
        self.games = GameReservations()
        self._cleanup = AsyncExitStack()
        self._plans: dict[UUID, Frame] = {}
        self._download_owner = f"worker:{script.uid}:{secrets.token_hex(16)}"
        self._downloads: dict[str, DownloadRequest] = {}
        self._held: dict[str, tuple[UserEntry, LockTicket]] = {}
        self._game_leases: set[str] = set()
        self._failed_game_leases: set[str] = set()

    async def _referenced_plans(
        self, entry: "ScriptEntry | UserEntry", snapshot: Frame
    ) -> Frame:
        from app.core import Config

        snapshots = {}
        for (group, name), ref in type(entry)._cfg_ref_specs.items():
            if ref.target != "PlanConfig":
                continue
            key = getattr(getattr(entry, group), name)
            if not isinstance(key, UUID) or not _has_projected_reference(
                snapshot, group, name, key
            ):
                continue
            if key in self._plans:
                snapshots[str(key)] = self._plans[key]
                continue
            plan = Config.PlanConfig.get(key)
            if plan is None:
                raise SessionUnsupported("引用的计划已删除")
            ticket = await plan.lock_s()
            self._cleanup.push_async_callback(plan.unlock, ticket)
            snapshots[str(key)] = self._plans[key] = task_snapshot(plan, "plan")
        return snapshots

    async def _release(self, uid: str) -> None:
        entry, ticket = self._held[uid]
        # 账号授权立即撤销。L3 独立持有设备到本段派发结束，不保留账号锁或路径。
        try:
            await entry.unlock(ticket)
        finally:
            self._user_paths.pop(uid, None)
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
            plans = await self._referenced_plans(entry, payload)
        except SessionUnsupported as error:
            return await self._failed_user_resource(uid, error)
        self._user_paths[uid] = runtime_paths(entry, payload)
        return {
            "plans": plans,
            "snapshot": payload,
            "report_policy": report_view.task_policy(entry),
            "statistics": bool(Notify.user_statistic_targets(entry)),
        }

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
            failure = await self._failed_user_resource(uid, error)
            # 快照可能仍挂在分身；只允许它收尾，不再授权历史、通知或设备。
            self._failed_game_leases.add(uid)
            return failure
        self._game_leases.add(uid)
        return {"game": game}

    async def _release_user_game(self, uid: str) -> None:
        await self.games.release(uid)
        self._game_leases.discard(uid)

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

    async def dispatch(self, method: str, data: Frame) -> object:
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
                str(entry.uid) for entry, _ in self._held.values()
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
        if method == "patch_script":
            from app.core import Config

            from .changes import apply_patch

            if (
                self._script_token is None
                or self.entry._lock_x != self._script_token
                or data["uid"] != str(self.script.uid)
                or Config.ScriptConfig.get(self.script.info.script_id) is not self.entry
            ):
                raise SessionUnavailable("托管租约已失效")
            await apply_patch(
                self.entry, data["patch"], self._script_paths, self._script_token
            )
            return None
        if method == "patch_user":
            from .changes import apply_patch

            uid = data["uid"]
            if uid not in self._held:
                raise SessionUnavailable("账号租约已失效")
            entry, ticket = self._held[uid]
            if (
                self.entry.users.get(self.script.users[uid].info.user_id) is not entry
                or entry._lock_x != ticket.token
            ):
                raise SessionUnavailable("账号租约已失效")
            await apply_patch(entry, data["patch"], self._user_paths[uid], ticket.token)
            return None
        if method == "release_user":
            uid = data["uid"]
            if uid in self._failed_game_leases:
                self._failed_game_leases.remove(uid)
            elif uid not in self._held:
                raise SessionUnavailable("账号租约已失效")
            else:
                await self._release(uid)
            return None
        return await dispatch_service(self.script, self._held, method, data)

    async def handle_message(self, message: Frame) -> Frame | None:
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
                        message["method"], message["data"]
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
                await mirror.apply(self.script, message)
        return None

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
        local_plugins = collect_worker_local_plugins(used_plugins, game_modules)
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
            "game": game,
            "global_statistics": report_view.global_statistics_enabled(Config.setting),
            "type": "run",
            "plans": await self._referenced_plans(self.entry, config_snapshot),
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
            "tree": mirror.snapshot(self.script),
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
            "config": config_snapshot,
            "report_policy": report_view.task_policy(self.entry),
        }
        self._script_paths = runtime_paths(self.entry, request["config"])
        await self.exchange(lease, spec, request)


async def run_remote_script(
    lease: SessionLease,
    script: "TaskScriptItem",
    entry: "ScriptEntry",
    module: str,
    spec: WorkerLaunchSpec,
) -> None:
    await RemoteL3Runner(script, entry).run(lease, module, spec)
