"""L1 任务受理、运行登记、查询与终态留存。"""

from __future__ import annotations

import asyncio
import json
import time
from collections import OrderedDict, deque
from collections.abc import Iterable, Iterator, Mapping
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal, Protocol
from uuid import UUID
from weakref import ref

from blinker import Signal
from pydantic import TypeAdapter

from app.config import ConfigEntry, ConfigNode, config_manager
from app.core import Config, Publisher
from app.core.change_drain import ChangeGate
from app.core.ws import protocol
from app.execution_session import ExecutionSessionSpec, sessions
from app.execution_session.types import ExecutionSessionFallback
from app.models.config import ScriptEntry, UserEntry
from app.models.schema import (
    SchedulerSessionHint,
    TaskFinishedSnapshot,
    TaskFinishedSnapshotItem,
    TaskRequirements,
    TaskRuntimeSnapshot,
    TaskRuntimeSnapshotItem,
    TaskSelectionNode,
    TaskStatusOut,
    TaskTreeData,
    WSTaskCreatedData,
    WSTaskScriptIdentityData,
    scheduler_tree,
)
from app.models.script_access import script_users
from app.models.task import (
    NativeConfigStopAction,
    TaskItem,
    TaskMode,
    TaskScriptItem,
    TaskTriggerReason,
    TaskUserItem,
)
from app.task.registration import ManagerFactory
from app.task.script_expander import ScriptExpander
from app.task.selection import (
    current_schedule_day,
    effective_queue_entries,
    resolve_saved_queue_users,
)
from app.utils import get_logger
from app.utils.contracts.power import PowerSignal
from app.utils.remote_origin import (
    REMOTE_RESTART_QUEUE_UNAVAILABLE,
    remote_restart_unavailable,
)

logger = get_logger("任务调度")
_selection = TypeAdapter(dict[int, TaskSelectionNode])
_RECENT_ANALYSIS_BYTES = 16 * 1024 * 1024
FINISHED_LOG_MAX_CHARS = 200_000


type TemporarySessions = Mapping[UUID, tuple[UUID, ExecutionSessionSpec]]


@dataclass
class _RecentTask:
    ended_at: float
    tree: dict[str, Any]
    finished_at: str
    analysis_sizes: dict[tuple[str, str], int]


if TYPE_CHECKING:
    from app.models.config import QueueConfig, ScriptConfigType
    from app.models.task import TaskScriptItem
    from app.plugin.base.game import DeviceHandle
    from app.task.user_expander import UserExpander


class PluginExpander(Protocol):
    def __call__(
        self,
        script: TaskScriptItem,
        config: ScriptConfigType,
        *,
        device: DeviceHandle | None,
    ) -> UserExpander | None: ...


def script_config_name(entry: ScriptConfigType) -> str:
    return entry.info.name if isinstance(entry, ScriptEntry) else entry.Info.Name


class CycleScheduleChanged(RuntimeError):
    """扫描判到期后、受理前循环排期已被改到未来；本次不派发，按新排期等待。"""


