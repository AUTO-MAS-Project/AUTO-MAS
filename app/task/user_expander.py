"""L3：使用已锁托管配置，逐用户持锁并等待 L4 完整收尾。"""

from __future__ import annotations

import asyncio
from abc import abstractmethod
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, ClassVar, Protocol
from uuid import UUID

from app.config import LockTicket
from app.models.config import ScriptConfigType, ScriptEntry, UserConfigType, UserEntry
from app.models.task import LogRecord, TaskMode, TaskScriptItem, TaskUserItem
from app.task.context import TaskContext
from app.task.lifecycle import TaskBase
from app.utils.common.process.scope import process_finalizer_scope

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from app.task.game import BoundEmulator, GameSession
    from app.task.history_core import TaskHistorySession
    from app.task.mode_worker import ModeWorker


class _UserLookup(Protocol):
    def get(self, uid: UUID | str) -> UserConfigType | UserEntry | None:
        """按用户标识查询配置条目，兼容旧专项和插件用户模型，不存在时返回 None。"""
        ...


@dataclass(frozen=True)
class ScriptSkip:
    """``check()`` 返回它表示整个托管良性跳过：托管记「跳过」、发 warning，不算异常。"""

    reason: str


class UserExpander[ScriptConfigT: ScriptConfigType | ScriptEntry](TaskBase):
    history: TaskHistorySession
    # 为真时 L2 不在派发本层之前选定托管级游戏会话，改由本层确认有可运行账号之后
    # 调 ``select_game_session()``（同旧专项的 after_config_lock）；没有账号就不占游戏、不排队。
    defer_game_session: ClassVar[bool] = False

    def __init__(self, script: TaskScriptItem, config: ScriptConfigT) -> None:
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
        self._user_ticket: LockTicket | None = None
        self.game_session: GameSession | None = None
        self._emulator_override: BoundEmulator | None = None
        self._entered = False
        self._skipped: str | None = None

    @property
    def emulator(self) -> BoundEmulator | None:
        """借用 L2 持有的当前账号设备；不签发或释放游戏票据。"""
        if self.game_session is not None and self.game_session.control is not None:
            return self.game_session.emulator
        return self._emulator_override

    def user_collection(self, script: ScriptConfigT) -> _UserLookup:
        # 插件配置接入位置：由真实插件声明提供公开配置访问，不推断私有格式。
        """按脚本配置类型取得用户集合，统一插件 users 与旧专项 UserData 的访问入口。"""
        return script.users if isinstance(script, ScriptEntry) else script.UserData

    def resolve_user(self, user: TaskUserItem) -> UserConfigType | UserEntry | None:
        """从当前脚本中重新查找用户，并核对任务创建时的配置身份，删除或替换后返回 None。"""
        entry = self.user_collection(self.script_config).get(user.info.user_id)
        return (
            entry
            if entry is not None
            and (user._config_ref is None or user._config_ref() is entry)
            else None
        )

    def can_run_user(self, entry: UserConfigType | UserEntry) -> bool:
        """按运行模式及新旧用户配置的启用条件，判断当前用户是否应进入实际执行。"""
        if isinstance(entry, UserEntry):
            return self.task_info.mode != TaskMode.AUTO_PROXY or entry.info.enabled
        return self.task_info.mode != TaskMode.AUTO_PROXY or (
            entry.Info.Status and entry.Info.RemainedDay != 0
        )

    async def select_game_session(self, config: Any = None) -> None:
        """选定 L2 交来的托管级游戏会话（游戏 / 模拟器），可能要等串行游戏或设备。

        供声明了 ``defer_game_session`` 的插件在确认有可运行账号之后调用；``config``
        不使用，只为能直接当旧专项管理器的 ``after_config_lock`` 回调。已选定时不重复订阅。
        失败照原样抛出，由调用方按托管级检查失败处理（交回锁、账号记「异常」、说明原因）。
        """
        if self.game_session is not None:
            await self.game_session.select()

    def on_stop_requested(self) -> None:
        """用户停止本次任务时由 L2 同步调用，早于取消送达本层；默认什么都不做。

        受保护的收尾（``finish()`` 等）收不到取消，需要提前结束的（运行后更新、
        环境确认）在这里置停止标记。只做同步的轻量动作，不得抛出；可能被调用多次。
        """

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
        """默认逐个派发用户，支持专项在同一托管内划分分组。"""
        self.report_account_admission(False)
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
                if self._user_ticket is None:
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
                if self.game_session is not None:
                    try:
                        await self.game_session.select(self._user_config)
                    except Exception as error:
                        await self.game_session.release()
                        await self.record_user_state(
                            user, status="异常", reason=str(error)
                        )
                        continue
                worker = self.build_worker(user, self._user_config)
                if (
                    worker.expander is not self
                    or worker.user_info is not user
                    or worker.user_config is not self._user_config
                ):
                    raise ValueError("插件执行器未绑定当前用户及已锁配置")
                await self.spawn(worker)
            finally:
                try:
                    if self.game_session is not None:
                        await self.game_session.release_account()
                finally:
                    await self._release_user_lock()

    @asynccontextmanager
    async def lock_user_group(
        self, users: tuple[TaskUserItem, ...]
    ) -> AsyncIterator[tuple[tuple[TaskUserItem, UserConfigType | UserEntry], ...]]:
        """依同一轮实际运行锁住一个批次。遇到占用先释放已取得的票据，再等待。"""
        remaining = dict.fromkeys(user.info.user_id for user in users)
        if len(remaining) != len(users) or "default" in remaining:
            raise ValueError("成组执行需要不同的真实用户配置")
        self.report_account_admission(False)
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
        self, user: TaskUserItem, config: UserConfigType | UserEntry | None
    ) -> ModeWorker:
        """按真实插件能力与当前模式构造 L4。"""
        raise NotImplementedError

    async def finish(self) -> None:
        """插件恢复及必要保存；不替脚本生成结果。"""

    async def on_crash(self, exc: BaseException) -> None:
        try:
            await self.script_info.set_log(str(exc))
            await self.script_info.set_state(status="异常")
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
                try:
                    await self.script_config.commit()
                finally:
                    await self._release_user_lock()
            await self.script_info.set_state(
                status="已取消"
                if self.cancelled
                else "异常"
                if self.error
                or (self.game_session is not None and self.game_session.cleanup_failed)
                or any("异常" in u.status for u in self.script_info.users.values())
                else "跳过"
                if self._skipped is not None
                else "完成"
            )
