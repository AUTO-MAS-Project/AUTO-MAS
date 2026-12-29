"""子进程的宿主调用。读取循环独立于业务，停止信号不会排在 RPC 回执之后。"""

from __future__ import annotations

import asyncio
from base64 import b64decode, b64encode
from collections.abc import AsyncIterator, Callable, Sequence
from concurrent.futures import Future
from contextlib import AsyncExitStack, ExitStack, asynccontextmanager
from dataclasses import asdict, replace
from itertools import count
from threading import Thread
from typing import TYPE_CHECKING, Any
from uuid import UUID

if TYPE_CHECKING:
    from app.models.config import ScriptEntry, UserEntry
    from app.models.game_maintenance import MaintenanceWindow
    from app.models.notification import LocalNotice, NotificationImage, NotifyPayload
    from app.models.notification.channel import (
        DispatchResult,
        EmptyPolicy,
        NotificationSourceConfig,
        UserNotificationConfig,
    )
    from app.models.notification.report import TaskResultReport
    from app.models.schema import (
        DownloadRequest,
        DownloadSnapshot,
        HistoryRecord,
        HistoryWrite,
    )
    from app.models.task import TaskItem, TaskScriptItem, TaskUserItem

from .errors import SessionUnavailable, SessionUnsupported
from .protocol import TRANSACTION_SERVICES, Frame, Reader, Writer, packets, receive


