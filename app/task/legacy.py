"""旧专项方法名适配；执行、取消与收尾共用来源 TaskBase。"""

from __future__ import annotations

import asyncio
import time
from abc import ABC, abstractmethod
from collections import deque
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

from app.config import UiVisibility
from app.core import BackgroundTaskManager, Publisher
from app.core.background_tasks import (
    BackgroundTaskGroup,
    BackgroundTaskHandle,
    wait_until_settled,
)
from app.core.ws import protocol
from app.models.schema import WSTaskNoticeData
from app.models.script_access import script_users
from app.models.task import TaskMode
from app.task.lifecycle import TaskBase
from app.utils import get_logger
from app.utils.common.log_box.results import Entry, LogEntry

if TYPE_CHECKING:
    from app.models.config import ScriptConfigType
    from app.models.task import TaskItem, TaskScriptItem, TaskUserItem
    from app.task.context import TaskContext
    from app.task.history_core import TaskHistorySession
    from app.utils.common.process.scope import TaskProcessScope

logger = get_logger("旧专项运行回调")


@dataclass
class LegacyUserState:
    """[兼容旧专项] 旧专项私有通知与维护素材；新代码不依赖此状态或扩充公共任务树。

    旧专项的维护判断和通知素材，不属于公共任务树。"""

    maintenance_skipped: bool = False
    push_log: list[Entry] = field(default_factory=list)
    push_log_mode: str = "汇总"

    async def append_push_log(self, value) -> None:
        """[兼容旧专项] 旧通知素材追加接口；新代码将通知素材交通知业务层处理。"""
        self.push_log.append(value)


class LegacyCallbacks:
    """[兼容旧专项] 旧同步／线程回调提交桥；新代码在所属执行协程提交，背景工作用 BackgroundTaskManager。

    旧专项同步/线程回调的提交桥；写入与 commit 在同一消费者内执行。"""

    def __init__(self) -> None:
        """[兼容旧专项] 仅初始化旧回调桥；新执行树不创建独立的运行态提交消费者。"""
        try:
            self.loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            self.loop = None
        self.pending: deque[Coroutine[Any, Any, Any]] = deque()
        self.task: BackgroundTaskHandle[None] | None = None
        self._group: BackgroundTaskGroup | None = None
        self.errors: list[Exception] = []
        self.closed = False

    def submit(self, operation: Coroutine[Any, Any, Any]) -> None:
        """[兼容旧专项] 旧回调排队接口；新执行树在产生暂存的同一协程中提交。"""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if self.loop is None:
            self.loop = loop
        if self.closed or self.loop is None or self.loop.is_closed():
            operation.close()
            return
        if loop is not self.loop:
            self.loop.call_soon_threadsafe(self.submit, operation)
            return
        self.pending.append(operation)
        if self.task is None:
            if self._group is None:
                from uuid import uuid4

                try:
                    self._group = BackgroundTaskManager.register_group(
                        # 消费者退出到 done 回调之间，允许接纳下一批；业务始终串行。
                        f"legacy-callback:{uuid4()}",
                        max_running=2,
                        max_retained=2,
                    )
                except RuntimeError:
                    self.closed = True
            if self._group is not None:
                self.task = self._group.spawn(self._consume, retain_result=False)
            if self.task is None:
                while self.pending:
                    self.pending.popleft().close()

    async def _consume(self) -> None:
        """[兼容旧专项] 仅消费旧回调队列；新执行树直接 await 下层并就地提交。"""
        try:
            while self.pending:
                try:
                    await self.pending.popleft()
                except Exception as error:
                    if len(self.errors) < 32:
                        self.errors.append(error)
                    logger.opt(exception=error).error("运行态回调提交失败")
        finally:
            while self.pending:
                self.pending.popleft().close()
            self.task = None

    async def drain(self) -> None:
        """[兼容旧专项] 仅等待旧回调桥结清；新执行树使用 TaskBase 的完整生命周期等待。"""
        while self.task is not None:
            current = self.task
            await current.wait_done()
            # 启动前取消时消费者尚未进入 finally，也必须释放未开始的操作。
            if self.task is current:
                self.task = None
                while self.pending:
                    self.pending.popleft().close()

    async def close(self) -> None:
        """[兼容旧专项] 仅关闭旧回调桥；新背景资源使用 BackgroundTaskManager 的任务组生命周期。"""
        await self.drain()
        self.closed = True
        if self._group is not None:
            await BackgroundTaskManager.unregister_group(self._group)


