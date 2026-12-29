"""L2 驱动器。测试用本机进程通过父子专用管道通信，不开放网络监听。"""

import asyncio
import os
import secrets
import sys
from collections.abc import Iterable
from contextlib import AsyncExitStack
from dataclasses import asdict
from typing import TYPE_CHECKING
from urllib.parse import urlsplit
from uuid import UUID

import psutil

from app.config.fields.exposure import is_secret_field
from app.config.task_fields import _private_task_inputs
from app.config.task_projection import _export_task_input, _has_projected_reference
from app.models.notification import report_view

from . import mirror
from .config_host import ConfigSession
from .errors import SessionUnavailable, SessionUnsupported
from .games import GameReservations
from .manager import SessionLease
from .projection import worker_fields
from .protocol import VERSION, Frame, check_terminal, packets, receive
from .provider import WorkerHandle
from .types import WorkerLaunchSpec

if TYPE_CHECKING:
    from app.config import ConfigEntry, LockTicket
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


def sanitize_config_entry(entry: "ConfigEntry") -> Frame:
    """导出配置初值并剥离所有加密、密钥、掩码及通知凭据字段。"""
    payload = _export_task_input(
        entry, audience="persist", extra_groups=report_view.SOURCE_GROUPS
    )
    for field_name, field_info in type(entry).model_fields.items():
        if is_secret_field(field_info):
            payload.pop(field_name, None)
    for group_name in getattr(entry, "_cfg_group_fields", ()):
        group_payload = payload.get(group_name)
        if not isinstance(group_payload, dict):
            continue
        group_model = type(getattr(entry, group_name))
        for field_name, field_info in group_model.model_fields.items():
            if is_secret_field(field_info):
                group_payload.pop(field_name, None)
    return payload


def sanitize_global_setting(setting: "GlobalConfig") -> Frame:
    """构建子执行器可用的全局设置初值，严格剥离全部凭据与通道密钥。"""
    payload = sanitize_config_entry(setting)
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


def collect_worker_game_modules(
    entry: "ScriptEntry",
    script: "TaskScriptItem",
    reserved_game: Frame | None = None,
) -> set[str]:
    """收集本次任务（托管及本次账号）实际绑定的客户端游戏适配器顶层模块名。"""
    from app.config import UiVisibility
    from app.core import Config

    modules: set[str] = set()
    if reserved_game is not None:
        for key in ("config", "control"):
            pair = reserved_game.get(key)
            if isinstance(pair, (list, tuple)) and pair and pair[0]:
                modules.add(str(pair[0]).split(".", 1)[0])

    # 独立账号可能在运行期通过 acquire_user_game 绑定不同的客户端游戏适配器。
    game_config = getattr(Config, "GameConfig", None)
    if game_config is None:
        return modules
    for user in script.users.values():
        owner = entry.users.get(user.info.user_id)
        if (
            owner is None
            or owner._ui_visibility("game", "game_id") == UiVisibility.HIDE
        ):
            continue
        binding = getattr(owner, "game", None)
        if binding is None or binding.game_id in ("-", "@parent"):
            continue
        game = game_config.get(binding.game_id)
        if game is None or game.info.type != "client":
            continue
        modules.add(type(game).__module__.split(".", 1)[0])
        control = getattr(game, "_control", None)
        if control is not None:
            modules.add(type(control).__module__.split(".", 1)[0])
    return modules


def collect_worker_local_plugins(
    plugin_names: Iterable[str],
    import_names: Iterable[str] = (),
    *,
    installed: set[str] | None = None,
) -> list[Frame]:
    """核对并收集本次子执行器实际用到的本地源码插件入口。

    仅检查本次任务依赖的插件（专项、依赖服务及实际绑定的游戏适配器）；
    先检查待重载状态再判断来源，避免移走本地覆盖或修改源码后，
    宿主与分身运行不同版本的插件。
    """
    from app.core import Plugin
    from app.plugin.types import PluginCodeDrift, PluginState

    wanted_names = {name for name in plugin_names if name}
    wanted_imports = {name for name in import_names if name}
    if not wanted_names and not wanted_imports:
        return []
    entries: list[Frame] = []
    seen: set[tuple[str, str]] = set()
    for record in Plugin.list_plugins():
        if record.info.state != PluginState.ENABLED or record.info.is_core:
            continue
        import_name = str(record.info.import_name or "").strip()
        if record.info.plugin_name not in wanted_names and (
            not import_name or import_name not in wanted_imports
        ):
            continue
        # 必须在过滤 source == "local" 之前检查：移走本地覆盖目录后，
        # 发现流程会把来源切回安装包并标为 NEEDS_RELOAD，此时宿主仍跑旧代码。
        if record.info.code_drift == PluginCodeDrift.NEEDS_RELOAD:
            raise SessionUnavailable(
                f"插件 `{record.info.plugin_name}` 已变动但尚未重载，请先重载插件后再使用桌面分身"
            )
        if record.info.source != "local":
            if installed is not None and import_name:
                installed.add(import_name)
            continue
        if not import_name or record._project_dir is None:
            continue
        project_dir = record._project_dir.resolve()
        if not project_dir.is_dir():
            continue
        key = (import_name, os.path.normcase(str(project_dir)))
        if key in seen:
            continue
        seen.add(key)
        entries.append({"name": import_name, "import_root": str(project_dir)})
    return entries