class Bridge:
    def __init__(self, reader: Reader, writer: Writer):
        self.reader = reader
        self.writer = writer
        self.stop = asyncio.Event()
        self.disconnected = False
        self.statistics: set[str] = set()
        self.on_change: Callable[[list[Frame]], None] | None = None
        self._pending: dict[int, asyncio.Future] = {}
        self._config_ids: set[int] = set()
        self._io: asyncio.AbstractEventLoop | None = None
        self._business: asyncio.AbstractEventLoop | None = None
        self._owner_loops: dict[str, asyncio.AbstractEventLoop] = {}
        self._ids = count(1)
        self.outbox: asyncio.Queue[bytes] = asyncio.Queue()

    def disconnect(self) -> None:
        self.disconnected = True
        self._signal_stop()
        for uid, pending in self._pending.items():
            if not pending.done():
                if uid in self._config_ids:
                    pending.set_exception(
                        SessionUnavailable("宿主已断开连接，配置操作结果未知")
                    )
                else:
                    pending.cancel()

    def emit(self, message: Frame) -> None:
        if self.disconnected:
            return
        batch = packets(message)

        def enqueue() -> None:
            for packet in batch:
                self.outbox.put_nowait(packet)

        if self._io is None:
            enqueue()
        else:
            self._io.call_soon_threadsafe(enqueue)

    def _signal_stop(self) -> None:
        if (business := self._business) is not None:
            business.call_soon_threadsafe(self.stop.set)
        else:
            self.stop.set()

    async def pump(self, run: Callable) -> None:
        """流始终留在建立连接的事件循环。业务在另一线程运行，允许同步 RPC。"""
        self._io = asyncio.get_running_loop()

        async def business() -> None:
            self._business = asyncio.get_running_loop()
            if self.disconnected:
                self.stop.set()
            try:
                await run()
            finally:
                self._business = None

        reader = asyncio.create_task(self.read())
        writer = asyncio.create_task(self.write())
        # 插件首次导入与业务循环在同一专用线程串行运行，不占用默认线程池。
        finished: Future[None] = Future()

        def run_business() -> None:
            try:
                asyncio.run(business())
            except BaseException as exc:
                finished.set_exception(exc)
            else:
                finished.set_result(None)

        thread = Thread(target=run_business, name="MAS-Worker")
        thread.start()
        job = asyncio.wrap_future(finished)
        try:
            done, _ = await asyncio.wait(
                [reader, writer, job], return_when=asyncio.FIRST_COMPLETED
            )
            if job in done:
                job.result()
                drain = asyncio.create_task(self.outbox.join())
                try:
                    await asyncio.wait(
                        [drain, writer], return_when=asyncio.FIRST_COMPLETED
                    )
                finally:
                    drain.cancel()
        finally:
            self.disconnect()
            reader.cancel()
            writer.cancel()
            await asyncio.gather(reader, writer, job, return_exceptions=True)
            thread.join()

    def close_owner(self, epoch: str, owner: str) -> None:
        self._owner_loops.pop(owner, None)
        if not self.disconnected:
            self.emit({"type": "close_owner", "epoch": epoch, "owner": owner})

    def call_sync(self, method: str, data: Frame) -> Any:
        if self._io is None or self.disconnected:
            raise SessionUnavailable("宿主已断开连接")
        if method == "cfg.begin" and not data["thread"]:
            self._owner_loops[data["owner"]] = asyncio.get_running_loop()
        return asyncio.run_coroutine_threadsafe(
            self._call(method, data), self._io
        ).result()

    async def write(self) -> None:
        while True:
            data = await self.outbox.get()
            self.writer.write(data)
            await self.writer.drain()
            self.outbox.task_done()

    async def read(self) -> None:
        while True:
            msg = await receive(self.reader)
            match msg["type"]:
                case "stop_requested":
                    self._signal_stop()
                case "ping":
                    # 专项也可以在独立事件循环中提交。只有正在续传的执行者能回应业务探测。
                    owner = msg.get("business")
                    loop = (
                        self._owner_loops.get(owner, self._business) if owner else None
                    )
                    if loop is None:
                        self.emit({"type": "pong"})
                    else:
                        loop.call_soon_threadsafe(self.emit, {"type": "pong"})
                case "cfg.changed":
                    if (
                        self.on_change is not None
                        and (business := self._business) is not None
                    ):
                        business.call_soon_threadsafe(self.on_change, msg["views"])
                case "reply":
                    future = self._pending.get(msg["id"])
                    if future is not None and not future.done():
                        if "error" in msg:
                            future.set_exception(SessionUnavailable(msg["error"]))
                        else:
                            future.set_result(msg.get("value"))
                case _:
                    raise SessionUnavailable("未知宿主消息")

    async def send(self, id: str, type: str, data: Any = None) -> bool:
        from app.core.ws import protocol

        if type != protocol.TASK_NOTICE:
            raise SessionUnsupported("未授权的执行器消息")
        await self.call("notice", notice=data.model_dump(mode="json"))
        return True

    async def call(self, method: str, **data: object) -> Any:
        if method in TRANSACTION_SERVICES:
            from .config_client import ConfigClient

            client = ConfigClient.current()
            if client is not None and client.in_transaction():
                return await client.service(method, data)
        if self.disconnected:
            raise SessionUnavailable("宿主已断开连接")
        if method.startswith("cfg.") and isinstance(owner := data.get("owner"), str):
            self._owner_loops[owner] = asyncio.get_running_loop()
        if self._io is None or self._io is asyncio.get_running_loop():
            return await self._call(method, data)
        future = asyncio.run_coroutine_threadsafe(self._call(method, data), self._io)
        return await asyncio.wrap_future(future)

    async def _call(self, method: str, data: Frame) -> Any:
        if self.disconnected:
            raise SessionUnavailable("宿主已断开连接")
        uid = next(self._ids)
        future = self._pending[uid] = asyncio.get_running_loop().create_future()
        try:
            self.emit({"type": "call", "id": uid, "method": method, "data": data})
            if method.startswith("cfg."):
                self._config_ids.add(uid)
                if method not in {"cfg.status", "cfg.cancel"}:
                    done, _ = await asyncio.wait([future], timeout=15)
                    if not done:
                        # 仅查询原回执。宿主仍在执行时，查询和原请求共享同一结果。
                        return await self._call(
                            "cfg.status",
                            {k: data[k] for k in ("owner", "seq", "epoch")},
                        )
            return await future
        finally:
            self._config_ids.discard(uid)
            self._pending.pop(uid, None)