class _TaskManager:
    task_ended: Signal = Signal()
    # 宿主确认完全空闲时补发的一次通知：一是「停止全部」屏障解除后，二是创建窗口
    # 关闭后（唯一的任务在创建期间被单独停止）。两种情况下期间的 task_ended 都会被
    # 订阅者判为不空闲，需要在这里补一次，而不是重发 task_ended。
    all_stopped: Signal = Signal()

    @property
    def idle(self) -> bool:
        """真实执行器与受理流程均已结束，且不处于停止全部阶段。"""
        return not self._running and not self._creating and not self._stopping_all

    def __init__(self, *, plugin_expander: PluginExpander | None = None) -> None:
        """初始化执行能力、运行登记、终态缓存，以及创建与停止全部的同步状态。"""
        self.plugin_expander = plugin_expander
        self.manager_factories: Mapping[type[ConfigEntry], ManagerFactory | None] = (
            MappingProxyType({})
        )
        self._factories_bound = False
        self._running: dict[UUID, ScriptExpander] = {}
        self._recent: OrderedDict[UUID, _RecentTask] = OrderedDict()
        self._finishing: set[UUID] = set()
        # 运行时没有连接的客户端（如远程网页）靠它补看最近几次运行的最终日志。
        self._finished: deque[TaskFinishedSnapshotItem] = deque(maxlen=10)
        self._stopping_all = False
        self._creating = 0
        # 创建窗口内确实有任务结束过（结束通知会被订阅者判为不空闲而略过）。
        # 只有它为真时才在计数归零后补空闲通知，单纯受理跳过不算任务结束。
        self._ended_in_creation = False
        self._creation_idle = asyncio.Event()
        self._creation_idle.set()
        self._stop_task: asyncio.Task[None] | None = None
        self._all_stopped_tasks: set[asyncio.Task[None]] = set()
        ScriptExpander.ended.connect(self.drop)

    def bind_manager_factories(
        self, factories: Mapping[type[ConfigEntry], ManagerFactory | None]
    ) -> None:
        """[兼容旧专项] 仅供现有宿主绑定旧 manager 工厂；新插件执行能力接入 L3/L4。

        复制为只读映射，且只允许装配一次，避免执行期间更换旧专项分派规则。
        """
        if self._factories_bound:
            raise RuntimeError("专项工厂只能在宿主装配时绑定一次")
        self.manager_factories = MappingProxyType(dict(factories))
        self._factories_bound = True

    @property
    def task_info(self) -> Mapping[UUID, TaskItem]:
        """[兼容旧调用方] 旧运行表视图；新查询使用 get_task() 或 get_runtime_snapshot()。

        映射结构只读，值仍是当前任务模型。
        """
        return MappingProxyType(
            {uid: run.task_info for uid, run in self._running.items()}
        )

    @property
    def task_handler(self) -> dict[UUID, ScriptExpander]:
        """[兼容旧调用方] 旧执行器表视图；新代码通过 stop() 和任务查询接口操作。

        返回字典副本，修改字典不会改变内部登记。
        """
        return dict(self._running)

    def _check_accepting(self) -> None:
        """创建前检查停止全部、电源倒计时，并确认宿主已提供执行能力。"""
        from app.core import Power

        ChangeGate.check_accepting()
        if self._stopping_all:
            raise RuntimeError("正在停止全部任务，暂不接受新任务")
        if Power.power_task is not None:
            raise RuntimeError("电源任务已进入倒计时，本次任务不再创建")
        if not self._factories_bound and self.plugin_expander is None:
            raise RuntimeError("宿主尚未绑定专项执行工厂")

    async def start(
        self,
        mode: TaskMode,
        tasks: TaskRequirements,
        *,
        trigger: TaskTriggerReason = TaskTriggerReason.MANUAL,
        background_task_id: UUID | None = None,
        temporary_sessions: TemporarySessions | None = None,
    ) -> UUID:
        """L1：在配置事务内校验单入口要求、固定本轮清单并提交触发时间。

        仅成功受理后登记任务、发送通知并启动 L2；事务失败不记时。创建计数覆盖
        等待和登记过程，成功、异常和取消都会结清停止全部的屏障。
        """
        self._check_accepting()
        mode, trigger = TaskMode(mode), TaskTriggerReason(trigger)
        raw = {key: value for key, value in tasks.items()}
        TaskSelectionNode.validate_indices(raw)
        if len(raw) != 1:
            raise ValueError("一次任务必须且只能指定一个顶层入口")
        node = _selection.validate_python(raw)[0]
        original_day = current_schedule_day() if temporary_sessions is None else None
        run: ScriptExpander | None = None
        queue: QueueConfig | None = None

        def select(
            selected: Mapping[int, TaskSelectionNode], available: Iterable[UUID]
        ) -> Iterator[TaskSelectionNode]:
            """展开空选择，或沿原序列单向匹配非空选择，保持顺序及出现次数。"""
            # 空选择展开全部；非空选择沿配置序列单向匹配，拒绝逆序和超额重复。
            remaining = iter(available)
            if not selected:
                yield from (TaskSelectionNode(uid=str(uid)) for uid in remaining)
                return
            for node in selected.values():
                uid = UUID(node.uid)
                for candidate in remaining:
                    if candidate == uid:
                        yield node
                        break
                else:
                    raise ValueError(f"选择项不存在、次数超出或顺序不符：{node.uid}")

        # 最终准入与计数之间不能让出事件循环，否则封口可能漏掉本次创建。
        self._check_accepting()
        sealed_at_start = sessions.sealed
        self._creating += 1
        self._creation_idle.clear()
        try:
            # 校验与建树在同一短事务完成；不再维护另一套中间规格。
            async with config_manager.transaction():
                session = mode in (
                    TaskMode.SCRIPT_CONFIG,
                    TaskMode.SCRIPT_VIEW,
                )
                if session and temporary_sessions is not None:
                    raise ValueError("原生配置和查看仅支持主桌面，不接受临时执行会话")
                if session and len(node.children) != 1:
                    raise ValueError(
                        "配置和查看会话必须指定一个托管及一个用户或 default"
                    )
                queue_id = None if session or node.uid == "-" else UUID(node.uid)
                queue = Config.QueueConfig.get(queue_id) if queue_id else None
                if queue_id and queue is None:
                    raise ValueError(f"队列不存在：{queue_id}")
                # 空选择原本表示全选；临时请求在正式受理前重新核对已选范围，
                # 不能生成空运行或默默运行队列的一部分。普通定时/循环队列语义不变。
                day = original_day or current_schedule_day()
                prepared = None
                if temporary_sessions is not None:
                    from app.task.runtime.temporary import (
                        PreparedTemporarySessions,
                    )

                    if not temporary_sessions:
                        raise ValueError("临时启动没有本轮可执行的托管")
                    if isinstance(temporary_sessions, PreparedTemporarySessions):
                        # 事务内只复核预览范围；能力复查仍只针对实际选中项。
                        temporary_sessions.validate(day=day)
                        prepared = temporary_sessions
                    elif queue is not None:
                        expected = {
                            uid: sid for uid, (sid, _) in temporary_sessions.items()
                        }
                        # 本地多用户总是整队；分身允许用户仅确认其中几项。
                        whole_queue = any(
                            target.kind == "local_user"
                            for _, target in temporary_sessions.values()
                        )
                        current = {
                            uid: entry.uid
                            for uid, entry in effective_queue_entries(
                                queue,
                                Config.ScriptConfig,
                                day,
                                only=None if whole_queue else expected.keys(),
                            )
                        }
                        if current != expected:
                            raise ValueError("临时启动的本轮队列项已变化，请重新确认")
                info = TaskItem.build(
                    payload={"info": {"mode": mode, "trigger": trigger}}
                )
                info._schedule_day = day
                info._background_task_id = background_task_id
                await info.activate()
                run = ScriptExpander(info, self)
                if queue is not None and info.info.trigger == TaskTriggerReason.CYCLE:
                    # 扫描到受理之间用户可能已把本次运行改到未来：与配置写入共用
                    # 执行入口，在受理事务内复核仍到期，不派发旧判定、也不清掉新时间。
                    next_cycle = queue.Cycle.NextRunAt
                    if not queue.Info.CycleEnabled or (
                        next_cycle is not None
                        and next_cycle > datetime.now().astimezone()
                    ):
                        raise CycleScheduleChanged()
                if (
                    queue is not None
                    and queue.Info.AfterAccomplish == PowerSignal.RESTART_SELF
                    and remote_restart_unavailable()
                ):
                    # 旧队列可能早在桌面设了重启；网页启动后跑完会让未托管的后端退出
                    raise RuntimeError(REMOTE_RESTART_QUEUE_UNAVAILABLE)
                if not session and queue is None and not node.children:
                    raise ValueError("不选择队列时必须显式指定托管")
                selections = (
                    [node]
                    if session
                    else select(
                        node.children,
                        (
                            uid
                            for uid, item in queue.QueueItem.items()
                            if item.Info.ScriptId != "-"
                        )
                        if queue is not None
                        else Config.ScriptConfig.keys(),
                    )
                )
                script_classes = Config.script_classes
                saved_settings = cache(sessions.configured_settings)

                @cache
                def local_usernames() -> dict[str, str]:
                    settings = saved_settings()
                    return (
                        {c.id: c.username for c in settings.channels}
                        if settings
                        else {}
                    )

                for selected in selections:
                    item = queue.QueueItem[UUID(selected.uid)] if queue else None
                    script_id = item.Info.ScriptId if item else str(UUID(selected.uid))
                    entry = Config.ScriptConfig.get(script_id)
                    if entry is None:
                        raise ValueError(f"托管不存在：{script_id}")
                    # 托管默认位置只用于正常运行，不决定原生编辑器的位置。
                    target = (
                        ExecutionSessionSpec()
                        if session
                        else ExecutionSessionSpec.resolve(
                            entry.execution_session.target
                            if isinstance(entry, ScriptEntry)
                            else "main",
                            item.Info.ExecutionSession if item else "inherit",
                        )
                    )
                    fallback = None
                    temporary_request = None
                    if temporary_sessions is not None:
                        override = temporary_sessions.get(UUID(selected.uid))
                        if not override or override[0] != entry.uid:
                            raise ValueError("临时分身启动项已变化，请重新确认")
                        target = override[1]
                        if sessions.main_only and target.kind != "main":
                            raise ValueError("当前平台仅支持主桌面")
                        temporary_request = (
                            prepared.session if prepared is not None else target
                        )
                    if temporary_sessions is None and target.kind != "main":
                        if sessions.main_only:
                            fallback = ExecutionSessionFallback(
                                requested=target, reason="platform_unsupported"
                            )
                            target = ExecutionSessionSpec()
                        elif (
                            settings := saved_settings()
                        ) is not None and settings.mode_stale(target):
                            fallback = ExecutionSessionFallback(requested=target)
                            target = ExecutionSessionSpec()
                    # 仅解析这次实际/原计划涉及的本地通道。普通主桌面任务不读取 RDP 配置。
                    display_request = (
                        fallback.requested if fallback else temporary_request or target
                    )
                    sid = info.scripts.add(
                        TaskScriptItem,
                        payload={
                            "info": {
                                "execution_session": target,
                                "execution_session_fallback": fallback,
                                "script_id": str(entry.uid),
                                "script_type": next(
                                    (
                                        name
                                        for name, cls in script_classes.items()
                                        if type(entry) is cls
                                    ),
                                    type(entry).__name__,
                                ),
                                "name": script_config_name(entry),
                                "params": deepcopy(selected.params),
                            }
                        },
                    )
                    username = (
                        local_usernames().get(display_request.channel_id)
                        if display_request.channel_id is not None
                        else None
                    )
                    if temporary_request is not None or username is not None:
                        info._scheduler_session_hints[str(sid)] = SchedulerSessionHint(
                            username=username,
                            temporaryKind=temporary_request.kind
                            if temporary_request
                            else None,
                        )
                    await info.scripts.commit()
                    script = info.scripts[sid]
                    script._config_ref = ref(entry)
                    script._run_days = tuple(item.Schedule.Days) if item else None
                    saved_users = item.Info.UserIds if item else None
                    script._queue_user_scope = item is not None and (
                        saved_users is not None or bool(selected.children)
                    )
                    user_configs = script_users(entry)
                    users: Iterable[TaskSelectionNode]
                    if session:
                        users = selected.children.values()
                    elif saved_users is not None and not selected.children:
                        available, script._missing_queue_users = (
                            resolve_saved_queue_users(saved_users, user_configs.keys())
                        )
                        # 指定名单全部失效时只展开空集合，避免回落到托管的全部账号。
                        users = select({}, available)
                    else:
                        users = select(selected.children, user_configs.keys())
                    default_user_name = "共享配置"
                    for user in users:
                        if user.children:
                            raise ValueError("用户节点不能包含子项")
                        shared = session and user.uid == "default"
                        config = None if shared else user_configs.get(UUID(user.uid))
                        if not shared and config is None:
                            raise ValueError(f"用户不属于托管：{user.uid}")
                        uid = script.users.add(
                            TaskUserItem,
                            payload={
                                "info": {
                                    "user_id": "default"
                                    if shared
                                    else str(UUID(user.uid)),
                                    "name": (
                                        config.info.name
                                        if isinstance(config, UserEntry)
                                        else config.Info.Name
                                    )
                                    if config is not None
                                    else default_user_name,
                                    "params": deepcopy(user.params),
                                }
                            },
                        )
                        await script.users.commit()
                        script.users[uid]._config_ref = (
                            ref(config) if config is not None else None
                        )
                info.info.name = (
                    queue.Info.Name
                    if queue is not None
                    else "、".join(script.info.name for script in info.scripts.values())
                )
                if queue is not None:
                    # 队列只在 L1 读取；删改原配置不改变本轮附加动作。
                    info.execution.script_before = (
                        queue.Info.ScriptBeforeTask
                        if queue.Info.IfScriptBeforeTask
                        else None
                    )
                    info.execution.script_after = (
                        queue.Info.ScriptAfterTask
                        if queue.Info.IfScriptAfterTask
                        else None
                    )
                    info.execution.after_accomplish = queue.Info.AfterAccomplish
                    info.execution.after_accomplish_delay = (
                        queue.Info.AfterAccomplishDelay
                    )
                # 仅复核本轮要运行的项；过期名单或今天不运行的项不能挡住其他托管。
                from app.task.runtime.admission import (
                    CONFIRMABLE_REASONS,
                    query_task_reason,
                    reason_message,
                )

                confirmed_from = prepared.session if prepared is not None else None
                for scheduled in run.session_scripts():
                    target = scheduled.info.execution_session
                    fallback = scheduled.info.execution_session_fallback
                    requested = fallback.requested if fallback else target
                    if requested in sealed_at_start or requested in sessions.sealed:
                        raise ValueError("执行会话正在关闭")
                    if target.kind == "main" and confirmed_from is None:
                        continue
                    entry = Config.ScriptConfig.get(scheduled.script_id)
                    if target.kind == "main" and confirmed_from is not None:
                        # 明确授权只允许将当时不兼容的项发到主桌面。能力恢复、
                        # 插件卸载或检查异常都不能沿用这个授权。
                        reason = query_task_reason(entry, confirmed_from)
                        if reason not in CONFIRMABLE_REASONS:
                            from app.task.runtime.temporary import (
                                TemporaryPlanChanged,
                            )

                            raise TemporaryPlanChanged()
                    elif reason := query_task_reason(entry, target):
                        if confirmed_from is not None:
                            from app.task.runtime.temporary import (
                                TemporaryPlanChanged,
                            )

                            raise TemporaryPlanChanged()
                        raise ValueError(reason_message(reason))
                # 建树期间模式可独立切换。纯主桌面确认不占用分身，
                # 也要在最后一次等待后确认仍是同一份计划。
                if prepared is not None:
                    prepared.validate(day=day)
                run.reserve_session_work()
                await info.commit()
                # 时间表示成功受理，不等执行开始或完成；与完整建树共用原子边界。
                now = datetime.now().astimezone()
                if queue is not None:
                    if Config.QueueConfig.get(queue.uid) is not queue:
                        raise ValueError("队列已删除或替换")
                    if info.info.trigger == TaskTriggerReason.STARTUP:
                        queue.Data.LastStartupTime = now
                    if info.info.trigger == TaskTriggerReason.TIMED:
                        queue.Data.LastTimedStart = now
                    if info.info.trigger == TaskTriggerReason.CYCLE:
                        # 受理即消费本次排期：手动指定的时间一并清空，回到按间隔推算。
                        queue.advance_cycle_timer(now)
                    await queue.commit()
            if queue is not None:
                run.target_id = str(queue.uid)
            elif len(info.scripts) == 1:
                run.target_id = info.script_id
            self._running[info.uid] = run
            await Publisher.send(
                id=protocol.ID_TASK_MANAGER,
                type=protocol.TASK_CREATED,
                data=WSTaskCreatedData(
                    taskId=str(info.uid),
                    backgroundTaskId=str(info._background_task_id)
                    if info._background_task_id is not None
                    else None,
                    mode=info.info.mode,
                    trigger=info.info.trigger,
                    taskName=info.info.name,
                    targetId=run.target_id,
                    scripts=[
                        WSTaskScriptIdentityData(
                            scriptId=script.info.script_id,
                            scriptType=script.info.script_type,
                        )
                        for script in info.scripts.values()
                    ],
                ),
            )
            run.start()
            if info.info.status == "cancelled":
                await run.stop()
        except BaseException:
            try:
                if run is not None and self._running.get(run.task_info.uid) is run:
                    try:
                        await run.stop()
                    finally:
                        self._running.pop(info.uid, None)
                        info.clear_log_cursor()
            finally:
                if run is not None:
                    run.release_session_work()
            raise
        finally:
            self._creation_settled()
        return info.uid

    async def stop_session(self, target: ExecutionSessionSpec) -> None:
        # 关停方已封住目标。等待越过配置事务的在途任务完成登记，再按整棵树停止。
        await self._creation_idle.wait()
        affected = [
            uid
            for uid, info in self.task_info.items()
            if any(
                script.info.execution_session == target for script in info.script_list
            )
        ]
        await asyncio.gather(*(self.stop(uid) for uid in affected))

    async def stop_task(self, task_id: str | UUID) -> None:
        """[兼容旧调用方] 停止方法旧名；新代码直接调用 stop()。"""
        await self.stop(task_id)

    def finish_countdown(self, task_id: UUID) -> bool:
        run = self._running.get(task_id)
        if run is None:
            return False
        run.skip_countdown.set()
        return True

    async def stop(
        self,
        task_id: str | UUID,
        *,
        native_config_action: NativeConfigStopAction | None = None,
    ) -> None:
        """停止指定任务或 ALL，并等待对应执行器完成收尾。

        单个任务不存在时直接返回。ALL 串行处理：关闭新受理、取消待执行电源动作，
        等待创建流程结清，再停止当前全部执行器，最后解除受理屏障。
        """
        if task_id != "ALL":
            uid = UUID(str(task_id))
            run = self._running.get(uid)
            if run is not None:
                if native_config_action is not None:
                    if run.task_info.mode == TaskMode.AUTO_PROXY:
                        raise ValueError("仅原生配置或查看会话接受保存与关闭操作")
                    # stop() 在第一次 await 前标记 stop_requested，同一事件循环内
                    # 后来的关闭、超时或保存请求均不能覆盖已经受理的意图。
                    if not run.stop_requested and not self._stopping_all:
                        run.task_info._native_config_action = native_config_action
                await run.stop()
            return
        if native_config_action is not None:
            raise ValueError("原生配置操作需要指定单个任务")
        await asyncio.shield(self.begin_stop_all())

    def begin_stop_all(self, *, keep_power: bool = False) -> asyncio.Task[None]:
        """先同步占住受理屏障，避免封口立即撤销后旧停止流程误杀新任务。"""
        if self._stop_task is None or self._stop_task.done():
            self._stopping_all = True
            self._stop_task = asyncio.create_task(self._stop_all(keep_power=keep_power))
        return self._stop_task

    async def _stop_all(self, *, keep_power: bool) -> None:
        from app.core import Power

        try:
            if not keep_power:
                await Power.cancel_power_task()
            await self._creation_idle.wait()
            running = list(self._running.items())
            results = await asyncio.gather(
                *(run.stop() for _, run in running),
                return_exceptions=True,
            )
            failures = [
                (uid, result)
                for (uid, _), result in zip(running, results, strict=True)
                if isinstance(result, BaseException)
            ]
            if failures:
                for uid, error in failures[1:]:
                    logger.opt(exception=error).error(
                        f"停止全部任务时另有任务失败: {uid}"
                    )
                raise failures[0][1]
        finally:
            self._stopping_all = False
            # 屏障解除后补一次空闲通知：停止过程里发出的 task_ended 都会被订阅者当成
            # 「还有停止流程在跑」跳过，这里才是真正全部结束的时点。订阅者失败不能反过
            # 来把「停止全部」判成失败，任务本身已经停完了。
            if self.idle:
                self._notify_all_stopped()

    def _creation_settled(self) -> None:
        """创建流程收尾：确实有任务在窗口内结束过，才在空闲时补一次通知。

        唯一的任务在创建期间被单独停止时，它的结束信号会因「还在创建」被订阅者判为
        不空闲而略过；这种停止也不走「停止全部」的补通知，所以要在计数归零后补上。
        只是受理被跳过（例如循环排期被改到未来）时没有任务结束，不能补通知，否则会在
        第一轮真正开始前就把静音解除掉。
        """
        self._creating -= 1
        if self._creating:
            return
        self._creation_idle.set()
        ended, self._ended_in_creation = self._ended_in_creation, False
        if ended and self.idle:
            self._notify_all_stopped()

    def _notify_all_stopped(self) -> None:
        """另起任务派发空闲通知，不等订阅者做完耗时的收尾。

        订阅者里有系统音频恢复这类慢调用；留在停止任务里会拖出一个「受理屏障已撤、
        旧停止任务还没结束」的窗口，此时再点「停止全部」会复用这个旧任务，期间新受理
        的任务就漏掉了。进程退出时这些通知可能来不及跑完，由 main.py 的兜底
        ``StartupMute.restore()`` 收尾。
        """
        task = asyncio.create_task(self._send_all_stopped())
        self._all_stopped_tasks.add(task)
        task.add_done_callback(self._all_stopped_tasks.discard)

    async def _send_all_stopped(self) -> None:
        try:
            await self.all_stopped.send_async(self)
        except Exception:
            logger.opt(exception=True).warning("停止全部后的空闲通知处理失败")

    @property
    def creating_count(self) -> int:
        return self._creating

    @property
    def running_count(self) -> int:
        return len(self._running)

    @property
    def finishing_count(self) -> int:
        return len(self._finishing)

    @property
    def stopping_all(self) -> bool:
        return self._stopping_all

    def _prune_recent(self) -> None:
        """按最旧记录优先清理最近终态，最多保留 200 项及结束后 30 分钟。

        由任务结束或查询触发，使用单调时钟计算年龄；与持久化执行历史分开。
        """
        while self._recent:
            task = next(iter(self._recent.values()))
            if len(self._recent) <= 200 and time.monotonic() - task.ended_at <= 1800:
                break
            self._recent.popitem(last=False)

        remaining = _RECENT_ANALYSIS_BYTES
        for task in reversed(self._recent.values()):
            for path in reversed(tuple(task.analysis_sizes)):
                size = task.analysis_sizes[path]
                if size <= remaining:
                    remaining -= size
                else:
                    script_id, user_id = path
                    task.tree["scripts"]["data"][script_id]["users"]["data"][
                        user_id
                    ].pop("log_analysis", None)
                    del task.analysis_sizes[path]

    def describe_lock_holders(self, config: ConfigNode, *, cascade: bool) -> str:
        """只诊断当前冲突票据；从实际执行器查询占用者，不建立另一份锁登记。"""
        nodes = [config]
        if cascade:
            for node in nodes:
                nodes.extend(node.iter_children())
        # 配置框架未公开占用者查询；仅只读核对现有 token，不修改锁或凭证。
        tokens = {token for node in nodes for token in node._lock_s}
        tokens.update(node._lock_x for node in nodes if node._lock_x is not None)
        holders: list[str] = []
        for run in self._running.values():
            tickets = [run._script_ticket]
            if run._plugin is not None:
                tickets.append(run._plugin._user_ticket)
            if run._manager is not None:
                tickets.extend(run._manager.config_locks.values())
            matched = {
                ticket.token for ticket in tickets if ticket is not None
            } & tokens
            if matched:
                holders.append(
                    f"任务「{run.task_info.info.name}」（{run.task_info.task_id}）"
                )
                tokens.difference_update(matched)
        if tokens or not holders:
            holders.append("其他配置操作（占用者未知）")
        return "、".join(holders)

    @staticmethod
    def _export_task(
        info: TaskItem, *, log_analysis_scope: UUID | Literal["all"] | None = None
    ) -> dict[str, Any]:
        tree = info.export_for_dispatch(log_analysis_scope=log_analysis_scope)
        for script in tree["scripts"]["data"].values():
            for user in script["users"]["data"].values():
                analysis = user.get("log_analysis")
                if not analysis or (
                    log_analysis_scope == "all"
                    and not analysis["nodes"]
                    and analysis["close_reason"] is None
                ):
                    user.pop("log_analysis", None)
        return tree

    @staticmethod
    def _omit_cached_analysis(
        tree: dict[str, Any], *, keep: tuple[str, str] | None
    ) -> dict[str, Any]:
        scripts = tree["scripts"]
        return {
            **tree,
            "scripts": {
                **scripts,
                "data": {
                    script_id: {
                        **script,
                        "users": {
                            **script["users"],
                            "data": {
                                user_id: {
                                    key: value
                                    for key, value in user.items()
                                    if key != "log_analysis"
                                    or keep == (script_id, user_id)
                                }
                                for user_id, user in script["users"]["data"].items()
                            },
                        },
                    }
                    for script_id, script in scripts["data"].items()
                },
            },
        }

    def get_task(
        self, task_id: str | UUID, *, analysis_run: tuple[UUID, UUID] | None = None
    ) -> dict[str, Any] | None:
        """按运行 UUID 查询任务树，可选择一个账号的日志分析字段。"""
        uid = UUID(str(task_id))
        if (run := self._running.get(uid)) is not None:
            analysis_scope = None
            if analysis_run is not None:
                script_uid, user_uid = analysis_run
                script = run.task_info.scripts.get(script_uid)
                if script is None or script.users.get(user_uid) is None:
                    return None
                analysis_scope = user_uid
            tree = self._export_task(run.task_info, log_analysis_scope=analysis_scope)
            return TaskTreeData.model_validate(tree).model_dump(mode="json")
        self._prune_recent()
        if (recent := self._recent.get(uid)) is None:
            return None
        keep = None
        if analysis_run is not None:
            script_uid, user_uid = analysis_run
            keep = (str(script_uid), str(user_uid))
            if keep not in recent.analysis_sizes:
                return None
        return (
            self._omit_cached_analysis(recent.tree, keep=keep)
            if recent.analysis_sizes
            else recent.tree
        )

    def get_task_status(self, task_id: str) -> TaskStatusOut | None:
        """从完整任务树生成轻量状态响应，将 pending 映射为 running。

        当前复用 get_task 导出完整树后提取状态、模式、触发原因与结果；未命中返回 None。
        """
        tree = self.get_task(task_id)
        if tree is None:
            return None
        info = tree["info"]
        # 与 get_task 一样按标准 UUID 取终态缓存，大写等合法写法也能取到结束时间。
        recent = self._recent.get(UUID(str(task_id)))
        return TaskStatusOut(
            taskId=str(task_id),
            status="running" if info["status"] == "pending" else info["status"],
            mode=info["mode"],
            trigger=info["trigger"],
            detail=info["result"],
            finishedAt=recent.finished_at
            if recent and info["status"] != "pending"
            else None,
        )

    def get_runtime_snapshot(self) -> TaskRuntimeSnapshot:
        """组装初次连接或重连快照：普通运行任务及完整日志基线。

        日志序号由模型判断能否作为追加基线。
        只读取实际运行树，不创建任务或更新排期时间。
        """
        return TaskRuntimeSnapshot(
            tasks=[
                TaskRuntimeSnapshotItem.model_validate(self._snapshot_fields(run))
                for run in self._running.values()
            ]
        )

    def get_finished_snapshot(self) -> TaskFinishedSnapshot:
        """最近结束的普通运行及其最终日志，按结束先后排列。"""
        return TaskFinishedSnapshot(tasks=list(self._finished))

    def _snapshot_fields(
        self, run: ScriptExpander, task: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        info = run.task_info
        return {
            "taskId": info.task_id,
            "backgroundTaskId": str(info._background_task_id)
            if info._background_task_id is not None
            else None,
            "mode": info.mode,
            "trigger": info.info.trigger,
            "scriptId": info.script_id,
            "targetId": run.target_id,
            "userId": info.user_id,
            "stopping": run.cancelled,
            "scripts": [
                WSTaskScriptIdentityData(
                    scriptId=script.info.script_id,
                    scriptType=script.info.script_type,
                )
                for script in info.scripts.values()
            ],
            "task": scheduler_tree(
                info, self._export_task(info) if task is None else task
            ),
            **info.get_log_snapshot(),
        }

    def _remember_finished(self, run: ScriptExpander, finished_at: str) -> None:
        # 树只带身份与状态；正文只走下面截短的 log，避免缓存和首连返回整棵树的原文
        fields = self._snapshot_fields(run, task=run.task_info.get_update())
        log = fields["log"]
        if len(log) > FINISHED_LOG_MAX_CHARS:
            fields["log"] = log[-FINISHED_LOG_MAX_CHARS:]
            fields["logFirstLine"] += log.count("\n", 0, len(log) - len(fields["log"]))
        info = run.task_info
        self._finished.append(
            TaskFinishedSnapshotItem.model_validate(
                {
                    **fields,
                    "logSeq": None,
                    "stopping": False,
                    "result": info.info.result or "",
                    "outcome": info.status,
                    "error": str(run.error) if run.error else None,
                    "finishedAt": finished_at,
                }
            )
        )

    async def drop(self, run: ScriptExpander) -> None:
        """顶层 ended 后注销同一执行器、清理日志游标并缓存完整终态。

        重复或过期结束通知直接忽略；缓存随即按容量和年龄清理。
        注销及终态缓存完成后发出 task_ended，由 Power 等订阅者处理后续动作。
        """
        info = run.task_info
        registered = self._running.get(info.uid) is run
        if not registered:
            return
        self._finishing.add(info.uid)
        try:
            run.release_session_work()
            self._running.pop(info.uid, None)
            finished_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            try:
                self._remember_finished(run, finished_at)
            except Exception as error:
                # 补看缓存只是便利功能，不能影响任务收尾
                logger.warning(f"无法缓存已结束任务的日志: {error}")
            info.clear_log_cursor()
            tree = TaskTreeData.model_validate(
                self._export_task(info, log_analysis_scope="all")
            ).model_dump(mode="json")
            self._recent[info.uid] = _RecentTask(
                ended_at=time.monotonic(),
                tree=tree,
                finished_at=finished_at,
                analysis_sizes={
                    (script_id, user_id): len(
                        json.dumps(analysis, ensure_ascii=False).encode("utf-8")
                    )
                    for script_id, script in tree["scripts"]["data"].items()
                    for user_id, user in script["users"]["data"].items()
                    if (analysis := user.get("log_analysis")) is not None
                },
            )
            self._prune_recent()
            if self._creating:
                # 创建窗口还没关，订阅者会按「不空闲」跳过这次结束；记下来让
                # _creation_settled() 在窗口关闭后补一次空闲通知。
                self._ended_in_creation = True
            await self.task_ended.send_async(self, task=info)
        finally:
            self._finishing.remove(info.uid)


TaskManager = _TaskManager()

__all__ = ["TaskManager"]
