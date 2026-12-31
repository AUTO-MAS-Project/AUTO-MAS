"""L3：使用已锁托管配置，逐用户持锁并等待 L4 完整收尾。"""

from __future__ import annotations

import asyncio
from abc import abstractmethod
from collections.abc import Awaitable, Callable
from contextlib import (
    AbstractAsyncContextManager,
    AsyncExitStack,
    asynccontextmanager,
    nullcontext,
)
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, AsyncIterator, Protocol
from uuid import UUID

from app.config import LockTicket, UiVisibility
from app.core.background_tasks import wait_until_settled
from app.models.config import ScriptConfigType, ScriptEntry, UserConfigType, UserEntry
from app.models.config.shared import AccountNameFields
from app.models.task import LogRecord, TaskMode, TaskScriptItem, TaskUserItem
from app.plugin.base.game import DeviceHandle
from app.task.context import TaskContext
from app.task.game import (
    BoundEmulator,
    acquire_configured_device,
    matches_device_binding,
    shares_script_device,
)
from app.task.history_core import record_resource_failure
from app.task.lifecycle import TaskBase
from app.utils.common.process.scope import process_finalizer_scope

if TYPE_CHECKING:
    from app.task.history_core import TaskHistorySession
    from app.task.mode_worker import ModeWorker


class _UserLookup(Protocol):
    def get(self, uid: UUID | str) -> UserConfigType | UserEntry | None:
        """按用户标识查询配置条目，兼容旧专项和插件用户模型，不存在时返回 None。"""
        ...


def resolve_task_user(
    users: _UserLookup, user: TaskUserItem
) -> UserConfigType | UserEntry | None:
    """从当前托管重新查找受理的账号，排除已删除或替换的配置。"""
    entry = users.get(user.info.user_id)
    if entry is not None and (user._config_ref is None or user._config_ref() is entry):
        return entry
    return None


def can_run_task_user(entry: UserConfigType | UserEntry, mode: TaskMode) -> bool:
    """按运行模式及新旧用户配置的启用条件判断默认准入。"""
    if mode != TaskMode.AUTO_PROXY:
        return True
    if isinstance(entry, UserEntry):
        # 兼容仍保留 SDK 旧账号字段的 UserEntry 专项（如 MaaFW）。
        legacy_info = entry.Info
        if isinstance(legacy_info, AccountNameFields):
            return legacy_info.Status and legacy_info.RemainedDay != 0
        return entry.info.enabled
    return entry.Info.Status and entry.Info.RemainedDay != 0


@dataclass(frozen=True)
class ScriptSkip:
    """``check()`` 返回它表示整个托管良性跳过：托管记「跳过」、发 warning，不算异常。"""

    reason: str


def _automatic_task_config(entry: object, mode: TaskMode, *, read_only: bool = False):
    from app.config.task_fields import _task_writes

    if mode == TaskMode.AUTO_PROXY and isinstance(entry, ScriptEntry):
        return _task_writes(entry, read_only=read_only)
    return nullcontext()


async def _run_with_task_config(
    expander: UserExpander, run: Callable[[], Awaitable[None]]
) -> None:
    """主桌面与分身使用相同的绑定配置语义；设置和配置模式仍走原流程。"""
    with _automatic_task_config(expander.script_config, expander.task_info.mode):
        await run()