class _LegacyExecution(TaskBase):
    """[兼容旧专项] 旧方法名到来源 TaskBase 的桥；新执行器直接继承 TaskBase。"""

    def __init__(self, owner):
        """[兼容旧专项] 仅关联旧执行器；新执行树直接初始化 TaskBase 子类。"""
        super().__init__()
        self.owner = owner
        self._process_scope: TaskProcessScope | None = None
        self._owns_scope = False
        self._stop_request: asyncio.Task | None = None
        self._execution_task: asyncio.Task | None = None
        self._scope_owner_task: asyncio.Task | None = None

    async def _confirm_execution_stop(self):
        """[兼容旧专项] 在停止确认上下文中结束业务并等待原有收尾。"""
        task = self._execution_task
        if task is None or task.done():
            return
        task.cancel()
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            if not task.cancelled():
                raise

    async def run(self):
        """[兼容旧专项] 停止确认只属于旧专项分支，不改变 L1/L2 或来源生命周期。"""
        from app.utils.common.process.scope import (
            TaskProcessScope,
            current_process_scope,
        )

        self._scope_owner_task = asyncio.current_task()
        self._process_scope = current_process_scope.get()
        self._owns_scope = self._process_scope is None
        if self._owns_scope:
            self._process_scope = TaskProcessScope()
            self._process_scope.add_check(
                "update",
                self._process_scope.stop_updates,
                timeout=self.owner.STOP_CHECK_TIMEOUTS["update"],
            )
        token = current_process_scope.set(self._process_scope)
        try:
            if not self._owns_scope:
                await super().run()
                return
            # 只在旧专项根建立执行边界：先确认更新停写，再中止业务协程。
            # 完整生命周期仍在同一子 Task 内，配置锁与收尾上下文照常继承。
            self._execution_task = asyncio.create_task(super().run())
            try:
                await asyncio.shield(self._execution_task)
            except asyncio.CancelledError:
                self.owner.stopped_manually = True
                self.request_stop_checks()
                assert self._stop_request is not None
                while not self._stop_request.done():
                    try:
                        await asyncio.shield(self._stop_request)
                    except asyncio.CancelledError:
                        pass
                self._stop_request.result()
                # 已请求停止的协程可能吞掉第一次取消，继续阻塞在
                # 异步进程创建/文件线程。确认阶段结束后仍须推进取消，
                # 不能仅凭 cancelling() > 0 就无限等待。
                if not self._execution_task.done():
                    self._execution_task.cancel()
                try:
                    await self._execution_task
                except asyncio.CancelledError:
                    pass
                raise
        finally:
            current_process_scope.reset(token)

    def request_stop_checks(self):
        if self._owns_scope and self._stop_request is None:
            self._stop_request = asyncio.create_task(self._stop_after_checks())

    async def _stop_after_checks(self):
        """[兼容旧专项] 先逐项限时确认，再清理本专项记录的进程和异步工作。"""
        from app.utils.common.process.scope import current_process_scope

        scope = self._process_scope
        assert scope is not None
        try:
            await scope.run_checks()
            # 更新与配置保存先确认停写，再确认账号及托管的原有收尾。
            if all(check.status == "passed" for check in scope.checks):
                scope.add_check(
                    "execution_finalize",
                    self._confirm_execution_stop,
                    timeout=self.owner.STOP_CHECK_TIMEOUTS["finalize"],
                )
                await scope.run_checks()
            for check in scope.checks:
                if check.status in ("timed_out", "failed"):
                    logger.warning(
                        f"停止检查 {check.name} 未确认 ({check.status})，转入强制清理"
                    )
            await scope.force_close()
        except Exception as error:
            scope.cleanup_failed = True
            await self.on_crash(error)
        finally:
            keep = {
                self._execution_task,
                self._scope_owner_task,
                self._finalizer,
                asyncio.current_task(),
                *scope.pending_creations,
                *scope.retained_workers,
            }
            for task in asyncio.all_tasks():
                if (
                    task not in keep
                    and task.get_context().get(current_process_scope) is scope
                ):
                    task.cancel()
            scope.finished.set()

    async def main_task(self):
        """[兼容旧专项] 仅桥接旧 _run_main_task；新执行器直接实现 TaskBase.main_task。"""
        await self.owner._run_main_task()

    async def final_task(self):
        """[兼容旧专项] 仅桥接旧收尾和回调排空；新执行器直接实现 TaskBase.final_task。"""
        from app.utils.common.process.scope import (
            current_process_scope,
            current_stop_check,
        )

        scope = current_process_scope.get()
        if scope is not None and self.owner.stop_finalizer_timeout is not None:
            finalizer = asyncio.current_task()
            assert finalizer is not None
            scope.watch_finalizer(finalizer, timeout=self.owner.stop_finalizer_timeout)
        # 收尾属于已登记的停止确认点；命令仍登记在原作用域中，超时后统一回收。
        check_token = current_stop_check.set(scope)
        try:
            await self.owner.callbacks.drain()
            await self.owner._finalize_task()
        finally:
            try:
                await self.owner.callbacks.drain()
            finally:
                current_stop_check.reset(check_token)

    async def on_crash(self, exc):
        """[兼容旧专项] 仅桥接旧异常处理；新执行器直接实现 TaskBase.on_crash。"""
        # TODO(插件迁移，#1845)：存量更新的停写未确认异常仍沿旧错误路径处理；
        # 维护结果与终止整轮语义暂不改造，不把这条兼容链视为未来后台维护标准。
        try:
            await self.owner.on_crash(exc)
        except Exception as error:
            await super().on_crash(error)