def pack_payload(payload: NotifyPayload) -> Frame:
    from app.models.notification import resolve_content

    # 延迟生成器留在执行器，通道中只传最终内容。
    content = asdict(
        replace(
            payload,
            markdown=resolve_content(payload.markdown),
            html=resolve_content(payload.html),
            images=resolve_content(payload.images),
        )
    )
    for image in content["images"]:
        if image["data"] is not None:
            image["data"] = b64encode(image["data"]).decode("ascii")
    return content


def unpack_payload(content: Frame) -> NotifyPayload:
    from app.models.notification import (
        NotificationImage,
        NotificationSummary,
        NotifyPayload,
    )

    images = []
    for image in content["images"]:
        data = image["data"]
        images.append(
            NotificationImage(
                **{
                    **image,
                    "data": b64decode(data, validate=True)
                    if data is not None
                    else None,
                }
            )
        )
    summary = content["summary"]
    return NotifyPayload(
        **{
            **content,
            "images": tuple(images),
            "summary": NotificationSummary(**summary) if summary else None,
        }
    )


class Notifications:
    def __init__(self, bridge: Bridge, global_statistics: bool):
        self.bridge = bridge
        self.global_statistics = global_statistics

    def global_target(self, **options: object) -> Frame:
        return {"scope": "global", **options}

    def user_target(self, user_config: UserEntry) -> Frame:
        return {"scope": "user", "uid": str(user_config.uid)}

    def failure_targets(self) -> list[Frame]:
        from app.core import Config

        if Config.setting.Notify.SendTaskResultTime == "不推送":
            return []
        return [{"scope": "failure"}]

    def user_statistic_targets(self, user_config: UserEntry | None) -> list[Frame]:
        if user_config is None or str(user_config.uid) not in self.bridge.statistics:
            return []
        return [{"scope": "user_statistic", "uid": str(user_config.uid)}]

    def statistic_targets(
        self,
        user_config: UserEntry | None,
        *,
        global_empty_policy: str = "send",
        compact_summary: bool = False,
    ) -> list[Frame]:
        targets = (
            [self.global_target(empty_policy=global_empty_policy)]
            if self.global_statistics
            else []
        )
        targets.extend(self.user_statistic_targets(user_config))
        return targets

    async def send_notice(self, notice: LocalNotice) -> None:
        await self.bridge.call("local_notice", notice=asdict(notice))

    async def _deliver(self, method: str, **data: object) -> DispatchResult:
        from app.models.notification.channel import DeliveryFailure, DispatchResult

        result = await self.bridge.call(method, **data)
        return DispatchResult(
            attempted=result["attempted"],
            queued=result["queued"],
            succeeded=tuple(result["succeeded"]),
            failed=tuple(result["failed"]),
            succeeded_ids=tuple(result["succeeded_ids"]),
            failures=tuple(
                DeliveryFailure(**failure) for failure in result["failures"]
            ),
        )

    async def send_global(
        self,
        payload: NotifyPayload,
        *,
        include_system: bool = False,
        empty_policy: EmptyPolicy = "send",
        system_timeout_seconds: int | None = None,
        attempts: int = 1,
        retry_delay: float = 0,
    ) -> DispatchResult:
        return await self._deliver(
            "notify",
            operation="global",
            payload=pack_payload(payload),
            include_system=include_system,
            empty_policy=empty_policy,
            system_timeout_seconds=system_timeout_seconds,
            attempts=attempts,
            retry_delay=retry_delay,
        )

    @staticmethod
    def _account_uid(
        user_config: NotificationSourceConfig | UserNotificationConfig | UserEntry,
    ) -> str:
        from app.models.config import UserEntry

        if not isinstance(user_config, UserEntry):
            raise SessionUnavailable("分身通知只接受执行租约中的账号配置")
        return str(user_config.uid)

    async def send_user(
        self,
        payload: NotifyPayload,
        user_config: NotificationSourceConfig | UserEntry,
        *,
        attempts: int = 1,
        retry_delay: float = 0,
    ) -> DispatchResult:
        return await self._deliver(
            "notify",
            operation="user",
            payload=pack_payload(payload),
            uid=self._account_uid(user_config),
            attempts=attempts,
            retry_delay=retry_delay,
        )

    async def send_statistics(
        self,
        payload: NotifyPayload,
        user_config: UserNotificationConfig | UserEntry | None,
        *,
        global_empty_policy: EmptyPolicy = "send",
        compact_summary: bool = False,
        attempts: int = 1,
        retry_delay: float = 0,
    ) -> DispatchResult:
        return await self._deliver(
            "notify",
            operation="statistics",
            payload=pack_payload(payload),
            uid=self._account_uid(user_config) if user_config is not None else None,
            global_empty_policy=global_empty_policy,
            compact_summary=compact_summary,
            attempts=attempts,
            retry_delay=retry_delay,
        )

    async def dispatch_task_notification(
        self,
        payload: NotifyPayload,
        targets: list[Frame],
        *,
        task_info: TaskItem | None = None,
    ) -> DispatchResult:
        return await self._deliver(
            "notify", payload=pack_payload(payload), targets=targets
        )

    async def push_statistics_report(
        self,
        *,
        payload: NotifyPayload,
        user_config: UserEntry | None,
        task_info: TaskItem,
        compact_summary: bool = False,
    ) -> DispatchResult:
        if not self.statistic_targets(user_config):
            from app.models.notification.channel import DispatchResult

            return DispatchResult()
        return await self._deliver(
            "statistics",
            user_id=str(user_config.uid) if user_config else None,
            payload=pack_payload(payload),
            compact_summary=compact_summary,
        )

    async def push_proxy_result(
        self,
        *,
        title: str,
        report: TaskResultReport,
        task_info: TaskItem | None = None,
        images: Sequence[NotificationImage] = (),
        include_system: bool = True,
        on_accepted: Callable[[], None] | None = None,
    ) -> DispatchResult:
        from app.models.notification import NotifyPayload

        result = await self._deliver(
            "proxy_result",
            title=title,
            report=report.template_context(),
            images=pack_payload(
                NotifyPayload(title=title, text="", images=tuple(images))
            ),
            include_system=include_system,
        )
        if on_accepted:
            on_accepted()
        return result


