"""L2：按任务根的托管快照派发；内建专项交 manager，插件继续 L3/L4。"""

from __future__ import annotations

import asyncio
import sys
import time
from contextlib import ExitStack, asynccontextmanager
from datetime import datetime, timedelta, timezone
from contextvars import Context, copy_context
from pathlib import Path
from typing import TYPE_CHECKING

from app.config import LockTicket
from app.core import ChangeGate, Config, Notify, Publisher
from app.core.background_tasks import wait_until_settled
from app.core.ws import protocol
from app.execution_session import WorkerLaunchSpec, run_remote_script, sessions
from app.execution_session.admission import (
    check_declared_reason,
    query_task_reason,
    reason_message,
)
from app.execution_session.errors import SessionCleanupUnconfirmed
from app.execution_session.protocol import STOP_GRACE_SECONDS
from app.models.config import ScriptEntry
from app.models.schema import WSTaskCompletedData, WSTaskNoticeData, scheduler_tree
from app.models.script_access import script_users
from app.models.task import (
    TaskItem,
    TaskMode,
    TaskScriptItem,
    TaskTriggerReason,
    current_task_info,
)
from app.plugin.base.game import DeviceHandle
from app.services import execute_script_task
from app.services.common.custom_script import custom_script_scope
from app.task.context import TaskContext
from app.task.game import acquire_configured_device
from app.task.history_core import TaskHistorySession, record_resource_failure
from app.task.lifecycle import TaskBase
from app.task.script_update import ScriptRecoverySession
from app.utils import get_logger
from app.utils.common.fluxdown_cli import FluxdownCancelUnconfirmed
from app.utils.common.power import task_idle_hold
from app.utils.contracts.power import PowerSignal

if TYPE_CHECKING:
    from collections.abc import Iterator

    from app.core.notify.coordinator import TaskReportCoordinator
    from app.core.task_manager import _TaskManager
    from app.execution_session.manager import SessionWorkPlan
    from app.models.config import ScriptConfigType
    from app.models.task import TaskExecuteBase
    from app.task.user_expander import UserExpander
    from app.utils.common.process.scope import TaskProcessScope

logger = get_logger("任务调度")