class TaskExecuteBase(ABC):
    """[兼容旧专项] 仅供已有 task 专项继承；新 L2/L3/L4 执行器使用来源 TaskBase。"""

    task_info: TaskItem
    history: TaskHistorySession
    # [兼容旧专项] L2 注入锁后预下载复核；新插件在 L3 派发前由 L2 直接准备。
    after_config_lock: Callable[[ScriptConfigType], Awaitable[None]] | None = None
    # [兼容旧专项] 停止确认阶段限时等待已开始的收尾，不改变来源 TaskBase。
    stop_finalizer_timeout: float | None = 10.0
    STOP_CHECK_TIMEOUTS = {"update": 30.0, "finalize": 10.0}

    def __init__(self):
        """[兼容旧专项] 仅装配旧专项执行桥与私有状态；新执行树使用 TaskBase 和显式上下文。"""
        self.execution = _LegacyExecution(self)
        self.config_locks = {}
        self.context: TaskContext | None = None
        self._stopped_manually = False
        self._log_progress = {}
        self.callbacks = LegacyCallbacks()
        self._user_states: dict[UUID, LegacyUserState] = {}
        self._active_child: TaskExecuteBase | None = None
        self._emulator_instance = None
        self.device = None
        self._game_cleanup_failed = False

    @property
    def emulator_manager(self):
        """[即将移除][兼容旧专项] 仅借用本任务明确收到的 handle。"""
        from app.plugin.base.emulator import EmulatorControl
        from app.task.game import BoundEmulator

        if self.device is not None:
            return (
                BoundEmulator(self.device)
                if isinstance(self.device.control, EmulatorControl)
                else None
            )
        return self._emulator_instance

    @emulator_manager.setter
    def emulator_manager(self, value):
        self._emulator_instance = value

    @property
    def emulator(self):
        """[兼容旧专项] 与插件执行器共享的设备借用属性。"""
        return self.emulator_manager

    def user_state(self, user: TaskUserItem) -> LegacyUserState:
        """[兼容旧专项] 只读取旧专项私有素材；新代码不依赖此状态容器。"""
        return self._user_states.setdefault(user.uid, LegacyUserState())

    def finalize_completion_details(self, script: TaskScriptItem) -> None:
        """[兼容旧专项] 排版已收尾的 LogBox 节点，供本轮完成摘要展示。"""
        from app.core.notify.report import (
            render_aggregate_push_log,
            render_scatter_push_log,
        )
        from app.utils.common.log.patterns import LOG_TYPE_ERROR

        has_uncompleted = any(
            user.info.status in ("异常", "等待") for user in script.users.values()
        )
        for uid, user in script.users.items():
            state = self._user_states.get(uid)
            if state is None or state.push_log_mode == "关闭" or not state.push_log:
                continue
            entries: list[LogEntry] = []
            for item in state.push_log:
                entry = (
                    item if isinstance(item, LogEntry) else LogEntry.from_legacy(item)
                )
                if entry.log_type != LOG_TYPE_ERROR or has_uncompleted:
                    entries.append(entry)
            render = (
                render_aggregate_push_log
                if state.push_log_mode == "汇总"
                else render_scatter_push_log
            )
            user.set_completion_details(tuple(render(entries)))

    @property
    def execution_mode(self) -> TaskMode:
        """[即将移除][兼容旧专项] 将只读查看转换成旧配置模式。"""
        mode = self.task_info.mode
        return TaskMode.SCRIPT_CONFIG if mode == TaskMode.SCRIPT_VIEW else mode

    async def send_notice(
        self, *, level: Literal["info", "warning", "error"], message: str
    ) -> None:
        """[兼容旧专项] 旧专项通知便捷入口；新代码使用所属业务层的既有通知能力。"""
        await Publisher.send(
            id=self.task_info.task_id,
            type=protocol.TASK_NOTICE,
            data=WSTaskNoticeData(level=level, message=message),
        )

    @property
    def task(self):
        """[兼容旧专项] 旧底层 asyncio Task 别名；新执行树通过 TaskBase 生命周期操作。"""
        return self.execution._task

    @property
    def accomplish(self):
        """[兼容旧专项] 旧完成事件别名；新执行器使用自己的 TaskBase.accomplish。"""
        return self.execution.accomplish

    @property
    def stopped_manually(self):
        """[兼容旧专项] 旧停止标记读取；新执行树使用 TaskBase.cancelled。"""
        return (
            self._stopped_manually
            or self.execution.cancelled
            or getattr(getattr(self, "task_info", None), "status", None) == "cancelled"
        )

    @stopped_manually.setter
    def stopped_manually(self, value):
        """[兼容旧专项] 旧停止标记写入；新代码通过 TaskBase.stop() 请求中止。"""
        self._stopped_manually = value
        if value:
            self.execution.request_stop_checks()
        if value and self._active_child is not None:
            self._active_child.stopped_manually = True
            self._active_child._on_finalize_cancel_requested()

    @abstractmethod
    async def main_task(self):
        """[兼容旧专项] 旧专项主流程扩展点；新执行器直接实现 TaskBase.main_task。"""
        ...

    @abstractmethod
    async def final_task(self):
        """[兼容旧专项] 旧专项收尾扩展点；新执行器直接实现 TaskBase.final_task。"""
        ...

    @abstractmethod
    async def on_crash(self, exc):
        """[兼容旧专项] 旧专项异常扩展点；新执行器直接实现 TaskBase.on_crash。"""
        ...

    async def _run_main_task(self):
        """[兼容旧专项] 旧主流程转接名；新代码直接实现 TaskBase.main_task。"""
        await self.main_task()

    async def _finalize_task(self):
        """[兼容旧专项] 旧收尾转接名；新代码直接实现 TaskBase.final_task。"""
        await self.final_task()

    async def _execute_task(self, parent_tg=None):
        """[兼容旧专项] 旧运行入口，parent_tg 仅保留签名；新代码使用 TaskBase.run() 或父层 spawn()。"""
        await self.execution.run()

    async def _run_final_task(self):
        """[兼容旧专项] 等待一次受保护的业务收尾，完整生命周期继续由 TaskBase 管理。"""
        await self.execution._wait_finalizer()

    async def spawn(self, child):
        """[兼容旧专项] 旧子任务上下文转接；新层级通过 TaskBase.spawn() 派发并显式传入上下文。"""
        child.callbacks = self.callbacks
        child._user_states = self._user_states
        child.history = self.history
        if self.context is not None:
            script = getattr(child, "script_info", None)
            user = (
                script.user_list[script.current_index]
                if script is not None and script.current_index >= 0
                else None
            )
            child.context = self.context.with_params(
                user.info.params if user else self.context.params
            )
        script = getattr(self, "script_info", None)
        if script is not None and script.status == "等待":
            await script.set_state(status="运行")
        # shield 中的账号收尾仍属于当前子任务，停止通知要覆盖到它真正结束。
        self._active_child = child
        from app.plugin.base.emulator import EmulatorControl
        from app.task.client import ClientProcess
        from app.task.game import (
            BoundEmulator,
            acquire_configured_device,
            matches_device_binding,
        )

        game_ticket = None
        device = self.device
        try:
            if script is not None:
                from app.core import Config

                config = Config.ScriptConfig.get(script.info.script_id)
                index = script.current_index
                user = script.user_list[index] if index >= 0 else None
                owner = (
                    script_users(config).get(user.info.user_id)
                    if config is not None
                    and user is not None
                    and user.info.user_id != "default"
                    else None
                )
                try:
                    device = None
                    if (
                        self.task_info.mode == TaskMode.AUTO_PROXY
                        and owner is not None
                        and owner._ui_visibility("game", "game_id") != UiVisibility.HIDE
                    ):
                        if owner.game.game_id == "@parent" or matches_device_binding(
                            self.device, owner.game
                        ):
                            device = self.device
                        else:
                            game_ticket, device = await acquire_configured_device(
                                owner,
                                subscriber_id=self.task_info.uid,
                                usage=f"{script.info.name} / {user.info.name}",
                            )
                except Exception as error:
                    if user is None:
                        raise
                    await user.set_state(status="异常")
                    await script.set_log(str(error))
                    from app.task.history_core import record_resource_failure

                    await record_resource_failure(
                        script, user, stage="账号", error=error
                    )
                    return
            child.device = device
            game_manager = getattr(child, "game_manager", None)
            if isinstance(game_manager, ClientProcess):
                game_manager._device = device
            elif isinstance(game_manager, BoundEmulator):
                child.game_manager = (
                    BoundEmulator(device)
                    if device is not None
                    and isinstance(device.control, EmulatorControl)
                    else None
                )
            elif device is not None and hasattr(child, "game_manager"):
                child.game_manager = (
                    BoundEmulator(device)
                    if isinstance(device.control, EmulatorControl)
                    else ClientProcess(device)
                )
            await self.execution.spawn(child.execution)
        finally:
            try:
                if game_ticket is not None:
                    from app.core import GameManager

                    try:
                        await wait_until_settled(
                            asyncio.create_task(GameManager.unsubscribe(game_ticket))
                        )
                    except Exception as error:
                        self._game_cleanup_failed = True
                        await script.append_log(f"账号游戏资源收尾失败：{error}\n")
            finally:
                self._active_child = None

    def execute(self):
        """[兼容旧专项] 旧启动方法名；新顶层执行器使用 TaskBase.start()。"""
        self.execution.start()

    async def stop(self):
        """[兼容旧专项] 旧停止接口；新执行器直接使用 TaskBase.stop()。"""
        self.stopped_manually = True
        self._on_finalize_cancel_requested()
        await self.execution.stop()

    def _on_finalize_cancel_requested(self):
        """[兼容旧专项] 旧专项取消钩子；新执行树在所属层响应取消并由 final_task 收尾。"""
        pass

    def is_log_stalled(self, latest_time, minutes, key="default"):
        """[兼容旧专项] 旧专项日志停滞判断；新执行树的超时策略归相应业务层。"""
        now = time.monotonic()
        previous, since = self._log_progress.get(key, (None, now))
        if previous != latest_time:
            since = now
        self._log_progress[key] = (latest_time, since)
        return now - since > minutes * 60
