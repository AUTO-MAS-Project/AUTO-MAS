"""L2 驱动器。测试用本机进程通过父子专用管道通信，不开放网络监听。"""

import asyncio
import os
import secrets
import sys
from contextlib import AsyncExitStack
from dataclasses import asdict
from typing import TYPE_CHECKING
from uuid import UUID

import psutil

from . import mirror
from .errors import SessionUnavailable, SessionUnsupported
from .games import GameReservations
from .manager import SessionLease
from .protocol import VERSION, Frame, check_terminal, encode, receive
from .provider import WorkerHandle
from .types import WorkerLaunchSpec

if TYPE_CHECKING:
    from app.config import LockTicket
    from app.models.config import ScriptEntry, UserEntry
    from app.models.task import TaskScriptItem


def _strip_notification_settings(payload: Frame) -> None:
    # 仅保留专项同步判断是否生成报告所需的开关，不传渠道地址或密钥。
    for group in ("notify", "Notify", "custom_webhooks"):
        settings = payload.pop(group, None)
        if group == "Notify" and isinstance(settings, dict):
            payload[group] = {
                key: settings[key]
                for key in (
                    "Enabled",
                    "IfSendStatistic",
                    "IfSendDropStatistics",
                    "IfSendInventory",
                    "PushLogMode",
                )
                if key in settings
            }