async def mount_plans(
    snapshots: Frame, plan_type: type | None, *, views: Frame | None = None, client=None
) -> None:
    if not snapshots:
        return
    from app.core import Config

    if plan_type is None:
        raise SessionUnsupported("插件未声明引用的计划类型")
    from app.config.core.collection import CollectionOrderItem

    for uid, payload in snapshots.items():
        if client is not None and (view := (views or {}).get(uid)) is not None:
            if view["lease"] not in client.roots:
                plan = client.mount(
                    cls=plan_type, view=view, snapshot=payload, parent=Config.PlanConfig
                )
                Config.PlanConfig.data[plan.uid] = plan
                Config.PlanConfig.order.append(
                    CollectionOrderItem(uid=plan.uid, type=plan_type.__name__)
                )
        elif uid not in Config.PlanConfig:
            Config.PlanConfig.add(plan_type, uid=uid, payload=payload)
    await Config.PlanConfig.commit()


class Accounts:
    """账号按需热读。子进程只持有当前账号快照，不接收主进程锁票据。"""

    def __init__(
        self,
        bridge: Bridge,
        user_type: type[UserEntry],
        plan_type: type | None = None,
        script_entry: ScriptEntry | None = None,
    ):
        from .config_client import ConfigClient

        self.config = ConfigClient.current() or ConfigClient(bridge)
        self.plan_type = plan_type
        self.bridge = bridge
        self.user_type = user_type
        self.script_entry = script_entry
        self._mounted_users: dict[str, tuple[UserEntry, str]] = {}
        self._targets: dict[str, tuple[str, str]] = {}

    @asynccontextmanager
    async def open(self, user: TaskUserItem) -> AsyncIterator[UserEntry | None]:
        uid = str(user.uid)
        while True:
            result = await self.bridge.call("try_user", uid=uid)
            if result != "busy":
                break
            await asyncio.sleep(1)
        async with self._mount(user, result) as entry:
            yield entry

    @asynccontextmanager
    async def group(
        self, users: tuple[TaskUserItem, ...]
    ) -> AsyncIterator[dict[str, UserEntry]]:
        ids = [str(user.uid) for user in users]
        while True:
            rows = await self.bridge.call("try_group", uids=ids)
            if rows != "busy":
                break
            await asyncio.sleep(1)
        async with AsyncExitStack() as leases:
            entries = {}
            for user in users:
                row = rows[str(user.uid)]
                if not row or "unsupported" in row:
                    reason = row["unsupported"] if row else "账号配置已删除或替换"
                    await user.set_state(status="异常")
                    from datetime import datetime

                    from app.models.task import LogRecord

                    await user.add_log_record(
                        datetime.now().astimezone(),
                        LogRecord(status=reason, content=[reason + "\n"]),
                    )
                    continue
                entry = await leases.enter_async_context(self._mount(user, row))
                if entry is not None:
                    entries[user.info.user_id] = entry
            yield entries

    async def used_slots(self, users: list[str]) -> set[int]:
        return set(await self.bridge.call("used_slots", users=users))

    @asynccontextmanager
    async def game(self, user: TaskUserItem) -> AsyncIterator[None]:
        from .games import mount_client

        uid = str(user.uid)
        if uid not in self._mounted_users:
            raise SessionUnavailable("账号快照尚未挂载")
        result = await self.bridge.call("acquire_user_game", uid=uid)
        if "unsupported" in result:
            # 宿主已释放此账号，组内其他账号的下一次请求不能再携带它。
            self._unmount(user)
            raise SessionUnsupported(result["unsupported"])
        scope = ExitStack()
        try:
            game = result["game"]
            await mount_client(game, scope=scope)
            if game is not None:
                await self._restore_game_targets(uid, game)
            yield
        finally:
            try:
                scope.close()
            finally:
                await self.bridge.call("release_user_game", uid=uid)

    async def _restore_game_targets(self, uid: str, game: Frame) -> None:
        from app.config import config_manager
        from app.config.task_fields import _temporary_binding

        # 整组快照可能先于客户端挂载而丢失引用。仅恢复已锁定、目标完全
        # 相同的本轮快照，不为组内其他设备预订资源或写回宿主。
        target = game["uid"], game["device_id"]
        for key, (account, _) in self._mounted_users.items():
            if key != uid and self._targets.get(key) != target:
                continue
            if (
                str(account.game.game_id),
                str(account.game.device_id),
            ) == target:
                continue
            with _temporary_binding(account):
                async with config_manager.transaction(_local=True):
                    account.game.game_id, account.game.device_id = target
                    account.game.unavailable_reason = ""
                    await account.commit()

    def _unmount(self, user: TaskUserItem) -> None:
        uid = str(user.uid)
        mounted = self._mounted_users.pop(uid, None)
        if mounted is None:
            return
        entry, lease = mounted
        self.config.release(lease)
        self._targets.pop(uid, None)
        if self.script_entry is not None:
            users = self.script_entry.users
            if users.data.get(entry.uid) is entry:
                del users.data[entry.uid]
                users.order[:] = [item for item in users.order if item.uid != entry.uid]
            entry._parent_ref = None
        self.bridge.statistics.discard(user.info.user_id)

    @asynccontextmanager
    async def _mount(
        self, user: TaskUserItem, result: Frame | None
    ) -> AsyncIterator[UserEntry | None]:
        uid = str(user.uid)
        if result is None:
            yield None
            return
        if "unsupported" in result:
            raise SessionUnsupported(result["unsupported"])
        users = self.script_entry.users if self.script_entry is not None else None
        try:
            from app.config.core.collection import CollectionOrderItem
            from app.models.notification.report_view import mount_task_policy

            await mount_plans(
                result["plans"],
                self.plan_type,
                views=result.get("plan_views"),
                client=self.config,
            )
            entry = self.config.mount(
                cls=self.user_type,
                view=result["view"],
                snapshot=mount_task_policy(
                    result["snapshot"], result.get("report_policy")
                ),
                parent=users,
                account=True,
            )
            self._mounted_users[uid] = entry, result["view"]["lease"]
            if result["statistics"]:
                self.bridge.statistics.add(user.info.user_id)
            if users is not None:
                # 仅在子执行器内存挂载到 script_entry.users，不触发集合增删信号或宿主落盘。
                users.data[entry.uid] = entry
                users.order.append(
                    CollectionOrderItem(uid=entry.uid, type=type(entry).__name__)
                )
            target = result["snapshot"].get("game") or {}
            self._targets[uid] = (
                str(target.get("game_id")),
                str(target.get("device_id")),
            )
            yield entry
        finally:
            self._unmount(user)
            await self.bridge.call("release_user", uid=uid)