class ScriptExpander(TaskBase):
    def __init__(self, info: TaskItem, dispatcher: _TaskManager) -> None:
        """绑定 L2 任务与调度器，建立历史、恢复和预下载会话，并初始化新旧专项执行与锁状态。"""
        super().__init__()
        self.task_info = info
        self.skip_countdown = asyncio.Event()
        self.target_id: str | None = None
        self.dispatcher = dispatcher
        self.context = TaskContext()
        self._manager: TaskExecuteBase | None = None
        self._plugin: UserExpander | None = None
        self._plugin_process_scope: TaskProcessScope | None = None
        self._plugin_context: Context | None = None
        self._plugin_stop_checks: asyncio.Task | None = None
        self._remote_stop = asyncio.Event()
        self._script_ticket: LockTicket | None = None
        self._script_config: ScriptConfigType | None = None
        self._game_ticket: LockTicket | None = None
        self._device: DeviceHandle | None = None
        self._started_at = time.perf_counter()
        self.history = TaskHistorySession(info)
        self.stop_requested = False
        # L2 持有恢复事件与汇总；TODO(脚本更新迁移)：旧 manager 的检查、安装和恢复也统一上移至此层。
        self._recovery = ScriptRecoverySession(info)
        self.report_coordinator: TaskReportCoordinator | None = None
        self._callback_failed = False
        self._queue_accounts_unavailable = False
        self._release_session_work: SessionWorkPlan | None = None
        from app.task.prefetch import PrefetchSession

        self._prefetch = PrefetchSession(info, dispatcher.manager_factories)

    def session_scripts(self) -> Iterator[TaskScriptItem]:
        return (
            script
            for script in self.task_info.script_list
            if self.task_info.scheduled_this_run(script)
            and not (script._missing_queue_users and not script.users)
        )

    def reserve_session_work(self) -> None:
        self._release_session_work = sessions.reserve_work(
            script.info.execution_session for script in self.session_scripts()
        )

    def release_session_work(self) -> None:
        if self._release_session_work is not None:
            self._release_session_work()
            self._release_session_work = None

    async def run(self) -> None:
        if self.task_info.info.mode == TaskMode.AUTO_PROXY:
            with task_idle_hold():
                await super().run()
        else:
            await super().run()

    async def stop(self) -> None:
        """先确认插件更新停写及原生配置保存，再取消任务并等待级联收尾。"""
        self.stop_requested = True
        if self.running:
            # 停写检查期间也不再派发下一项。
            self.cancelled = True
        # 与主桌面一样，等当前配置提交释放入口再开始停写检查。若持锁任务
        # 自身在等停止信号，仍通过独立通道唤醒它，沿用执行器的取消等待时限。
        wake = asyncio.get_running_loop().call_later(
            STOP_GRACE_SECONDS, self._remote_stop.set
        )
        try:
            await self.task_info.set_state(status="cancelled")
        finally:
            wake.cancel()
            self._remote_stop.set()
        if (scope := self._plugin_process_scope) is not None:
            if self._plugin_stop_checks is None:
                self._plugin_stop_checks = asyncio.create_task(
                    scope.run_checks(), context=self._plugin_context
                )
            await asyncio.shield(self._plugin_stop_checks)
        if self._manager is not None:
            self._manager.stopped_manually = True
            self._manager._on_finalize_cancel_requested()
        await super().stop()

    async def main_task(self) -> None:
        """建立整次任务的遥测与安装恢复作用域，在其中执行 L2 调度主流程。"""
        from app.services import telemetry

        info = self.task_info
        task_token = current_task_info.set(info)
        try:
            with telemetry.observe_span(
                name="AUTO-MAS task",
                op="auto_mas.task.run",
                attributes={
                    "mode": info.mode,
                    "trigger": telemetry.task_trigger_category(info.info.trigger),
                },
                force_transaction=True,
            ):
                with self._recovery.bind():
                    await self._run_task()
        finally:
            current_task_info.reset(task_token)

    async def _wait_for_countdown(self, seconds: int) -> None:
        info = self.task_info
        # L1 已受理本轮。截止时间只供任务树展示，实际等待用单调时钟。
        deadline = asyncio.get_running_loop().time() + seconds
        info.current.countdown_deadline = datetime.now(timezone.utc) + timedelta(
            seconds=seconds
        )
        try:
            await info.commit()
            try:
                async with asyncio.timeout_at(deadline):
                    await self.skip_countdown.wait()
            except TimeoutError:
                pass
        finally:
            info.current.countdown_deadline = None
            await info.commit()
        if self.cancelled or self.stop_requested:
            raise asyncio.CancelledError

    async def _run_task(self) -> None:
        """启动任务公共准备与预下载，依次调度脚本节点，并根据执行结果设置本次任务状态。"""
        info = self.task_info
        if (
            info.mode == TaskMode.AUTO_PROXY
            and info.info.trigger != TaskTriggerReason.MANUAL
            and (seconds := Config.setting.Function.AutoStartCountdown)
        ):
            await self._wait_for_countdown(seconds)
        await info.set_state(status="running")
        if info.mode == TaskMode.AUTO_PROXY:
            if (info.execution.script_before or info.execution.script_after) and any(
                script.info.execution_session.kind != "main"
                for script in info.script_list
            ):
                await Publisher.send(
                    id=info.task_id,
                    type=protocol.TASK_NOTICE,
                    data=WSTaskNoticeData(
                        level="warning",
                        message="队列前后脚本仍在主桌面运行，请确认设置。",
                    ),
                )

            coordinator = Notify.create_task_report_coordinator(info)
            self.report_coordinator = coordinator
        await self._run_extra_script(info.execution.script_before, "队列运行前脚本")
        await self._prefetch.start()
        skipped_invalid_scope = False
        has_runnable_accounts = False
        for index, script in enumerate(info.script_list):
            if self.cancelled:
                raise asyncio.CancelledError
            await info.set_current_index(index)
            if not info.scheduled_this_run(script):
                await script.set_state(status="跳过")
                continue
            if script._missing_queue_users:
                reason = (
                    f"指定账号中有 {script._missing_queue_users} 个已不存在"
                    if script.users
                    else "指定账号已全部失效，跳过该托管"
                )
                await script.set_log(reason)
                await Publisher.send(
                    id=info.task_id,
                    type=protocol.TASK_NOTICE,
                    data=WSTaskNoticeData(
                        level="warning", message=f"{script.name}：{reason}"
                    ),
                )
                if not script.users:
                    skipped_invalid_scope = True
                    await script.set_state(status="跳过")
                    continue
            with Notify.task_notification_batch(
                task_id=info.task_id, coordinator=self.report_coordinator
            ):
                await self._run_script(script)
            if self._has_runnable_accounts(script):
                has_runnable_accounts = True
            elif script._queue_user_scope:
                skipped_invalid_scope = True
        self._queue_accounts_unavailable = (
            skipped_invalid_scope and not has_runnable_accounts
        )
        # 附加脚本属于可中止的业务流程，直接 await，停止时不启动后续动作。
        await self._run_extra_script(info.execution.script_after, "队列运行后脚本")
        if self.cancelled:
            raise asyncio.CancelledError
        await info.set_state(
            status="error"
            if self._callback_failed
            or any(s.status == "异常" for s in info.scripts.values())
            else "success"
        )

    @staticmethod
    def _check_accounts_after_device_failure(
        script: TaskScriptItem, config: ScriptConfigType, expander: type[UserExpander]
    ) -> None:
        """设备准备失败时 L3 尚未启动，在托管锁内按插件规则复核指定账号。"""
        if not script._queue_user_scope or script._plugin_has_admitted_user is not None:
            return
        try:
            probe = expander(script, config, device=None)
            probe.report_account_admission(
                any(
                    (account := probe.resolve_user(user)) is not None
                    and probe.can_run_user(account)
                    for user in script.users.values()
                )
            )
        except Exception:
            # 保留原设备异常，无法确认有可执行账号时不触发电源操作。
            logger.exception("设备准备失败后无法复核指定账号")
            script._plugin_has_admitted_user = False

    def _has_runnable_accounts(self, script: TaskScriptItem) -> bool:
        """结算本轮托管账号；未上报准入的指定名单按当前配置复核。"""
        admission = script._plugin_has_admitted_user
        if admission is not None:
            return admission
        if not script._queue_user_scope:
            return bool(script.users)

        # 预检、资源准备或旧管理器可能在筛号前退出，留下受理时的历史账号。
        config = Config.ScriptConfig.get(script.script_id)
        if config is None or (
            script._config_ref is not None and script._config_ref() is not config
        ):
            return False

        from app.task.user_expander import can_run_task_user, resolve_task_user

        accounts = script_users(config)
        return any(
            (account := resolve_task_user(accounts, user)) is not None
            and can_run_task_user(account, self.task_info.mode)
            for user in script.users.values()
        )

    async def _run_extra_script(self, path: Path | None, label: str) -> None:
        """按受理快照复用基础脚本执行器；调度台提示与输出由执行器统一上报，取消向上传播。"""
        if self.cancelled:
            raise asyncio.CancelledError
        if path is None:
            return
        scope_token = custom_script_scope.set("queue")
        try:
            await execute_script_task(path, label)
        finally:
            custom_script_scope.reset(scope_token)

    async def _run_script(self, script: TaskScriptItem) -> None:
        """确认专项配置身份并取得所需锁，复查预下载后选择插件 L3 或旧管理器执行，结束时释放资源并记录历史。"""
        from app.services import telemetry
        from app.task.user_expander import _automatic_task_config

        config_scope = ExitStack()
        entry: ScriptConfigType
        # 插件路径从解析执行对象起、到进入 L3 为止都还没有账号开始；这段失败按托管级检查失败处理。
        pre_dispatch_failed = False
        resource_preparation_failed = False
        pending_plan = self._release_session_work
        target = script.info.execution_session

        def leave_pending() -> None:
            nonlocal pending_plan
            if pending_plan is not None:
                pending_plan.dequeue(target)
                pending_plan = None

        lease = None
        try:
            candidate: ScriptConfigType | None = Config.ScriptConfig.get(
                script.script_id
            )
            if candidate is None or (
                script._config_ref is not None and script._config_ref() is not candidate
            ):
                raise ValueError("托管配置已删除或替换")
            entry = candidate
            await script.set_current_index(-1)
            await script.set_state(status="等待")
            if Config.ScriptConfig.get(script.script_id) is not entry:
                raise ValueError("托管配置已删除或替换")
            with telemetry.observe_script_run(
                self.task_info,
                script,
                mode=self.task_info.mode,
            ):
                # 插件接入位置：真实解析器在托管锁内接收当前配置，提供 L3 与模式能力。
                plugin = None
                if target.kind != "main":
                    pre_dispatch_failed = True
                    if (
                        not isinstance(entry, ScriptEntry)
                        or self.dispatcher.plugin_expander is None
                    ):
                        raise ValueError("该托管仅支持主桌面")
                    if reason := await query_task_reason(entry, target):
                        raise ValueError(reason_message(reason))
                    # 会话登录可能需人工确认，等待期间不持托管 X 锁。
                    try:
                        lease = await sessions.acquire_session_lease(
                            target,
                            task_name=script.info.name,
                            on_task_reserved=leave_pending,
                        )
                    except SessionCleanupUnconfirmed as error:
                        raise ValueError(
                            f"执行会话的上一次收尾未确认（{error}），未派发任务。请检查会话状态后重试。"
                        ) from error
                if self.dispatcher.plugin_expander is not None:
                    last_wait_message = None
                    while True:
                        candidate = Config.ScriptConfig.get(script.script_id)
                        if candidate is None or (
                            script._config_ref is not None
                            and script._config_ref() is not candidate
                        ):
                            raise ValueError("托管配置已删除或替换")
                        ticket = await candidate.try_lock_x(cascade=False)
                        if ticket is not None:
                            self._script_ticket = ticket
                            self._script_config = candidate
                            entry = candidate
                            break
                        holders = self.dispatcher.describe_lock_holders(
                            candidate, cascade=False
                        )
                        name = (
                            candidate.info.name
                            if isinstance(candidate, ScriptEntry)
                            else candidate.Info.Name
                        )
                        message = (
                            f"等待托管配置「{name}」的 X 锁，当前占用：{holders}。"
                        )
                        if message != last_wait_message:
                            script.current.log = script.current.log + message + "\n"
                            await script.commit()
                            last_wait_message = message
                        await asyncio.sleep(1)
                    if Config.ScriptConfig.get(script.script_id) is not entry:
                        raise ValueError("托管配置已删除或替换")
                    pre_dispatch_failed = True
                    # 在锁内先进入配置作用域，覆盖准备、工厂构造以及 L3/L4 收尾。
                    config_scope.enter_context(
                        _automatic_task_config(entry, self.task_info.mode)
                    )
                    from app.core import Plugin
                    from app.plugin.errors import PluginPrecheckError

                    if lease is not None:
                        with Plugin.execution_adapter(entry) as (decl, module):
                            if reason := await check_declared_reason(
                                entry, target, decl
                            ):
                                raise ValueError(reason_message(reason))
                            paths = await self._prefetch.prepare(script, entry)
                            spec = WorkerLaunchSpec(
                                python=Path(sys.executable),
                                source_root=Config.source_path,
                                work_path=Config.work_path,
                                data_path=Config.data_path / str(entry.uid),
                                cwd=Config.work_path,
                                downloads=tuple(Path(p) for p in paths.values()),
                            )
                            async with self._plugin_scope() as scope:
                                if self.cancelled or scope.requested:
                                    raise asyncio.CancelledError
                                if decl.execution_session_prepare is not None:
                                    from app.services.common.update.prefetch import (
                                        prefetch_paths,
                                    )

                                    # 预下载引用仍由本 L2 持有；主端准备阶段只用本轮副本。
                                    token = prefetch_paths.set(dict(paths))
                                    try:
                                        await decl.execution_session_prepare(
                                            script, entry
                                        )
                                    finally:
                                        prefetch_paths.reset(token)
                                # 停止检查可能先于任务取消结束；此时不能再派发子执行器。
                                if self.cancelled or scope.requested:
                                    raise asyncio.CancelledError
                                await run_remote_script(
                                    lease,
                                    script,
                                    entry,
                                    module,
                                    spec,
                                    stop=self._remote_stop,
                                )
                        return
                    declaration = Plugin.script_decl(entry)
                    if declaration is not None:
                        if self.task_info.mode not in declaration.supported_modes:
                            raise PluginPrecheckError("该插件不支持当前执行模式")
                        await self._prefetch.prepare(script, entry)
                        if self.task_info.mode == TaskMode.AUTO_PROXY:
                            try:
                                await self._subscribe_device(script, entry)
                            except Exception:
                                resource_preparation_failed = True
                                self._check_accounts_after_device_failure(
                                    script, entry, declaration.expander_class
                                )
                                raise
                    plugin = self.dispatcher.plugin_expander(
                        script, entry, device=self._device
                    )
                    if plugin is None:
                        pre_dispatch_failed = False
                        # 旧 manager 自持递归锁，必须先归还探测锁，不能叠加持锁等待。
                        await self._release_script_lock()
                if plugin is not None:
                    from app.task.user_expander import UserExpander

                    if (
                        not isinstance(plugin, UserExpander)
                        or plugin.script_info is not script
                        or plugin.script_config is not entry
                    ):
                        raise TypeError("插件必须绑定当前托管运行节点及已锁配置")
                    if declaration is None:
                        raise PluginPrecheckError("托管所属插件当前不可用")
                    plugin.context = self.context.with_params(script.info.params)
                    plugin.history = self.history
                    self._plugin = plugin
                    pre_dispatch_failed = False
                    await self._run_plugin(plugin)
                    # L3 的异常由生命周期接住；停写未确认同旧专项一样中止整个队列。
                    if isinstance(plugin.error, FluxdownCancelUnconfirmed):
                        raise plugin.error
                    if self.cancelled:
                        raise asyncio.CancelledError
                else:
                    if Config.ScriptConfig.get(script.script_id) is not entry:
                        raise ValueError("托管配置已删除或替换")
                    factory = self.dispatcher.manager_factories.get(type(entry))
                    manager = factory(script) if factory is not None else None
                    if manager is None:
                        raise ValueError("该托管没有内建执行能力")
                    self._manager = manager
                    manager.history = self.history

                    async def after_lock(locked_config):
                        """在旧专项取得配置锁后复查并等待预下载，将任务参数和 URL 路径映射绑定到专项运行上下文。"""
                        paths = await self._prefetch.prepare(script, locked_config)
                        if self.task_info.mode == TaskMode.AUTO_PROXY:
                            await self._subscribe_device(script, locked_config)
                        manager.device = self._device
                        manager.context = self.context.with_params(script.info.params)
                        from app.services.common.update.prefetch import (
                            prefetch_paths,
                        )

                        prefetch_paths.set(paths)

                    manager.after_config_lock = after_lock
                    manager.context = self.context.with_params(script.info.params)
                    script._manager_controls_users = True
                    # 旧 manager 自行持锁、展开用户、执行和收尾；L2 不再重复这些操作。
                    try:
                        from app.services.common.update.prefetch import prefetch_paths

                        # 锁后回调在 manager 的同一执行 Task 中设置，L4 参数保持原有隔离。
                        token = prefetch_paths.set({})
                        try:
                            await manager._execute_task()
                            if isinstance(
                                manager.execution.error, FluxdownCancelUnconfirmed
                            ):
                                raise manager.execution.error
                        finally:
                            prefetch_paths.reset(token)
                    finally:
                        await manager.callbacks.close()
                        self._callback_failed |= bool(manager.callbacks.errors)
                        if self.task_info.mode == TaskMode.AUTO_PROXY:
                            manager.finalize_completion_details(script)
                if any("异常" in u.status for u in script.users.values()):
                    await script.set_state(status="异常")
        except FluxdownCancelUnconfirmed:
            await script.set_state(status="异常")
            raise
        except asyncio.CancelledError:
            await script.set_state(status="已取消")
            raise
        except Exception as error:
            await script.set_log(str(error))
            await script.set_state(status="异常")
            await Publisher.send(
                id=self.task_info.task_id,
                type=protocol.TASK_NOTICE,
                data=WSTaskNoticeData(level="error", message=str(error)),
            )
            if pre_dispatch_failed:
                # 同旧专项托管级检查失败：一个账号都没开始，账号记「异常」，不留在「等待」。
                for user in script.user_list:
                    if user.status == "等待":
                        await user.set_state(status="异常")
                        if resource_preparation_failed:
                            await record_resource_failure(
                                script, user, stage="托管", error=error
                            )
        finally:
            try:
                await wait_until_settled(
                    asyncio.create_task(self._release_game_resource(script))
                )
            finally:
                try:
                    await self._release_script_lock()
                finally:
                    try:
                        if lease is not None:
                            lease.release()
                        # 预检失败也离开等待；取得占用后失败不再减少后续同目标项。
                        leave_pending()
                    finally:
                        config_scope.close()
            self._manager = None
            self._plugin = None
            script._manager_controls_users = False

    async def _subscribe_device(
        self, script: TaskScriptItem, config: ScriptConfigType
    ) -> None:
        """在托管配置锁内订阅设备，资源由 L2 统一归还。"""
        self._game_ticket, self._device = await acquire_configured_device(
            config,
            subscriber_id=self.task_info.uid,
            usage=script.info.name,
        )

    async def _release_game_resource(self, script: TaskScriptItem) -> None:
        from app.core import GameManager

        ticket = self._game_ticket
        self._game_ticket = None
        self._device = None
        if ticket is not None:
            try:
                await GameManager.unsubscribe(ticket)
            except Exception as error:
                await script.append_log(f"托管游戏资源收尾失败：{error}\n")
                await script.set_state(status="异常")

    async def _run_plugin(self, plugin: UserExpander) -> None:
        """为插件运行登记独立进程归属与停止确认，沿当前持锁协程执行完整 L3 生命周期。"""
        from app.task.user_expander import _automatic_task_config

        with _automatic_task_config(plugin.script_config, self.task_info.mode):
            async with self._plugin_scope():
                await self.spawn(plugin)

    @asynccontextmanager
    async def _plugin_scope(self):
        """主进程准备与插件执行共用进程监管、停止检查及确认收尾。"""
        from app.utils.common.process.scope import (
            TaskProcessScope,
            current_process_scope,
        )

        scope = TaskProcessScope()
        scope.add_check("update", scope.stop_updates, timeout=30)
        # 外部请求只发起停止。检查沿用本轮 L2 已取得的托管锁和任务作用域。
        self._plugin_context = copy_context()
        self._plugin_process_scope = scope
        self._plugin_stop_checks = None
        token = current_process_scope.set(scope)
        try:
            yield scope
        finally:
            try:
                try:
                    await wait_until_settled(asyncio.create_task(scope.force_close()))
                finally:
                    # 作用域由本层建立，结束标记也由本层置位（同旧专项根的
                    # _stop_after_checks）：等它的预约释放、安装锁、进程退出
                    # 观察者都只认 finished，正常、停止、异常三条路都不能漏。
                    self._finish_plugin_scope(scope)
            finally:
                current_process_scope.reset(token)
                self._plugin_process_scope = None
                self._plugin_context = None

    @staticmethod
    def _finish_plugin_scope(scope) -> None:
        """强制清理后收束作用域：停止时取消残留的作用域内异步工作，再置结束标记。"""
        from app.utils.common.process.scope import current_process_scope

        try:
            if scope.requested:
                keep = {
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
        finally:
            scope.finished.set()

    async def _release_script_lock(self) -> None:
        if self._script_ticket is not None:
            assert self._script_config is not None
            await self._script_config.unlock(self._script_ticket)
            self._script_ticket = None
            self._script_config = None

    async def on_crash(self, exc: BaseException) -> None:
        try:
            await self.task_info.set_state(status="error")
            await Publisher.send(
                id=self.task_info.task_id,
                type=protocol.TASK_NOTICE,
                data=WSTaskNoticeData(level="error", message=str(exc)),
            )
        except Exception as failure:
            await super().on_crash(failure)
        await super().on_crash(exc)

    async def final_task(self) -> None:
        """释放本次预下载和配置锁，结算取消或异常状态，完成恢复汇总、历史、通知及任务耗时记录。"""
        try:
            try:
                await self._prefetch.close()
            except FluxdownCancelUnconfirmed as error:
                # 未确认停写必须保持为错误，但重复看到同一个失败不应
                # 中断历史收尾和 TASK_COMPLETED 发布，也不重复发送通知。
                if not isinstance(self.error, FluxdownCancelUnconfirmed):
                    self.error = error
                    await self.on_crash(error)
        finally:
            await self._release_script_lock()
        info = self.task_info
        if isinstance(self.error, FluxdownCancelUnconfirmed):
            await info.set_state(status="error")
        elif self.cancelled:
            await info.set_state(status="cancelled")
        elif self.error:
            await info.set_state(status="error")
        await self._recovery.publish_recovery_summary()
        if self.report_coordinator is not None:
            self.report_coordinator.finish()
        self.release_session_work()
        if (
            not self.cancelled
            and self.error is None
            and info.mode == TaskMode.AUTO_PROXY
            and ChangeGate.accepting
            and info.execution.after_accomplish != PowerSignal.NO_ACTION
        ):
            if self._queue_accounts_unavailable:
                await Publisher.send(
                    id=info.task_id,
                    type=protocol.TASK_NOTICE,
                    data=WSTaskNoticeData(
                        level="warning",
                        message="本轮指定账号已全部失效，无可运行账号，跳过完成后电源操作",
                    ),
                )
            else:
                from app.core import Power

                # 封口时丢弃本轮电源意图，撤销变更后也不应补发。
                try:
                    await sessions.settle_idle()
                except SessionCleanupUnconfirmed as error:
                    # 不能跳过 TASK_COMPLETED 和运行耗时登记；仅阻止电源动作。
                    self.error = error
                    await info.set_state(status="error")
                    await Publisher.send(
                        id=info.task_id,
                        type=protocol.TASK_NOTICE,
                        data=WSTaskNoticeData(
                            level="error",
                            message="未能确认桌面分身已注销，已跳过任务完成后的电源操作。",
                        ),
                    )
                else:
                    await Power.set_signal(
                        info.execution.after_accomplish,
                        overwrite=False,
                        delay=info.execution.after_accomplish_delay * 60,
                    )

        await Publisher.send(
            id=info.task_id,
            type=protocol.TASK_COMPLETED,
            data=WSTaskCompletedData.model_validate(
                {
                    "result": info.info.result,
                    "outcome": info.status,
                    "error": str(self.error) if self.error else None,
                    "task": scheduler_tree(info, info.get_update()),
                }
            ),
        )
        from app.services import telemetry

        attrs = {
            "mode": info.mode,
            "trigger": telemetry.task_trigger_category(info.info.trigger),
            "outcome": info.status,
        }
        telemetry.record_count("auto_mas.task.runs", attributes=attrs)
        telemetry.record_distribution(
            "auto_mas.task.duration",
            (time.perf_counter() - self._started_at) * 1000,
            unit="millisecond",
            attributes=attrs,
        )