def collect_worker_import_roots(local_plugins: Iterable[Frame] = ()) -> list[str]:
    """收集子执行器导入根目录，仅前置本次实际用到的本地源码插件目录。"""
    roots: list[str] = []
    seen: set[str] = set()

    def add(raw: str) -> None:
        if not raw:
            return
        resolved = os.path.abspath(raw)
        key = os.path.normcase(resolved)
        if key not in seen:
            seen.add(key)
            roots.append(resolved)

    for item in local_plugins:
        add(str(item["import_root"]))
    for path in sys.path:
        add(path)
    return roots


def collect_service_plugins(entry: "ScriptEntry") -> tuple[str | None, list[Frame]]:
    """收集当前托管适配器在子执行器内所需的已启用依赖服务/引擎插件（含脱敏只读配置）。"""
    from app.core import Plugin
    from app.plugin.base.extension import ExtensionPlugin
    from app.plugin.base.game import GameAdapterPlugin
    from app.plugin.base.script import ScriptAdapterPlugin
    from app.plugin.types import PluginState

    enabled = [
        record
        for record in Plugin.list_plugins()
        if record.info.state == PluginState.ENABLED
        and record._plugin_cls is not None
        and not record.info.is_core
    ]
    root_record = None
    for record in enabled:
        registration = Plugin.registered_script(record)
        if registration is not None and registration[1].script_type is type(entry):
            root_record = record
            break
    if root_record is None:
        return None, []

    provider_by_service: dict[str, object] = {}
    for record in enabled:
        provides = getattr(record._plugin_cls, "provides_services", None) or {}
        for service_name in provides:
            provider_by_service[service_name] = record

    ordered: list[tuple[object, str]] = []
    visited: set[UUID] = {root_record.uid}
    visiting: set[UUID] = set()

    def visit_upstream(record: object, phase: str) -> None:
        uid = record.uid
        if uid in visited or uid in visiting:
            return
        cls = record._plugin_cls
        if cls is None or issubclass(cls, GameAdapterPlugin):
            return
        visiting.add(uid)
        for service_name in (*record.info.requires, *record.info.wants):
            provider = provider_by_service.get(service_name)
            if provider is not None:
                visit_upstream(provider, phase)
        visiting.remove(uid)
        visited.add(uid)
        ordered.append((record, phase))

    for service_name in (*root_record.info.requires, *root_record.info.wants):
        provider = provider_by_service.get(service_name)
        if provider is not None:
            visit_upstream(provider, "before")

    # 下游纯服务扩展插件（如 HSR 的 hsr_m7a / hsr_sra 依赖 hsr.adapter.v1.contract）在脚本插件后装配。
    provided_services = set(
        (getattr(root_record._plugin_cls, "provides_services", None) or {}).keys()
    )
    grown = bool(provided_services)
    while grown:
        grown = False
        for record in enabled:
            if record.uid in visited:
                continue
            cls = record._plugin_cls
            if (
                cls is None
                or not issubclass(cls, ExtensionPlugin)
                or issubclass(cls, (ScriptAdapterPlugin, GameAdapterPlugin))
            ):
                continue
            provides = getattr(cls, "provides_services", None) or {}
            if not provides:
                continue
            deps = (*record.info.requires, *record.info.wants)
            if not any(svc in provided_services for svc in deps):
                continue
            for service_name in deps:
                provider = provider_by_service.get(service_name)
                if provider is not None and provider.uid not in visited:
                    visit_upstream(provider, "after")
            if record.uid not in visited:
                visited.add(record.uid)
                ordered.append((record, "after"))
                provided_services.update(provides.keys())
                grown = True

    serialized: list[Frame] = []
    for record, phase in ordered:
        cls = record._plugin_cls
        assert cls is not None
        serialized.append(
            {
                "name": record.info.plugin_name,
                "module": f"{cls.__module__}:{cls.__name__}",
                "phase": phase,
                "config": sanitize_config_entry(record._config)
                if record._config is not None
                else None,
            }
        )
    return root_record.info.plugin_name, serialized