class WorkerDownloads:
    """L3 按需等待下载，引用由 L2 在本托管结束或执行器断开时统一释放。"""

    def __init__(self, bridge: Bridge):
        self.bridge = bridge

    async def wait(self, request: DownloadRequest) -> DownloadSnapshot:
        from app.models.schema import DownloadSnapshot

        start = True
        while True:
            value = await self.bridge.call(
                "download", request=request.model_dump(mode="json"), start=start
            )
            snapshot = DownloadSnapshot.model_validate(value)
            if snapshot.state not in {"pending", "running", "retrying", "cancelling"}:
                return snapshot
            start = False
            await asyncio.sleep(0.5)


class Maintenance:
    def __init__(self, bridge: Bridge):
        self.bridge = bridge

    async def get_active(
        self, game: str, *, proxy: object = None
    ) -> MaintenanceWindow | None:
        from datetime import datetime

        from app.models.game_maintenance import MaintenanceWindow

        values = await self.bridge.call("maintenance", game=game)
        if not values:
            return None
        return MaintenanceWindow(
            datetime.fromisoformat(values[0]), datetime.fromisoformat(values[1])
        )


class HistorySession:
    def __init__(self, bridge: Bridge):
        self.bridge = bridge

    async def record(self, record: HistoryWrite) -> HistoryRecord:
        """仅传输本次账号的历史数据，禁止跨桌面归档本地路径。"""
        from app.core.history import HistorySaveError
        from app.models.schema import HistoryRecord, HistoryStorageIssue

        from .services import history_user_uid

        uid = history_user_uid.get()
        if uid is None:
            raise SessionUnavailable("当前执行范围没有账号租约")
        result = await self.bridge.call(
            "record_history",
            uid=uid,
            record=record.model_dump(mode="json", exclude={"attachments"}),
        )
        if error := result.get("save_error"):
            raise HistorySaveError(
                record_id=UUID(error["record_id"]) if error["record_id"] else None,
                record_saved=error["record_saved"],
                errors=[HistoryStorageIssue.model_validate(e) for e in error["errors"]],
            )
        return HistoryRecord.model_validate(result)

    def begin_user_history_capture(
        self, script: TaskScriptItem, user: TaskUserItem, *, failed: bool
    ) -> None:
        """远端没有本机回放来源，禁止请求主桌面 OBS。"""

    async def save_user_history(
        self,
        records: list[HistoryWrite],
        *,
        script: TaskScriptItem,
        user: TaskUserItem,
        log_warning: object = None,
        collect_attachments: bool = True,
    ) -> None:
        _ = (script, log_warning, collect_attachments)
        await self.bridge.call(
            "user_history",
            uid=str(user.uid),
            records=[
                record.model_dump(mode="json", exclude={"attachments"})
                for record in records
            ],
        )