class UserExpander[ScriptConfigT: ScriptConfigType | ScriptEntry](TaskBase):
    history: TaskHistorySession

    def __init__(
        self,
        script: TaskScriptItem,
        config: ScriptConfigT,
        *,
        device: DeviceHandle | None = None,
    ) -> None:
        """绑定托管运行节点及已锁脚本配置，建立 L3 参数上下文并初始化用户锁和准备阶段状态。"""
        super().__init__()
        self.script_info = script
        root = script.task_info
        if root is None:
            raise ValueError("托管运行节点未绑定任务根")
        self.task_info = root
        self.context = TaskContext().with_params(script.info.params)
        self.script_config = config
        self._user_config: UserConfigType | UserEntry | None = None
        # 跨进程时在主机锁内获取最新账号，本地执行沿用原集合。
        self.account_scope: (
            Callable[[TaskUserItem], AbstractAsyncContextManager[UserEntry | None]]
            | None
        ) = None
        self._account_snapshot: UserEntry | None = None
        self.account_group_scope: (
            Callable[
                [tuple[TaskUserItem, ...]],
                AbstractAsyncContextManager[dict[str, UserEntry]],
            ]
            | None
        ) = None
        self.account_game_scope: (
            Callable[
                [TaskUserItem], AbstractAsyncContextManager[tuple[UUID, UUID] | None]
            ]
            | None
        ) = None
        self.group_entries: dict[str, UserEntry] = {}
        self.used_slots: Callable[[list[str]], Awaitable[set[int]]] | None = None
        self._user_ticket: LockTicket | None = None
        self.device = device
        self._user_device: DeviceHandle | None = None
        self._user_game_ticket: LockTicket | None = None
        self._device_scope = AsyncExitStack()
        self._cleanup_failed = False
        self._entered = False
        self._skipped: str | None = None

    @property
    def emulator(self) -> BoundEmulator | None:
        """[即将移除][兼容旧专项] 从明确的本层或当前账号 handle 提供旧调用面。"""
        from app.plugin.base.emulator import EmulatorControl

        device = self._user_device if self._user_config is not None else self.device
        return (
            BoundEmulator(device)
            if device is not None and isinstance(device.control, EmulatorControl)
            else None
        )

    def user_collection(self, script: ScriptConfigT) -> _UserLookup:
        # 插件配置接入位置：由真实插件声明提供公开配置访问，不推断私有格式。
        """按脚本配置类型取得用户集合，统一插件 users 与旧专项 UserData 的访问入口。"""
        return script.users if isinstance(script, ScriptEntry) else script.UserData

    def resolve_user(self, user: TaskUserItem) -> UserConfigType | UserEntry | None:
        """从当前脚本中重新查找用户，并核对任务创建时的配置身份，删除或替换后返回 None。"""
        if self.account_scope is not None:
            return self.group_entries.get(user.info.user_id, self._account_snapshot)
        return resolve_task_user(self.user_collection(self.script_config), user)

    def can_run_user(self, entry: UserConfigType | UserEntry) -> bool:
        """按运行模式及新旧用户配置的启用条件，判断当前用户是否应进入实际执行。"""
        return can_run_task_user(entry, self.task_info.mode)

    async def record_user_state(
        self, user: TaskUserItem, *, status: str, reason: str
    ) -> None:
        await user.add_log_record(
            datetime.now().astimezone(),
            LogRecord(status=reason, content=[reason + "\n"]),
        )
        await user.set_state(status=status)

    async def main_task(self) -> None:
        """检查并准备托管，逐用户确认配置并取得排他锁，构造并等待 L4 完整收尾后再释放用户锁。"""
        await self.script_info.set_state(status="运行")
        self._entered = True
        reason = await self.check()
        if isinstance(reason, ScriptSkip):
            await self._skip_script(reason.reason)
            return
        if reason:
            raise ValueError(reason)
        # 游戏接入位置：取得托管锁后、派发用户前订阅游戏/设备；资源由真实提供方负责。
        await self.prepare()
        await self.dispatch_users(tuple(self.script_info.users.values()))

    def report_account_admission(self, admitted: bool) -> None:
        """自行派发的插件在实际筛号后上报准入结果，包括零账号的提前返回。

        本轮任一批次有账号准入，后续跳过或运行失败都不撤销这一结果。
        """
        self.script_info._plugin_has_admitted_user = (
            admitted or self.script_info._plugin_has_admitted_user is True
        )

    async def dispatch_users(self, users: tuple[TaskUserItem, ...]) -> None:
        """逐账号取得锁和独立设备，构造 L4 并等待其完整收尾。"""
        self.report_account_admission(False)
        try:
            await self._dispatch_batch(users)
        except asyncio.CancelledError:
            # 交接期间也可能收到停止；收尾要先知道退出原因。
            self.cancelled = True
            raise
        finally:
            await self._finish_dispatch_device()

    async def _dispatch_batch(self, users: tuple[TaskUserItem, ...]) -> None:
        if self.account_scope is None or self.group_entries:
            await self._dispatch_locked_users(users)
            return
        from app.execution_session.errors import SessionUnsupported

        for user in users:
            try:
                async with self.account_scope(user) as entry:
                    self._account_snapshot = entry
                    try:
                        await self._dispatch_locked_users((user,))
                    finally:
                        self._account_snapshot = None
            except SessionUnsupported as error:
                await self.record_user_state(user, status="异常", reason=str(error))

    async def _dispatch_locked_users(self, users: tuple[TaskUserItem, ...]) -> None:

        for user in users:
            if self.task_info.info.status == "cancelled":
                raise asyncio.CancelledError
            if (
                self.script_info.current.index is not None
                and self.script_info.current.index != user.uid
            ):
                # 切到下一账号时清空上一账号遗留的托管提示，避免空账号记录期串显旧账号内容。
                self.script_info.current.log = ""
            self.script_info.current.index = user.uid
            await self.script_info.commit()
            if user.info.user_id != "default":
                last_wait_message = None
                while True:
                    # 先确认存在再尝试取锁；等待后重新查找，不持旧对象无限等待。
                    entry = self.resolve_user(user)
                    if entry is None:
                        await self.record_user_state(
                            user, status="异常", reason="用户配置已删除或替换"
                        )
                        break
                    if self.account_scope is not None:
                        # 分身已在宿主取得整轮账号票据，不在镜像上重复加锁。
                        self._user_config = entry
                        break
                    ticket = await entry.try_lock_x(cascade=True)
                    if ticket is not None:
                        self._user_config = entry
                        self._user_ticket = ticket
                        break
                    from app.core.task_manager import TaskManager

                    holders = TaskManager.describe_lock_holders(entry, cascade=True)
                    name = (
                        entry.info.name
                        if isinstance(entry, UserEntry)
                        else entry.Info.Name
                    )
                    message = f"等待用户配置「{name}」的 X 锁，当前占用：{holders}。"
                    if message != last_wait_message:
                        self.script_info.current.log = (
                            self.script_info.current.log + message + "\n"
                        )
                        await self.script_info.commit()
                        last_wait_message = message
                    await asyncio.sleep(1)
                if self._user_config is None:
                    continue
            try:
                if self._user_config is not None:
                    if self.resolve_user(user) is not self._user_config:
                        await self.record_user_state(
                            user, status="异常", reason="用户配置已删除或替换"
                        )
                        continue
                    if not self.can_run_user(self._user_config):
                        await self.record_user_state(
                            user, status="跳过", reason="用户已禁用或剩余天数不足"
                        )
                        continue
                self.report_account_admission(True)
                await self._dispatch_user(user)
            finally:
                await wait_until_settled(asyncio.create_task(self._release_user_lock()))

    async def _dispatch_user(self, user: TaskUserItem) -> None:
        if await self._prepare_dispatch_device(user):
            await self._run_locked_user(user, self._user_device)

    async def _prepare_dispatch_device(self, user: TaskUserItem) -> bool:
        """为已准入的当前账号交接设备。失败已在派发层结算。"""
        from app.execution_session.errors import SessionUnsupported

        if (
            self.task_info.mode != TaskMode.AUTO_PROXY
            or self._user_config is None
            or self._user_config._ui_visibility("game", "game_id") == UiVisibility.HIDE
        ):
            if self._user_device is not None:
                await self._finish_dispatch_device()
            return True

        binding = self._user_config.game
        if shares_script_device(self.device, binding):
            if self._user_device is not self.device:
                await self._finish_dispatch_device()
            self._user_device = self.device
            return True
        if self._matches_dispatch_device(binding):
            return True

        # 先归还旧独立设备，避免边占用边等待下一个目标。
        await self._finish_dispatch_device()
        try:
            async with AsyncExitStack() as pending:
                reserved = None
                if self.account_game_scope is not None:
                    try:
                        reserved = await pending.enter_async_context(
                            self.account_game_scope(user)
                        )
                    except SessionUnsupported as error:
                        # 宿主已结算失败历史并撤销账号租约。
                        await self.record_user_state(
                            user, status="异常", reason=str(error)
                        )
                        return False
                    # 宿主未预约设备时，不按子会话中的配置重新申请。
                    if reserved is None:
                        return True
                ticket, device = await acquire_configured_device(
                    self._user_config,
                    reserved=reserved,
                    subscriber_id=self.task_info.uid,
                    usage=f"{self.script_info.info.name} / {user.info.name}",
                )
                # 只有本地订阅成功才能跨账号持有宿主预约。
                if device is not None:
                    self._device_scope = pending.pop_all()
                    self._user_game_ticket, self._user_device = ticket, device
        except Exception as error:
            await self.record_user_state(user, status="异常", reason=str(error))
            await record_resource_failure(
                self.script_info,
                user,
                stage="账号",
                error=error,
                history=getattr(self, "history", None),
            )
            return False
        return True

    async def _run_locked_user(
        self, user: TaskUserItem, device: DeviceHandle | None
    ) -> None:
        worker = self.build_worker(user, self._user_config, device=device)
        if (
            worker.expander is not self
            or worker.user_info is not user
            or worker.user_config is not self._user_config
        ):
            raise ValueError("插件执行器未绑定当前用户及已锁配置")
        from app.task.runtime.services import history_user_uid

        token = history_user_uid.set(str(user.uid))
        try:
            await self.spawn(worker)
        finally:
            history_user_uid.reset(token)

    def _matches_dispatch_device(self, binding) -> bool:
        """仅复用本轮仍持有的独立实例。继承设备始终由托管持有。"""
        handle = self._user_device
        return (
            self._user_game_ticket is not None
            and handle is not self.device
            and matches_device_binding(handle, binding)
        )

    @asynccontextmanager
    async def lock_user_group(
        self, users: tuple[TaskUserItem, ...]
    ) -> AsyncIterator[tuple[tuple[TaskUserItem, UserConfigType | UserEntry], ...]]:
        """依同一轮实际运行锁住一个批次。遇到占用先释放已取得的票据，再等待。"""
        remaining = {user.info.user_id for user in users}
        if len(remaining) != len(users) or "default" in remaining:
            raise ValueError("成组执行需要不同的真实用户配置")
        self.report_account_admission(False)
        if self.account_group_scope is None:
            async with self._lock_group_entries(users) as locked:
                yield locked
            return

        # 宿主已在同一批次锁定并授权这些账号。先释放本地快照锁，再归还远端租约。
        async with self.account_group_scope(users) as snapshots:
            self.group_entries = snapshots
            try:
                # 远端已结算被拒绝的账号，不能在本地覆盖其失败原因。
                mounted = tuple(u for u in users if u.info.user_id in snapshots)
                async with self._lock_group_entries(mounted) as locked:
                    yield locked
            finally:
                self.group_entries = {}

    @asynccontextmanager
    async def _lock_group_entries(
        self, users: tuple[TaskUserItem, ...]
    ) -> AsyncIterator[tuple[tuple[TaskUserItem, UserConfigType | UserEntry], ...]]:
        remaining = dict.fromkeys(user.info.user_id for user in users)
        last_wait_message = None
        while True:
            if self.task_info.info.status == "cancelled":
                raise asyncio.CancelledError
            async with AsyncExitStack() as stack:
                locked = []
                for user in users:
                    if user.info.user_id not in remaining:
                        continue
                    entry = self.resolve_user(user)
                    if entry is None:
                        remaining.pop(user.info.user_id)
                        await self.record_user_state(
                            user, status="异常", reason="用户配置已删除或替换"
                        )
                        continue
                    if not self.group_entries:
                        ticket = await entry.try_lock_x(cascade=True)
                        if ticket is None:
                            waiting = user
                            break
                        stack.push_async_callback(entry.unlock, ticket)
                    if self.resolve_user(user) is not entry:
                        remaining.pop(user.info.user_id)
                        await self.record_user_state(
                            user, status="异常", reason="用户配置已删除或替换"
                        )
                        continue
                    if not self.can_run_user(entry):
                        remaining.pop(user.info.user_id)
                        await self.record_user_state(
                            user, status="跳过", reason="用户已禁用或剩余天数不足"
                        )
                        continue
                    locked.append((user, entry))
                else:
                    self.report_account_admission(bool(locked))
                    yield tuple(locked)
                    return
            message = f"等待成组运行的用户配置「{waiting.info.name}」释放锁。"
            if message != last_wait_message:
                await self.script_info.append_log(message + "\n")
                last_wait_message = message
            await asyncio.sleep(1)

    async def _finish_dispatch_device(self) -> None:
        """换设备和派发结束都要等专项收尾、品牌恢复和宿主归还完成后再传播取消。"""
        await wait_until_settled(asyncio.create_task(self._release_dispatch_device()))

    async def _release_dispatch_device(self) -> None:
        """结束一段连续设备占用，账号锁和分身账号授权已逐个独立归还。"""
        from app.core import GameManager

        ticket = self._user_game_ticket
        self._user_game_ticket = None
        self._user_device = None
        try:
            if ticket is not None:
                try:
                    await GameManager.unsubscribe(ticket)
                except Exception as error:
                    self._cleanup_failed = True
                    await self.script_info.append_log(
                        f"账号游戏资源收尾失败：{error}\n"
                    )
        finally:
            scope, self._device_scope = self._device_scope, AsyncExitStack()
            await scope.aclose()

    async def _release_user_lock(self) -> None:
        if self._user_ticket is not None:
            assert self._user_config is not None
            await self._user_config.unlock(self._user_ticket)
            self._user_ticket = None
        self._user_config = None

    async def _skip_script(self, reason: str) -> None:
        """良性跳过：未开始的账号记「跳过」，向任务发一条 warning；托管状态由收尾写。"""
        from app.core import Publisher
        from app.core.ws import protocol
        from app.models.schema import WSTaskNoticeData

        self._skipped = reason
        await self.script_info.set_log(reason)
        for user in self.script_info.users.values():
            if user.info.status == "等待":
                await user.set_state(status="跳过")
        await Publisher.send(
            id=self.task_info.task_id,
            type=protocol.TASK_NOTICE,
            data=WSTaskNoticeData(level="warning", message=reason),
        )

    async def check(self) -> str | ScriptSkip | None:
        """插件托管级检查：返回原因字符串记「异常」，返回 ``ScriptSkip`` 记「跳过」。"""
        return None

    async def prepare(self) -> None:
        """插件托管级准备；本协程暂存必须在返回前提交。"""

    @abstractmethod
    def build_worker(
        self,
        user: TaskUserItem,
        config: UserConfigType | UserEntry | None,
        *,
        device: DeviceHandle | None,
    ) -> ModeWorker:
        """按真实插件能力与当前模式构造 L4。"""
        raise NotImplementedError

    async def finish(self) -> None:
        """插件恢复及必要保存；不替脚本生成结果。"""

    async def on_crash(self, exc: BaseException) -> None:
        try:
            await self.script_info.set_log(str(exc))
            await self.script_info.set_state(status="异常")
            for user in self.script_info.user_list:
                if user.status == "等待":
                    await self.record_user_state(user, status="异常", reason=str(exc))
        except Exception as failure:
            await super().on_crash(failure)
        await super().on_crash(exc)

    async def final_task(self) -> None:
        """在进程停止确认范围内完成当前层级恢复、保存及状态提交。"""
        with process_finalizer_scope():
            try:
                if self._entered:
                    await self.finish()
            finally:
                # 游戏释放位置：插件恢复后归还订阅；托管锁仍由 L2 持有至本层收尾结束。
                await self._release_user_lock()
            await self.script_info.set_state(
                status="已取消"
                if self.cancelled
                else "异常"
                if self.error
                or self._cleanup_failed
                or any("异常" in u.status for u in self.script_info.users.values())
                else "跳过"
                if self._skipped is not None
                else "完成"
            )