def project_worker_script(entry: "ScriptEntry") -> Frame:
    """Only declared typed script groups cross bootstrap; accounts require a lease."""
    from app.config import ConfigGroup

    values = object.__getattribute__(entry, "__dict__")
    excluded = _private_task_inputs(entry, masked=True)
    return {
        name: worker_fields(values[name], excluded=excluded.get(name, ()))
        for name in type(entry)._cfg_group_fields
        if excluded.get(name) is not True and isinstance(values.get(name), ConfigGroup)
    }


class RemoteL3Runner:
    def __init__(self, script: "TaskScriptItem", entry: "ScriptEntry"):
        self.script = script
        self.entry = entry
        self._script_token = entry._lock_x
        self.config = ConfigSession(self.dispatch)
        self._user_views: dict[str, str] = {}
        self._plan_views: dict[UUID, Frame] = {}
        self._game_views: dict[str, str] = {}
        self.stop = asyncio.Event()
        self.games = GameReservations()
        self._cleanup = AsyncExitStack()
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
                entry, snapshot, group, name, key
            ):
                continue
            plan = Config.PlanConfig.get(key)
            if plan is None:
                raise SessionUnsupported("引用的计划已删除")
            self._plan_views[key] = self.config.plan_view(plan)
            snapshots[str(key)] = _export_task_input(plan)
        return snapshots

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
        payload = _export_task_input(entry)
        try:
            plans = await self._referenced_plans(entry, payload)
        except SessionUnsupported as error:
            return await self._failed_user_resource(uid, error)
        view = self.config.attach(
            entry,
            current=lambda: (
                self.entry.users.get(entry.uid) is entry and uid in self._held
            ),
            token=self._held[uid][1].token,
            projection=payload,
        )
        self._user_views[uid] = view["lease"]
        return {
            "view": view,
            "plan_views": {key: self._plan_views[UUID(key)] for key in plans},
            "plans": plans,
            "snapshot": payload,
            "report_policy": report_view.task_policy(entry),
            "statistics": bool(Notify.user_statistic_targets(entry)),
        }

    def _bind_game(self, owner: str, payload: Frame | None) -> None:
        if payload is None:
            return
        from app.core import Config

        game = Config.GameConfig[payload["uid"]]
        view = self.config.attach(
            game,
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
            failure = await self._failed_user_resource(uid, error)
            # 快照可能仍挂在分身；只允许它收尾，不再授权历史、通知或设备。
            self._failed_game_leases.add(uid)
            return failure
        self._game_leases.add(uid)
        self._bind_game(uid, game)
        if game is not None:
            lease = self.config.leases[self._user_views[uid]]
            lease.device = UUID(game["uid"]), UUID(game["device_id"])
        return {"game": game}

    async def _release_user_game(self, uid: str) -> None:
        if (user := self._user_views.get(uid)) and user in self.config.leases:
            self.config.leases[user].device = None
        if (key := self._game_views.pop(uid, None)) and key in self.config.leases:
            await self.config.detach(key)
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
                if decl.execution_session_used_slots is None:
                    raise SessionUnsupported("专项未声明共享槽查询")
                return sorted(decl.execution_session_used_slots(self.entry, selected))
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
                self._failed_game_leases.remove(uid)
            elif uid not in self._held:
                raise SessionUnavailable("账号租约已失效")
            else:
                await self._release(uid)
            return None
        if method == "maintenance":
            from app.core import Config, GameMaintenance

            window = await GameMaintenance.get_active(data["game"], proxy=Config.proxy)
            return (
                [window.start.isoformat(), window.end.isoformat()] if window else None
            )
        if method in {"user_history", "record_history"}:
            from app.core import History
            from app.core.history import HistorySaveError
            from app.models.schema import HistoryWrite

            uid = data["uid"]
            if uid not in self._held:
                raise SessionUnavailable("账号租约已失效")
            user = self.script.users[uid]
            records = (
                [data["record"]] if method == "record_history" else data["records"]
            )
            for raw in records:
                record = HistoryWrite.model_validate(
                    {
                        **raw,
                        "username": user.info.name,
                        "script_name": self.script.info.name,
                        # 子会话不能指示主进程移动本地文件或采集主桌面回放。
                        "attachments": [],
                    }
                )
                try:
                    saved = await History.record(record)
                except HistorySaveError as error:
                    if method != "record_history":
                        raise
                    # 文件路径和系统异常文本只留在宿主。
                    return {
                        "save_error": {
                            "record_id": str(error.record_id)
                            if error.record_id
                            else None,
                            "record_saved": error.record_saved,
                            "errors": [
                                {
                                    "stage": issue.stage,
                                    "error_type": issue.error_type,
                                    "recovered": issue.recovered,
                                    "message": "宿主历史存储异常",
                                }
                                for issue in error.errors
                            ],
                        }
                    }
                if method == "record_history":
                    return saved.model_dump(mode="json")
            return None
        if method == "local_notice":
            from app.core import Notify
            from app.models.notification import LocalNotice

            await Notify.send_notice(LocalNotice(**data["notice"]))
            return None
        if method in {"statistics", "notify", "proxy_result"}:
            from app.core import Notify
            from app.models.notification import resolve_content
            from app.models.notification.report import TaskResultReport

            from .rpc_bridge import unpack_payload

            task = self.script.task_info
            if task is None:
                raise SessionUnavailable("托管已脱离任务树")

            def held_account(user_id: str) -> "UserEntry":
                for entry, _ in self._held.values():
                    if str(entry.uid) == user_id:
                        return entry
                raise SessionUnavailable("账号租约已失效")

            if method == "statistics":
                result = await Notify.push_statistics_report(
                    payload=unpack_payload(data["payload"]),
                    user_config=held_account(data["user_id"])
                    if data["user_id"]
                    else None,
                    task_info=task,
                    compact_summary=data["compact_summary"],
                )
            elif method == "notify":
                operation = data.get("operation")
                if operation is not None:
                    payload = unpack_payload(data["payload"])
                    attempts = data["attempts"]
                    retry_delay = data["retry_delay"]
                    if operation == "global":
                        result = await Notify.send_global(
                            payload,
                            include_system=data["include_system"],
                            empty_policy=data["empty_policy"],
                            system_timeout_seconds=data["system_timeout_seconds"],
                            attempts=attempts,
                            retry_delay=retry_delay,
                        )
                    elif operation == "user":
                        result = await Notify.send_user(
                            payload,
                            held_account(data["uid"]),
                            attempts=attempts,
                            retry_delay=retry_delay,
                        )
                    elif operation == "statistics":
                        result = await Notify.send_statistics(
                            payload,
                            held_account(data["uid"])
                            if data["uid"] is not None
                            else None,
                            global_empty_policy=data["global_empty_policy"],
                            compact_summary=data["compact_summary"],
                            attempts=attempts,
                            retry_delay=retry_delay,
                        )
                    else:
                        raise SessionUnavailable("未授权的通知操作")
                    return asdict(result)
                targets = []
                for target in data["targets"]:
                    if target["scope"] == "global":
                        targets.append(
                            Notify.global_target(
                                empty_policy=target.get("empty_policy", "send"),
                                include_system=target.get("include_system", False),
                                system_timeout_seconds=target.get(
                                    "system_timeout_seconds"
                                ),
                            )
                        )
                    elif target["scope"] == "failure":
                        targets.extend(Notify.failure_targets())
                    elif target["scope"] == "user_statistic":
                        targets.extend(
                            Notify.user_statistic_targets(held_account(target["uid"]))
                        )
                    elif target["scope"] == "user":
                        targets.append(Notify.user_target(held_account(target["uid"])))
                    else:
                        raise SessionUnavailable("未授权的通知目标")
                if not targets:
                    from app.models.notification.channel import DispatchResult

                    return asdict(DispatchResult())
                result = await Notify.dispatch_task_notification(
                    unpack_payload(data["payload"]), targets, task_info=task
                )
            else:
                result = await Notify.push_proxy_result(
                    title=data["title"],
                    report=TaskResultReport.from_message(data["report"]),
                    task_info=task,
                    images=resolve_content(unpack_payload(data["images"]).images),
                    include_system=data["include_system"],
                )
            return asdict(result)
        raise SessionUnavailable("未授权的宿主调用")

    async def drive(self, process: WorkerHandle, request: Frame) -> None:
        reader, writer = process.stdout, process.stdin
        assert reader is not None and writer is not None

        sending = asyncio.Lock()

        async def send(message: Frame) -> None:
            async with sending:
                for packet in packets(message):
                    writer.write(packet)
                    await writer.drain()

        async def controls() -> None:
            await self.stop.wait()
            await send({"type": "stop_requested"})

        token = secrets.token_hex(32)
        await send({"type": "hello", "version": VERSION, "token": token})
        async with asyncio.timeout(20):
            hello = await receive(reader)
        # Windows venv 启动器会派生实际解释器，核对直接父子关系。
        pid = hello.pop("pid")
        try:
            if hello != {"type": "ready", "version": VERSION, "token": token} or (
                pid != process.pid
                and (os.name != "nt" or psutil.Process(pid).ppid() != process.pid)
            ):
                raise SessionUnavailable("子进程身份或协议版本不符")
        except psutil.Error as exc:
            raise SessionUnavailable("子进程身份或协议版本不符") from exc
        self.config.send = send
        await send(request)
        control = asyncio.create_task(controls())
        ordinary = asyncio.Lock()
        pending: set[asyncio.Task] = set()
        failure = asyncio.get_running_loop().create_future()

        async def handle(message: Frame) -> None:
            from app.utils.common.fluxdown_cli import FluxdownCancelUnconfirmed

            if message["type"] == "close_owner":
                await self.config.dispatch("cfg.close_owner", message)
                return
            if message["type"] != "call":
                async with ordinary:
                    await mirror.apply(self.script, message)
                return
            method = message["method"]
            reply = {"type": "reply", "id": message["id"]}
            try:
                if method.startswith("cfg."):
                    reply["value"] = await self.dispatch(method, message["data"])
                else:
                    async with ordinary:
                        reply["value"] = await self.dispatch(method, message["data"])
            except FluxdownCancelUnconfirmed:
                raise
            except Exception:
                reply["error"] = "主进程处理执行器请求失败"
            await send(reply)

        def completed(task: asyncio.Task) -> None:
            pending.discard(task)
            if (
                not task.cancelled()
                and (error := task.exception()) is not None
                and not failure.done()
            ):
                failure.set_result(error)

        async def changes() -> None:
            from app.config import config_manager

            loop = asyncio.get_running_loop()
            ready = asyncio.Event()
            dirty: set[UUID] = set()

            def mark(sources: frozenset[UUID]) -> None:
                dirty.update(sources)
                ready.set()

            def changed(sources: frozenset[UUID]) -> None:
                loop.call_soon_threadsafe(mark, sources)

            with config_manager.observe_changes(changed):
                while True:
                    await ready.wait()
                    ready.clear()
                    views = [
                        state
                        for lease in self.config.leases.values()
                        if lease.root.uid in dirty
                        and lease.current()
                        and (state := lease.snapshot()) is not None
                    ]
                    dirty.clear()
                    if views:
                        await send({"type": "cfg.changed", "views": views})

        probe_id = 0
        progress = asyncio.Event()

        async def heartbeat() -> None:
            nonlocal probe_id
            while True:
                await asyncio.sleep(10)
                probe_id += 1
                progress.clear()
                owner = self.config.watch_progress(progress)
                await send({"type": "ping", "id": probe_id, "business": owner})
                async with asyncio.timeout(10):
                    await progress.wait()

        updates = asyncio.create_task(changes())
        pulses = asyncio.create_task(heartbeat())
        updates.add_done_callback(completed)
        pulses.add_done_callback(completed)
        try:
            while True:
                reading = asyncio.create_task(receive(reader))
                try:
                    done, _ = await asyncio.wait(
                        [reading, failure], return_when=asyncio.FIRST_COMPLETED
                    )
                    if failure in done:
                        raise failure.result()
                    message = reading.result()
                finally:
                    if not reading.done():
                        reading.cancel()
                        await asyncio.gather(reading, return_exceptions=True)
                match message["type"]:
                    case "pong":
                        # 请求推进可能早于心跳应答，迟到的应答不能确认下一轮。
                        if message["id"] == probe_id:
                            progress.set()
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
                    case "terminal":
                        if pending:
                            await asyncio.gather(*pending)
                        if failure.done():
                            raise failure.result()
                        check_terminal(message)
                        return
                    case _:
                        # 镜像、普通服务互相保序。配置事务的后续帧始终可达其持有者。
                        job = asyncio.create_task(handle(message))
                        pending.add(job)
                        job.add_done_callback(completed)
        finally:
            tasks = (control, updates, pulses, *pending)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self.config.close()
            self._user_views.clear()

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
        from app.core.background_tasks import wait_until_settled
        from app.utils.common.log_flow.contracts import PluginSourceRoot
        from app.utils.common.log_flow.runtime_env import capture_catalog
        from app.utils.common.log_flow.session import LogFlowSession, SessionOpenError

        config_snapshot = project_worker_script(self.entry)
        plans = await self._referenced_plans(self.entry, config_snapshot)
        plugin_name, service_plugins = collect_service_plugins(self.entry)
        used_plugins = [
            name
            for name in (plugin_name, *(item["name"] for item in service_plugins))
            if name
        ]
        game_modules = collect_worker_game_modules(self.entry, self.script, game)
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
        request: Frame = {
            "plugin_imports": catalog.model_dump(mode="json") if catalog else None,
            "game": game,
            "global_statistics": report_view.global_statistics_enabled(Config.setting),
            "type": "run",
            "plans": plans,
            "module": module,
            "plugin_name": plugin_name,
            "service_plugins": service_plugins,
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
        from app.config import ConfigEntry

        self._bind_game("script", game)
        request["config_session"] = self.config.epoch
        if used_plugins:
            from app.core import Plugin

            for record in Plugin.list_plugins():
                name = record.info.plugin_name
                plugin_config = record._config
                if name not in used_plugins or not isinstance(
                    plugin_config, ConfigEntry
                ):
                    continue
                payload = sanitize_config_entry(plugin_config)

                def current_plugin(r=record, cfg=plugin_config) -> bool:
                    return r._config is cfg

                request.setdefault("plugin_configs", {})[name] = {
                    "snapshot": payload,
                    "view": self.config.attach(
                        plugin_config,
                        current=current_plugin,
                        shared=True,
                        allowed=payload,
                    ),
                }
        request["script_view"] = self.config.attach(
            self.entry,
            token=self._script_token,
            projection=config_snapshot,
            current=lambda: (
                self._script_token is not None
                and Config.ScriptConfig.get(self.script.info.script_id) is self.entry
            ),
        )
        request["plan_views"] = {key: self._plan_views[UUID(key)] for key in plans}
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
                shared=True,
            )
        # 从快照到取得读租约之间没有 await。远端可能随时再派生分析进程。
        try:
            reader = LogFlowSession.acquire_environment_reader()
        except SessionOpenError as exc:
            raise SessionUnavailable("插件环境正在变更，暂时无法启动执行器") from exc
        try:
            process = await lease.spawn_worker(spec)
        except BaseException:
            reader.release()
            raise

        async def close_worker() -> None:
            try:
                try:
                    if process.stdin:
                        process.stdin.close()
                    async with asyncio.timeout(5):
                        await process.wait()
                except Exception:
                    await self._force_stop_worker(process)
            except BaseException:
                # 管道和账号授权随本轮结束，设备互斥必须持续到进程树退出。
                # 只保留票据与进程，不让延迟回调持有整个任务树。
                devices = self.games.detach(reader.retry)
                self._game_leases.clear()

                async def release_devices() -> None:
                    await wait_until_settled(asyncio.create_task(devices.aclose()))

                reader.defer(
                    lambda: RemoteL3Runner._force_stop_worker(process),
                    after_exit=release_devices,
                )
                raise
            else:
                reader.release()

        try:
            if process.session != lease.session:
                raise SessionUnavailable("执行器登录代次不符")
            await self._drive_worker(process, request)
        finally:
            # 重复取消也要等到有界回收结束，或将读租约交给环境变更前的复查。
            await wait_until_settled(asyncio.create_task(close_worker()))

    async def _drive_worker(self, process: WorkerHandle, request: Frame) -> None:
        task = asyncio.create_task(self.drive(process, request))
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            self.stop.set()
            async with asyncio.timeout(15):
                await task
            raise

    @staticmethod
    async def _force_stop_worker(process: WorkerHandle) -> None:
        async with asyncio.timeout(5):
            await process.terminate()
            await process.wait()