class RemoteL3Runner:
    def __init__(self, script: "TaskScriptItem", entry: "ScriptEntry"):
        self.script = script
        self.entry = entry
        self._script_token = entry._lock_x
        self.stop = asyncio.Event()
        self.games = GameReservations()
        self._cleanup = AsyncExitStack()
        self._plans: dict[UUID, Frame] = {}
        self._downloads: set[str] = set()
        self._held: dict[str, tuple[UserEntry, LockTicket]] = {}

    async def _referenced_plans(self, entry: "ScriptEntry | UserEntry") -> Frame:
        from app.core import Config

        snapshots = {}
        for (group, name), ref in type(entry)._cfg_ref_specs.items():
            if ref.target != "PlanConfig":
                continue
            key = getattr(getattr(entry, group), name)
            if not isinstance(key, UUID):
                continue
            if key in self._plans:
                snapshots[str(key)] = self._plans[key]
                continue
            plan = Config.PlanConfig.get(key)
            if plan is None:
                raise SessionUnsupported("引用的计划已删除")
            ticket = await plan.lock_s()
            self._cleanup.push_async_callback(plan.unlock, ticket)
            snapshots[str(key)] = self._plans[key] = plan.model_dump(
                mode="json", context={"audience": "export"}
            )
        return snapshots

    async def _release(self, uid: str) -> None:
        entry, ticket = self._held[uid]
        try:
            await self.games.release(uid)
        finally:
            await entry.unlock(ticket)
            del self._held[uid]

    async def _try_user(self, uid: str) -> Frame | str | None:
        if uid in self._held:
            raise SessionUnavailable("账号已持锁")
        user = self.script.users[uid]
        entry = self.entry.users.get(user.info.user_id)
        if entry is None or (user._config_ref and user._config_ref() is not entry):
            return None
        ticket = await entry.try_lock_x(cascade=True)
        if ticket is None:
            return "busy"
        self._held[uid] = entry, ticket
        if self.entry.users.get(user.info.user_id) is not entry:
            await self._release(uid)
            return None
        payload = entry.model_dump(mode="json", context={"audience": "export"})
        _strip_notification_settings(payload)
        from app.core import Notify
        from app.plugin.base.game import DeviceSubscribeError

        try:
            plans = await self._referenced_plans(entry)
            game = await self.games.reserve(
                uid, entry, subscriber=self.script.root.uid, usage=user.info.name
            )
        except (SessionUnsupported, DeviceSubscribeError) as error:
            await self._release(uid)
            return {"unsupported": str(error)}
        return {
            "game": game,
            "plans": plans,
            "snapshot": payload,
            "statistics": bool(Notify.user_statistic_targets(entry)),
        }

    async def _release_download(self, key: str) -> None:
        from app.core import Downloads
        from app.utils.common.fluxdown_cli import FluxdownCancelUnconfirmed

        if not await Downloads.release(key, owner=f"worker:{self.script.uid}"):
            raise FluxdownCancelUnconfirmed("执行器下载未确认停写")

    async def dispatch(self, method: str, data: Frame) -> object:
        if method == "download":
            from app.core import Downloads
            from app.models.schema import DownloadRequest
            from app.utils.common.fluxdown_cli import FluxdownCancelUnconfirmed

            request = DownloadRequest.model_validate(data["request"])
            key = request.cache_key
            if data["start"]:
                if not Downloads.request(request, owner=f"worker:{self.script.uid}"):
                    raise SessionUnavailable("下载资源忙")
                if key not in self._downloads:
                    self._downloads.add(key)
                    self._cleanup.push_async_callback(self._release_download, key)
            if key not in self._downloads:
                raise SessionUnavailable("执行器未登记该下载")
            snapshot = Downloads.query(request)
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
                    row = await self._try_user(key)
                    if row == "busy":
                        return "busy"
                    if key in self._held:
                        partial.push_async_callback(self._release, key)
                    rows[key] = row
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
            return await self._try_user(data["uid"])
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
            await apply_patch(self.entry, data["patch"])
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
            await apply_patch(entry, data["patch"])
            return None
        if method == "release_user":
            await self._release(data["uid"])
            return None
        if method == "maintenance":
            from app.core import Config, GameMaintenance

            window = await GameMaintenance.get_active(data["game"], proxy=Config.proxy)
            return (
                [window.start.isoformat(), window.end.isoformat()] if window else None
            )
        if method == "user_history":
            from app.core import History
            from app.models.schema import HistoryWrite

            uid = data["uid"]
            if uid not in self._held:
                raise SessionUnavailable("账号租约已失效")
            user = self.script.users[uid]
            for raw in data["records"]:
                record = HistoryWrite.model_validate(
                    {
                        **raw,
                        "username": user.info.name,
                        "script_name": self.script.info.name,
                        # 子会话不能指示主进程移动本地文件或采集主桌面回放。
                        "attachments": [],
                    }
                )
                await History.record(record)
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
                targets = []
                for target in data["targets"]:
                    if target["scope"] == "global":
                        targets.append(
                            Notify.global_target(
                                empty_policy=target.get("empty_policy", "send"),
                                include_system=target.get("include_system", False),
                            )
                        )
                    elif target["scope"] == "user":
                        targets.append(Notify.user_target(held_account(target["uid"])))
                    else:
                        raise SessionUnavailable("未授权的通知目标")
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

        async def send(message: Frame) -> None:
            writer.write(encode(message))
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
        if hello != {"type": "ready", "version": VERSION, "token": token} or (
            pid != process.pid
            and (os.name != "nt" or psutil.Process(pid).ppid() != process.pid)
        ):
            raise SessionUnavailable("子进程身份或协议版本不符")
        await send(request)
        control = asyncio.create_task(controls())
        try:
            while True:
                # 超时探测不能中断半帧读取，否则剩余正文会被误作下一帧长度。
                reading = asyncio.create_task(receive(reader))
                try:
                    done, _ = await asyncio.wait([reading], timeout=10)
                    if not done:
                        await send({"type": "ping"})
                    async with asyncio.timeout(10):
                        message = await reading
                finally:
                    if not reading.done():
                        reading.cancel()
                        await asyncio.gather(reading, return_exceptions=True)
                match message["type"]:
                    case "pong":
                        continue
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
                        await send(reply)
                    case "terminal":
                        check_terminal(message)
                        return
                    case _:
                        await mirror.apply(self.script, message)
        finally:
            control.cancel()
            await asyncio.gather(control, return_exceptions=True)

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

    async def _run_worker(
        self,
        lease: SessionLease,
        module: str,
        spec: WorkerLaunchSpec,
        game: Frame | None,
    ) -> None:
        from app.core import Config

        request: Frame = {
            "game": game,
            "global_statistics": Config.setting.Notify.IfSendStatistic,
            "type": "run",
            "plans": await self._referenced_plans(self.entry),
            "module": module,
            # 任务计划程序启动的解释器不会继承宿主挂载的 SDK 与插件库。
            "import_roots": [os.path.abspath(path) for path in sys.path if path],
            "tree": mirror.snapshot(self.script),
            "paths": {
                name: str(getattr(spec, name))
                for name in ("source_root", "work_path", "data_path", "cwd")
            },
            "config": self.entry.model_dump(
                mode="json", context={"audience": "export"}
            ),
        }
        request["config"].pop("users", None)
        _strip_notification_settings(request["config"])
        process = await lease.spawn_worker(spec)
        if process.session != lease.session:
            process.stdin.close()
            await process.terminate()
            await process.wait()
            raise SessionUnavailable("执行器登录代次不符")
        task = asyncio.create_task(self.drive(process, request))
        try:
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                self.stop.set()
                async with asyncio.timeout(15):
                    await task
                raise
        finally:
            if process.stdin:
                process.stdin.close()
            try:
                async with asyncio.timeout(5):
                    await process.wait()
            except TimeoutError:
                await process.terminate()
                await process.wait()
            except asyncio.CancelledError:
                cleanup = asyncio.create_task(self._force_stop_worker(process))
                while not cleanup.done():
                    try:
                        await asyncio.shield(cleanup)
                    except asyncio.CancelledError:
                        pass
                raise

    @staticmethod
    async def _force_stop_worker(process: WorkerHandle) -> None:
        await process.terminate()
        await process.wait()
