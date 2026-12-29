"""ConfigManager：ref 池、持久化根、事务 / 工作区、防抖落盘与明文导出。"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import threading
import weakref
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from contextlib import asynccontextmanager, contextmanager, nullcontext
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING, Any, AsyncGenerator, Generator, Literal, cast
from uuid import UUID, uuid4

from app.utils import get_logger
from app.utils import io as _utils_io

from ..errors import ConfigAggregateError, ConfigPersistenceError, ReportableError
from .remote import commit_receipt, transaction_bridge

logger = get_logger("配置持久化")
trigger_logger = get_logger("配置触发器")

# 当前 asyncio 上下文持有的 X 锁 token。判定用差集而非 Token.reset：
# 收尾兜底可能在另一个上下文里 unlock，reset 会抛 LookupError。
_x_tokens: ContextVar[frozenset[UUID]] = ContextVar("mas_x_tokens", default=frozenset())


def x_tokens() -> frozenset[UUID]:
    """当前执行上下文持有的 X 锁 token 集合。"""
    return _x_tokens.get()


def add_x_token(token: UUID) -> None:
    _x_tokens.set(_x_tokens.get() | {token})


def discard_x_token(token: UUID) -> None:
    _x_tokens.set(_x_tokens.get() - {token})


if TYPE_CHECKING:
    from app.core.background_tasks import (
        BackgroundTaskGroup,
        BackgroundTaskHandle,
        BackgroundTaskRegistry,
        TaskOutcome,
    )

    from .collection import ConfigCollection
    from .entry import ConfigEntry
    from .node import ConfigNode, NodeState

type WorkspaceUnit = ConfigNode | type[ConfigNode]


type ExecutionOwner = asyncio.Task[Any] | threading.Thread
type TransactionCallback = Callable[[], object]


def execution_owner() -> ExecutionOwner:
    """使用实际 Task / Thread，避免复制 ContextVar 或复用数字标识造成误判。"""
    try:
        task = asyncio.current_task()
    except RuntimeError:
        task = None
    return task if task is not None else threading.current_thread()


class TransactionContext:
    """一个事务提交与回退边界；普通嵌套调用直接复用当前上下文。"""

    def __init__(
        self, *, parent: TransactionContext | None = None, asynchronous: bool = True
    ) -> None:
        self.parent = parent
        self.registered: list[WorkspaceUnit] = []
        self.owner = execution_owner()
        self.scope_id = uuid4()
        self.active = True
        self.staged_nodes: dict[int, weakref.ReferenceType[ConfigNode]] = {}
        self.persist_roots: dict[UUID, tuple[ConfigNode, bool]] = {}
        self.ui_nodes: set[UUID] = set()
        self.triggers: list[tuple[ConfigEntry, str, str, bool]] = []
        self.committed = False
        self.asynchronous = asynchronous
        # 记录本调用链的收尾阶段；收尾中开启新边界仍不能追加资源回调。
        self.finishing_callbacks = False
        self.rollback_callbacks: list[TransactionCallback] = []
        self.commit_callbacks: list[TransactionCallback] = []

    @property
    def has_signal_effects(self) -> bool:
        """是否有跟随当前信号事务生效的本地节点、订阅变更或现场回调。"""
        return bool(
            self.staged_nodes or self.commit_callbacks or self.rollback_callbacks
        ) or any(
            isinstance(unit, type) or unit._remote is None for unit in self.registered
        )

    @property
    def is_current(self) -> bool:
        return self.active and self.owner is execution_owner()

    @property
    def root(self) -> TransactionContext:
        ctx = self
        while ctx.parent is not None:
            ctx = ctx.parent
        return ctx


@dataclass(eq=False)
class _ExecutionWaiter:
    owner: ExecutionOwner
    future: asyncio.Future[None] | None = None
    granted: bool = False


@dataclass
class _NodeCommit:
    node_id: int
    owner: ExecutionOwner = field(default_factory=execution_owner)
    active: bool = True


@dataclass
class RootRecord:
    node: ConfigNode
    path: Path
    revision: int = 0
    persisted_revision: int = -1
    loaded_revision: int = -1


@dataclass(frozen=True)
class PersistenceFailure:
    """只读保存状态；时间使用单调时钟，不含配置载荷和原始异常文本。"""

    root_id: UUID
    path: Path
    phase: Literal["export", "write"]
    error_type: str
    retry_count: int
    next_retry_at: float | None


@dataclass
class _SaveFailure:
    record: RootRecord
    revision: int
    error: ConfigPersistenceError
    retry_count: int
    next_retry_at: float | None


class TriggerUnavailable(RuntimeError):
    """触发器请求无法受理。"""


class TriggerChangePending(TriggerUnavailable):
    """环境变更封口期间拒绝新的触发器。"""

    reason = "environment_change_pending"
    message = "正在准备环境变更，暂不接受新的配置操作。"

    def __init__(self) -> None:
        super().__init__(self.reason)


def _reportable(error: BaseException | None) -> tuple[str | None, dict | None]:
    """取出可展示异常的原因；其他异常不外露文本，只留类名给 ``error_code``。"""
    if not isinstance(error, ReportableError):
        return None, None
    try:
        detail = json.loads(json.dumps(error.payload, default=str))
    except (TypeError, ValueError):
        detail = None
    # 包着配置校验错误正文的原因（如插件生命周期包装的异常）同样不带输入值。
    message = error.message
    if str(error) == message:
        message = _trigger_error_text(error)
    return message, detail if isinstance(detail, dict) else None


def _trigger_error_text(error: BaseException | None) -> str:
    """触发器失败告警里的异常文本：配置校验错误不带输入值，其余异常照原文。

    pydantic 校验错误的正文带着配置原值（密码、令牌、Webhook 地址），换成只有错误类型、
    字段路径和错误类别的描述（同 ``collection._describe_error``）；聚合错误逐条处理；
    把校验错误正文原样拼进自己消息的包装异常（如 ``PluginOperationError(str(exc))``），
    把那段正文换成描述。
    """
    from pydantic import ValidationError

    from .collection import _describe_error

    if isinstance(error, ValidationError):
        return _describe_error(error)
    if isinstance(error, ConfigAggregateError) and error.errors:
        return "; ".join(
            _describe_error(sub)
            if isinstance(sub, ValidationError)
            else f"{type(sub).__name__}: {_trigger_error_text(sub)}"
            for sub in error.errors
        )
    text = str(error)
    cause = error.__cause__ if error is not None else None
    if isinstance(cause, (ValidationError, ConfigAggregateError)):
        raw = str(cause)
        if raw and raw in text:
            return text.replace(raw, _trigger_error_text(cause))
    if not text and error is not None:
        return type(error).__name__
    return text


@dataclass
class _RunningTrigger:
    handle: BackgroundTaskHandle[None]
    entry: ConfigEntry
    owner: UUID | None
    finish_on_cancel: bool
    handler_task: asyncio.Task | None = None


class ConfigManager:
    """全局配置管理器单例。"""

    def __init__(self) -> None:
        self._collections: dict[str, ConfigCollection[Any]] = {}
        self._roots: dict[UUID, RootRecord] = {}
        self._ui_listener: Callable[[frozenset[UUID]], None] | None = None
        self._view_listeners: set[Callable[[frozenset[UUID]], None]] = set()
        self._txn: ContextVar[TransactionContext | None] = ContextVar(
            "config_framework_txn", default=None
        )
        # 提交帧校验实际所有者和生命周期，子 Task 不能继承原任务的重入资格。
        self._committing_nodes: ContextVar[tuple[_NodeCommit, ...]] = ContextVar(
            "config_framework_committing", default=()
        )
        # 同一入口覆盖完整提交批次、显式事务与保存；节点锁必须排在其后。
        # Condition 只保护所有权及等待队列，绝不跨 await 持有。
        self._execution_condition = threading.Condition()
        self._execution_owner: ExecutionOwner | None = None
        self._execution_depth = 0
        # 逐 op 事务外仍可能有批次入口；成功收尾等最外层入口及节点锁释放后再执行。
        self._completed_transactions: list[TransactionContext] = []
        self._execution_waiters: deque[_ExecutionWaiter] = deque()
        self._save_handle: asyncio.Task[None] | None = None
        self._debounce_seconds: float = 0.05
        self._clock = monotonic
        self._save_requested = False
        self._save_deadline = 0.0
        self._save_loop: asyncio.AbstractEventLoop | None = None
        self._save_event: asyncio.Event | None = None
        self._save_failures: dict[UUID, _SaveFailure] = {}
        self._persist_blocked_logged: set[UUID] = set()
        self._save_retry_delays = (1.0, 2.0, 4.0, 8.0, 16.0)
        self._trigger_group: BackgroundTaskGroup | None = None
        self._trigger_background: BackgroundTaskRegistry | None = None
        self._trigger_owner: Callable[[ConfigEntry], UUID | None] = lambda _: None
        self._triggers: dict[UUID, _RunningTrigger] = {}
        self._trigger_receipts: dict[ExecutionOwner, tuple[UUID, dict[str, UUID]]] = {}
        self._paused_trigger_owners: dict[UUID, int] = {}
        self._trigger_current: ContextVar[UUID | None] = ContextVar(
            "config_trigger", default=None
        )
        self._change_pending = False
        self._triggers_closed = False

    def bind_ui_listener(
        self, listener: Callable[[frozenset[UUID]], None] | None
    ) -> None:
        """登记宿主对已提交配置快照变化的监听。"""
        self._ui_listener = listener

    @staticmethod
    def _ui_sources(nodes: Iterable[ConfigNode]) -> frozenset[UUID]:
        sources: set[UUID] = set()
        for node in nodes:
            parent: ConfigNode | None = node
            while parent is not None and parent.uid not in sources:
                sources.add(parent.uid)
                parent = parent.parent
        return frozenset(sources)

    @contextmanager
    def observe_changes(
        self, listener: Callable[[frozenset[UUID]], None]
    ) -> Iterator[None]:
        """按真实根提交和运行态变化通知远端视图，不覆盖现有 UI 监听。"""
        self._view_listeners.add(listener)
        try:
            yield
        finally:
            self._view_listeners.discard(listener)

    def _publish_ui_commit(self, sources: frozenset[UUID]) -> None:
        if sources:
            for observer in tuple(self._view_listeners):
                observer(sources)
        if sources and (listener := self._ui_listener) is not None:
            listener(sources)

    @contextmanager
    def runtime_transaction(self, *nodes: ConfigNode) -> Iterator[None]:
        """提交一次同步的内存状态切换。操作执行和等待都在此边界之外。"""
        yield
        self.runtime_committed(*nodes)

    def runtime_committed(self, *nodes: ConfigNode) -> None:
        """登记已原子生效的运行态，例如 asyncio.Lock 的获取。"""
        if self._ui_listener is not None or self._view_listeners:
            self._publish_ui_commit(self._ui_sources(nodes))

    def is_persisted(self, node: ConfigNode) -> bool:
        """当前工作区、已提交内存与根文件是否同步。"""
        record = self._roots.get(node.uid)
        if record is None or record.node is not node:
            return False
        ctx = self.current
        while ctx is not None:
            pending = ctx.persist_roots.get(node.uid)
            if pending is not None:
                return pending[1] and record.path.is_file()
            ctx = ctx.parent
        return (
            record.revision in (record.persisted_revision, record.loaded_revision)
            and record.path.is_file()
        )

    def mark_ui_changed(self, node: ConfigNode) -> None:
        """记录工作区变化，随所属根事务提交或丢弃。"""
        if (self._ui_listener is not None or self._view_listeners) and (
            ctx := self.current
        ) is not None:
            ctx.ui_nodes.update(self._ui_sources((node,)))

    def initialize_triggers(
        self,
        background: BackgroundTaskRegistry,
        *,
        max_running: int,
        resolve_owner: Callable[[ConfigEntry], UUID | None] = lambda _: None,
        execution_timeout: float = 900,
    ) -> None:
        """在宿主启动时登记配置触发器的背景任务组。"""
        self._trigger_group = background.register_group(
            "config-triggers",
            max_running=max_running,
            max_retained=max_running,
            public_capacity=200,
            describe_error=_reportable,
            execution_timeout=execution_timeout,
        )
        self._trigger_background = background
        self._trigger_owner = resolve_owner

    def write_trigger(
        self,
        config_uid: UUID,
        *,
        group: str,
        field: str,
        value: bool | None,
    ) -> UUID | None:
        """定位实时配置，写入指定触发器字段。"""
        return self.submit_trigger(
            self.trigger_target(config_uid),
            group=group,
            field=field,
            value=value,
        )

    def trigger_target(self, config_uid: UUID) -> ConfigEntry:
        """按配置 UUID 定位触发器实际作用的配置。"""
        from .entry import ConfigEntry

        pending = list(self.iter_persist_roots())
        while pending:
            node = pending.pop()
            if node.uid == config_uid and isinstance(node, ConfigEntry):
                return node
            pending.extend(node.iter_children())
        raise TriggerUnavailable("trigger_target_not_found")

    @contextmanager
    def collect_trigger_tasks(self, entry: ConfigEntry) -> Iterator[dict[str, UUID]]:
        """只收集本次更新实际受理的任务，兼容覆写 update 的配置类型。"""
        tasks: dict[str, UUID] = {}
        # 后台任务会复制上下文，仅当前写入者可以追加回执。
        owner = execution_owner()
        previous = self._trigger_receipts.get(owner)
        self._trigger_receipts[owner] = (entry.uid, tasks)
        try:
            yield tasks
        finally:
            if previous is None:
                del self._trigger_receipts[owner]
            else:
                self._trigger_receipts[owner] = previous

    def trigger_cancelling(self, uid: UUID) -> bool:
        current = self._triggers.get(uid)
        return current is not None and current.handle.cancelling()

    def apply_trigger_field(
        self, entry: ConfigEntry, group: str, field: str, value: bool | None
    ) -> None:
        """事务内推迟到根提交之后受理，回滚不产生回执。"""
        if value is None:
            return
        if (ctx := self.current) is not None:
            ctx.triggers.append((entry, group, field, value))
        else:
            uid = self.submit_trigger(entry, group=group, field=field, value=value)
            receipt = self._trigger_receipts.get(execution_owner())
            if uid is not None and receipt is not None and receipt[0] == entry.uid:
                receipt[1][f"{group}.{field}"] = uid

    def check_trigger_start(self, entry: ConfigEntry, group: str, field: str) -> None:
        """封口只拒绝新的启动请求，查询已占用的字段仍可返回现有任务。"""
        if self._change_pending and field not in entry.__dict__[group]._trigger_uids:
            raise TriggerChangePending()

    def submit_trigger(
        self,
        entry: ConfigEntry,
        *,
        group: str,
        field: str,
        value: bool | None,
    ) -> UUID | None:
        """None 跳过，True 请求启动，False 请求取消当前字段的任务。"""
        from app.core.background_tasks import wait_until_settled
        from app.utils.remote_origin import (
            REMOTE_PLUGIN_CHANGE_UNAVAILABLE,
            remote_plugin_change_denied,
        )

        from ..fields.hints import UiVisibility
        from ..fields.ref import _TriggerTimeout, validate_trigger_command
        from .group import ConfigGroup

        if remote_plugin_change_denied(entry, group, field):
            raise TriggerUnavailable(REMOTE_PLUGIN_CHANGE_UNAVAILABLE)
        value = validate_trigger_command(value)
        handler_name = type(entry)._cfg_trigger_specs.get((group, field))
        if handler_name is None:
            raise TriggerUnavailable("trigger_field_not_found")
        if value is None:
            return None
        if self.current is not None:
            raise TriggerUnavailable("trigger_requires_committed_configuration")
        if entry.deleted or entry._is_workspace or not entry._activation_ready:
            raise TriggerUnavailable("trigger_target_unavailable")

        target = cast(ConfigGroup, entry.__dict__[group])
        uid = target._trigger_uids.get(field)
        if value is False:
            if uid is not None:
                if uid == self._trigger_current.get():
                    raise TriggerUnavailable("trigger_cannot_cancel_itself")
                handle = self._triggers[uid].handle
                if not handle.cancelling():
                    with self.runtime_transaction(entry):
                        handle.cancel()
            return uid
        if uid is not None:
            return uid

        self.check_trigger_start(entry, group, field)
        background = self._trigger_group
        if self._triggers_closed or background is None:
            raise TriggerUnavailable("trigger_unavailable")
        if entry.is_locked:
            raise TriggerUnavailable("trigger_target_locked")
        owner = self._trigger_owner(entry)
        if owner in self._paused_trigger_owners:
            raise TriggerUnavailable("trigger_owner_stopping")
        if entry._ui_visibility(group, field) in (
            UiVisibility.HIDE,
            UiVisibility.DISABLE,
        ):
            raise TriggerUnavailable("trigger_not_editable")
        handler = getattr(entry, handler_name)
        finish_on_cancel = bool(getattr(handler, "__trigger_finish_on_cancel__", False))

        async def invoke() -> None:
            assert task is not None
            self._triggers[task.uid].handler_task = asyncio.current_task()
            result = (
                handler()
                if inspect.iscoroutinefunction(handler)
                else await background.run_sync(handler)
            )
            if inspect.isawaitable(result):
                await result

        async def execute() -> None:
            if entry.deleted or not entry._activation_ready or entry.is_locked:
                raise TriggerUnavailable("trigger_target_changed")
            assert task is not None
            token = self._trigger_current.set(task.uid)
            try:
                if finish_on_cancel:
                    await wait_until_settled(asyncio.create_task(invoke()))
                else:
                    await invoke()
            finally:
                self._trigger_current.reset(token)

        timeout = next(
            (
                option.seconds
                for option in type(target).model_fields[field].metadata
                if isinstance(option, _TriggerTimeout)
            ),
            None,
        )
        task = background.spawn(execute, execution_timeout=timeout)
        if task is None:
            raise TriggerUnavailable("trigger_busy")
        uid = task.uid

        def finished(handle: BackgroundTaskHandle[None]) -> None:
            outcome = cast("TaskOutcome[None]", handle.group.try_take(handle))
            with self.runtime_transaction(entry):
                target._trigger_uids.pop(field)
                self._triggers.pop(handle.uid)
            if outcome.state in ("failed", "timed_out"):
                trigger_logger.warning(
                    f"{entry.uid} {group}.{field}: {_trigger_error_text(outcome.error)}"
                )

        with self.runtime_transaction(entry):
            self._triggers[uid] = _RunningTrigger(task, entry, owner, finish_on_cancel)
            target._trigger_uids[field] = uid
            task.add_done_callback(finished)
        return uid

    @property
    def active_trigger_count(self) -> int:
        return len(self._triggers)

    def in_active_trigger(self, *, require_finish_on_cancel: bool) -> bool:
        """仅已登记的处理协程可继续执行，独立子任务会继承上下文但没有准入资格。"""
        uid = self._trigger_current.get()
        running = self._triggers.get(uid) if uid is not None else None
        return (
            running is not None
            and running.handler_task is asyncio.current_task()
            and (not require_finish_on_cancel or running.finish_on_cancel)
        )

    def set_change_pending(self, pending: bool) -> None:
        self._change_pending = pending

    def cancel_active_triggers(
        self, owners: set[UUID] | None = None
    ) -> list[_RunningTrigger]:
        # 同步选中并发出取消，撤销封口后受理的新触发器不属于这次停止。
        selected = [
            item
            for uid, item in self._triggers.items()
            if uid != self._trigger_current.get()
            and (owners is None or item.owner in owners)
        ]
        for item in selected:
            if not item.finish_on_cancel and not item.handle.cancelling():
                with self.runtime_transaction(item.entry):
                    item.handle.cancel()
        return selected

    async def _drain_triggers(self, owners: set[UUID] | None = None) -> None:
        selected = self.cancel_active_triggers(owners)
        await asyncio.gather(*(item.handle.wait_done() for item in selected))

    @asynccontextmanager
    async def pause_trigger_owners(
        self, owners: Iterable[UUID]
    ) -> AsyncGenerator[None]:
        """等待旧插件的触发器退出后再卸载其代码。"""
        selected = set(owners)
        for owner in selected:
            self._paused_trigger_owners[owner] = (
                self._paused_trigger_owners.get(owner, 0) + 1
            )
        try:
            await self._drain_triggers(selected)
            yield
        finally:
            for owner in selected:
                count = self._paused_trigger_owners[owner] - 1
                if count:
                    self._paused_trigger_owners[owner] = count
                else:
                    del self._paused_trigger_owners[owner]

    def seal_triggers(self) -> None:
        self._triggers_closed = True

    async def shutdown_triggers(self) -> None:
        self.seal_triggers()
        await self._drain_triggers()
        if self._trigger_background is not None and self._trigger_group is not None:
            await self._trigger_background.unregister_group(self._trigger_group)

    # ──────────────── ref 池（仅 Collection）────────────────

    def register_collection(self, name: str, col: ConfigCollection[Any]) -> None:
        self._require_registration(col)
        with self._execution_gate_sync():
            if col.deleted:
                raise ValueError("不能登记已删除的集合")
            if name in self._collections:
                raise ValueError(f"Collection 名称已登记: {name}")
            if self.is_registered_collection(col):
                raise ValueError("该 Collection 实例已登记")
            self._collections[name] = col

    def get_collection(self, name: str) -> ConfigCollection[Any]:
        if name not in self._collections:
            raise LookupError(f"ref 目标未登记: {name}")
        return self._collections[name]

    def is_registered_collection(self, col: "ConfigNode") -> bool:
        from .collection import ConfigCollection

        if not isinstance(col, ConfigCollection):
            return False
        return any(c is col for c in self._collections.values())

    # ──────────────── 持久化根（file=）────────────────

    def register_root(self, node: ConfigNode, path: Path) -> None:
        self._require_registration(node)
        with self._execution_gate_sync():
            if node.deleted:
                raise ValueError("不能登记已删除的节点")
            if not node.is_root:
                raise ValueError("仅根节点可登记持久化文件")
            path = Path(path)
            if path.suffix.lower() not in {".yaml", ".yml"}:
                raise ValueError(f"持久化文件必须是 .yaml / .yml: {path}")
            with self._execution_condition:
                self._save_failures.pop(node.uid, None)
                self._roots[node.uid] = RootRecord(node=node, path=path)

    def _require_registration(self, node: ConfigNode) -> None:
        if node._is_workspace:
            raise ValueError("登记必须使用 live 节点")
        node._require_lifecycle_access()

    def unregister_root(self, node: ConfigNode) -> None:
        """解除 ``file=`` 持久化根登记（幂等）。

        与 ref 池 ``register_collection``（不可解除）不同：``_roots`` 允许显式摘掉，
        供插件配置等临时根在禁用后离开 ``flush`` / 防抖扫描集。
        调用方须先 ``commit`` 并完成对该根的落盘，再 unregister。
        """
        self._require_registration(node)
        with self._execution_gate_sync():
            with self._execution_condition:
                rec = self._roots.get(node.uid)
                if rec is not None and rec.node is node:
                    del self._roots[node.uid]
                    self._save_failures.pop(node.uid, None)

    def get_file(self, root: ConfigNode) -> Path | None:
        rec = self._roots.get(root.uid)
        return rec.path if rec is not None and rec.node is root else None

    def is_persist_root(self, node: ConfigNode) -> bool:
        rec = self._roots.get(node.uid)
        return rec is not None and rec.node is node

    def iter_persist_roots(self) -> Iterator[ConfigNode]:
        for rec in list(self._roots.values()):
            yield rec.node

    async def export(self, target: Path) -> None:
        """将已激活持久化根的已提交内存状态，以明文 YAML 导出到目标目录。

        不调用 flush，不修改运行文件或保存请求；忽略 UI 显隐，不含响应式字段。
        与提交共用执行入口，事务内禁止导出，避免混入未提交工作区。

        Args:
            target: 导出目录，保留注册文件相对公共父目录的路径结构。
        """
        if self.in_transaction:
            raise RuntimeError("事务或初始化内不能导出，请在事务结束后导出")
        async with self.execution_gate():
            records = [
                record
                for record in self._roots.values()
                if record.node.activation_state == NodeState.ACTIVE
            ]
            if not records:
                target.mkdir(parents=True, exist_ok=True)
                return
            blocked = [r.path for r in records if r.node.persist_blocked is not None]
            if blocked:
                # 备份不能静默少条目。
                raise ValueError(
                    "配置未完整加载，不能导出：" + "、".join(str(p) for p in blocked)
                )
            paths = [Path(os.path.abspath(record.path)) for record in records]
            base = Path(os.path.commonpath([path.parent for path in paths]))
            destinations = [target / path.relative_to(base) for path in paths]
            if len(set(destinations)) != len(destinations):
                raise ValueError("多个配置根关联同一导出文件")
            source_paths = {path.resolve() for path in paths}
            if any(
                destination.resolve() in source_paths for destination in destinations
            ):
                raise ValueError("明文导出不能覆盖运行中的配置文件")
            # 先完成全部序列化，成功后再写导出文件；始终读取 live，不激活副本。
            payloads = [
                record.node.model_dump(
                    mode="json",
                    context=ExportContext(audience="export"),
                )
                for record in records
            ]
            for destination, payload in zip(destinations, payloads, strict=True):
                _utils_io.write_file(destination, payload)

    # ──────────────── 全局执行入口 ────────────────

    def _enter_execution(self, waiter: _ExecutionWaiter) -> bool:
        """调用方持有 Condition；新申请不得绕过已经排队的等待者。"""
        if self._execution_owner is waiter.owner:
            self._execution_depth += 1
            return True
        if self._execution_owner is None and not self._execution_waiters:
            self._execution_owner = waiter.owner
            self._execution_depth = 1
            return True
        return False

    def _leave_execution(self, owner: ExecutionOwner) -> list[TransactionContext]:
        with self._execution_condition:
            if self._execution_owner is not owner:
                raise RuntimeError("非执行入口持有者，不能释放")
            self._execution_depth -= 1
            if self._execution_depth:
                return []
            completed = self._completed_transactions
            self._completed_transactions = []
            self._execution_owner = None
            while self._execution_waiters:
                waiter = self._execution_waiters.popleft()
                future = waiter.future
                if future is not None and (
                    future.done() or future.get_loop().is_closed()
                ):
                    continue
                waiter.granted = True
                self._execution_owner = waiter.owner
                self._execution_depth = 1
                if future is not None:

                    def wake(target: asyncio.Future[None] = future) -> None:
                        if not target.done():
                            target.set_result(None)

                    try:
                        future.get_loop().call_soon_threadsafe(wake)
                    except RuntimeError:
                        waiter.granted = False
                        self._execution_owner = None
                        self._execution_depth = 0
                        continue
                self._execution_condition.notify_all()
                break
            return completed

    @asynccontextmanager
    async def execution_gate(self) -> AsyncGenerator[None, None]:
        """按真实执行者重入；排队时不持节点锁，取消后归还已交接的资格。"""
        waiter = _ExecutionWaiter(execution_owner())
        with self._execution_condition:
            entered = self._enter_execution(waiter)
            if not entered:
                waiter.future = asyncio.get_running_loop().create_future()
                self._execution_waiters.append(waiter)
        if not entered:
            try:
                assert waiter.future is not None
                await waiter.future
            except BaseException:
                with self._execution_condition:
                    if waiter.granted:
                        self._leave_execution(waiter.owner)
                    elif waiter in self._execution_waiters:
                        self._execution_waiters.remove(waiter)
                raise
        try:
            self._ensure_save_worker()
            yield
        finally:
            for ctx in self._leave_execution(waiter.owner):
                await self._run_callbacks(ctx, rollback=False)

    @contextmanager
    def _execution_gate_sync(self) -> Generator[None, None, None]:
        waiter = _ExecutionWaiter(execution_owner())
        with self._execution_condition:
            if not self._enter_execution(waiter):
                try:
                    asyncio.get_running_loop()
                except RuntimeError:
                    pass
                else:
                    raise RuntimeError(
                        "执行入口已占用，请使用异步 transaction，不能阻塞事件循环"
                    )
                self._execution_waiters.append(waiter)
                try:
                    self._execution_condition.wait_for(lambda: waiter.granted)
                except BaseException:
                    if waiter.granted:
                        self._leave_execution(waiter.owner)
                    elif waiter in self._execution_waiters:
                        self._execution_waiters.remove(waiter)
                    raise
        try:
            yield
        finally:
            for ctx in self._leave_execution(waiter.owner):
                self._run_callbacks_sync(ctx, rollback=False)

    # ──────────────── 事务 ────────────────

    @property
    def in_transaction(self) -> bool:
        return self.current is not None

    @property
    def current(self) -> TransactionContext | None:
        ctx = self._txn.get()
        owner = execution_owner()
        while ctx is not None and ctx.owner is owner:
            if ctx.active:
                return ctx
            if not ctx.finishing_callbacks:
                break
            # 子边界已回退，其收尾仍读取父事务的有效工作区。
            ctx = ctx.parent
        return None

    @property
    def staging_scope(self) -> UUID | None:
        ctx = self.current
        return ctx.scope_id if ctx is not None else None

    def _register_staged(self, node: ConfigNode) -> None:
        ctx = self.current
        if ctx is not None:
            ctx.staged_nodes[id(node)] = weakref.ref(node)

    def _register_callback(
        self, callback: TransactionCallback, *, rollback: bool
    ) -> TransactionCallback:
        boundary = self._txn.get()
        if (
            boundary is None
            or boundary.finishing_callbacks
            or (ctx := self.current) is None
        ):
            raise RuntimeError("事务回调须在当前执行者的活动事务中登记")
        if not callable(callback):
            raise TypeError("事务回调必须可调用")
        asynchronous = inspect.iscoroutinefunction(
            callback
        ) or inspect.iscoroutinefunction(getattr(callback, "__call__", None))
        ancestor: TransactionContext | None = ctx
        while ancestor is not None:
            if asynchronous and not ancestor.asynchronous:
                raise TypeError("同步事务不能登记异步资源回调")
            ancestor = ancestor.parent
        callbacks = ctx.rollback_callbacks if rollback else ctx.commit_callbacks
        callbacks.append(callback)
        return callback

    def on_rollback[F: TransactionCallback](self, callback: F) -> F:
        """登记本次边界失败后的撤销，可作装饰器；须在活动事务内登记。

        配置和信号工作区撤销后逆序执行，失败只记录并继续，不重试或补偿。
        """
        self._register_callback(callback, rollback=True)
        return callback

    def on_commit[F: TransactionCallback](self, callback: F) -> F:
        """登记成功收尾；子边界向父层移交，根事务结束并释放最外层入口后执行。"""
        self._register_callback(callback, rollback=False)
        return callback

    async def _run_callbacks(self, ctx: TransactionContext, *, rollback: bool) -> None:
        callbacks = ctx.rollback_callbacks if rollback else ctx.commit_callbacks
        pending = list(reversed(callbacks)) if rollback else list(callbacks)
        ctx.rollback_callbacks.clear()
        ctx.commit_callbacks.clear()
        ctx.finishing_callbacks = True
        try:
            for callback in pending:
                try:
                    result = callback()
                    if inspect.isawaitable(result):
                        await result
                except (Exception, asyncio.CancelledError):
                    logger.opt(exception=True).warning("配置事务资源回调失败，继续收尾")
        finally:
            ctx.finishing_callbacks = False

    def _run_callbacks_sync(self, ctx: TransactionContext, *, rollback: bool) -> None:
        callbacks = ctx.rollback_callbacks if rollback else ctx.commit_callbacks
        pending = list(reversed(callbacks)) if rollback else list(callbacks)
        ctx.rollback_callbacks.clear()
        ctx.commit_callbacks.clear()
        ctx.finishing_callbacks = True
        try:
            for callback in pending:
                try:
                    result = callback()
                    if inspect.isawaitable(result):
                        if inspect.iscoroutine(result):
                            result.close()
                        raise TypeError("同步事务资源回调不能返回 awaitable")
                except (Exception, asyncio.CancelledError):
                    logger.opt(exception=True).warning("配置事务资源回调失败，继续收尾")
        finally:
            ctx.finishing_callbacks = False

    def _check_staged(self, ctx: TransactionContext) -> None:
        count = sum(
            len(node._stage_queue(ctx.scope_id))
            for ref in ctx.staged_nodes.values()
            if (node := ref()) is not None
        )
        if count:
            raise RuntimeError(f"事务返回前须 commit 当次 stage，残留 {count} 条")

    def _close_context(self, ctx: TransactionContext) -> None:
        ctx.active = False
        for ref in ctx.staged_nodes.values():
            if (node := ref()) is not None:
                node._discard_stage_scope(ctx.scope_id)
        ctx.staged_nodes.clear()
        ctx.registered.clear()
        ctx.persist_roots.clear()

    def _finish_root_transaction(
        self, ctx: TransactionContext, need_save: bool
    ) -> None:
        self._transaction_settled(need_save=need_save)
        if not ctx.committed:
            return
        self._publish_ui_commit(frozenset(ctx.ui_nodes))
        errors: list[Exception] = []
        for entry, group, field_name, value in ctx.triggers:
            try:
                self.apply_trigger_field(entry, group, field_name, value)
            except Exception as error:
                errors.append(error)
        if errors:
            raise ConfigAggregateError(errors)

    @asynccontextmanager
    async def transaction(
        self, *, new_boundary: bool = False, _local: bool = False
    ) -> AsyncGenerator[None, None]:
        """默认加入当前事务；新边界成功向父层合并，只有根事务发布 live。"""
        parent = self.current
        if parent is not None and not new_boundary:
            yield
            return
        caller = self._txn.get()
        need_save = False
        ctx: TransactionContext | None = None
        async with self.execution_gate() if parent is None else nullcontext():
            ctx = TransactionContext(parent=parent)
            if caller is not None and caller.owner is ctx.owner:
                ctx.finishing_callbacks = caller.finishing_callbacks
            token = self._txn.set(ctx)
            failed = False
            try:
                try:
                    bridge = None if _local else transaction_bridge.get()
                    if bridge is not None:
                        await bridge.begin()
                    try:
                        yield
                        if bridge is not None:
                            self._check_staged(ctx)
                    except BaseException:
                        if bridge is not None:
                            await bridge.end(commit=False)
                        raise
                    published_error = (
                        await bridge.end(commit=True) if bridge is not None else None
                    )
                    need_save = self.COMMIT(ctx)
                except BaseException:
                    self.ROLLBACK(ctx)
                    failed = True
                    raise
                finally:
                    self._close_context(ctx)
            finally:
                try:
                    if failed:
                        await self._run_callbacks(ctx, rollback=True)
                finally:
                    self._txn.reset(token)
                    if parent is None:
                        try:
                            self._finish_root_transaction(ctx, need_save)
                        finally:
                            if ctx.committed:
                                self._completed_transactions.append(ctx)
        if published_error is not None:
            raise published_error

    @contextmanager
    def transaction_sync(
        self, *, new_boundary: bool = False, _local: bool = False
    ) -> Generator[None, None, None]:
        """同步等价入口；事件循环内竞争时拒绝阻塞，工作线程可以排队。"""
        parent = self.current
        if parent is not None and not new_boundary:
            yield
            return
        caller = self._txn.get()
        need_save = False
        ctx: TransactionContext | None = None
        with self._execution_gate_sync() if parent is None else nullcontext():
            ctx = TransactionContext(parent=parent, asynchronous=False)
            if caller is not None and caller.owner is ctx.owner:
                ctx.finishing_callbacks = caller.finishing_callbacks
            token = self._txn.set(ctx)
            failed = False
            try:
                try:
                    bridge = None if _local else transaction_bridge.get()
                    if bridge is not None:
                        bridge.begin_sync()
                    try:
                        yield
                        if bridge is not None:
                            self._check_staged(ctx)
                    except BaseException:
                        if bridge is not None:
                            bridge.end_sync(commit=False)
                        raise
                    published_error = (
                        bridge.end_sync(commit=True) if bridge is not None else None
                    )
                    need_save = self.COMMIT(ctx)
                except BaseException:
                    self.ROLLBACK(ctx)
                    failed = True
                    raise
                finally:
                    self._close_context(ctx)
            finally:
                try:
                    if failed:
                        self._run_callbacks_sync(ctx, rollback=True)
                finally:
                    self._txn.reset(token)
                    if parent is None:
                        try:
                            self._finish_root_transaction(ctx, need_save)
                        finally:
                            if ctx.committed:
                                self._completed_transactions.append(ctx)
        if published_error is not None:
            raise published_error

    @contextmanager
    def _signal_view(
        self, parent: TransactionContext | None
    ) -> Iterator[TransactionContext]:
        """绑定信号瞬时视图。宿主已持有执行入口，本地只保留现场订阅和资源回调。"""
        ctx = TransactionContext(parent=parent)
        token = self._txn.set(ctx)
        try:
            yield ctx
        except BaseException:
            self.ROLLBACK(ctx)
            self._close_context(ctx)
            raise
        else:
            # 宿主镜像只存活到本次响应，现场自行创建的配置仍跟随原事务。
            retained = []
            for unit in ctx.registered:
                if isinstance(unit, type) or unit._remote is None:
                    retained.append(unit)
                else:
                    unit._ROLLBACK(ctx)
            ctx.registered = retained
            ctx.persist_roots = {
                uid: item
                for uid, item in ctx.persist_roots.items()
                if item[0]._remote is None
            }
            if not ctx.has_signal_effects:
                self._close_context(ctx)
        finally:
            self._txn.reset(token)

    async def _rollback_signal(self, ctx: TransactionContext) -> None:
        """回退只撤销本项。回调和原生子事务一样，仍可读取前面已接受的现场修改。"""
        token = self._txn.set(ctx)
        try:
            self.ROLLBACK(ctx)
            self._close_context(ctx)
            await self._run_callbacks(ctx, rollback=True)
        finally:
            self._txn.reset(token)

    async def _commit_signals(self, scopes: list[TransactionContext]) -> None:
        """按宿主确认的次序发布整批现场修改，再运行根事务收尾回调。"""
        parent = self.current
        for ctx in scopes:
            ctx.parent = parent
            try:
                need_save = self.COMMIT(ctx)
            finally:
                self._close_context(ctx)
            if parent is None:
                self._finish_root_transaction(ctx, need_save)
        if parent is None:
            for ctx in scopes:
                await self._run_callbacks(ctx, rollback=False)

    def _register_workspace(self, unit: WorkspaceUnit) -> None:
        ctx = self.current
        if ctx is not None and not any(item is unit for item in ctx.registered):
            ctx.registered.append(unit)

    def COMMIT(self, ctx: TransactionContext) -> bool:
        self._check_staged(ctx)
        if ctx.parent is None and self._change_pending:
            # 字段订阅可能在等待时遇到封口，发布 live 前复检。
            for entry, group, field, value in ctx.triggers:
                if value:
                    self.check_trigger_start(entry, group, field)
        for unit in ctx.registered:
            if isinstance(unit, type):
                unit._COMMIT_signal(ctx)
            else:
                unit._COMMIT(ctx)
            if ctx.parent is not None and not any(
                item is unit for item in ctx.parent.registered
            ):
                ctx.parent.registered.append(unit)
        need_save = False
        if ctx.parent is not None:
            ctx.parent.persist_roots.update(ctx.persist_roots)
            ctx.parent.triggers.extend(ctx.triggers)
            ctx.parent.ui_nodes.update(ctx.ui_nodes)
            ctx.parent.rollback_callbacks.extend(ctx.rollback_callbacks)
            ctx.parent.commit_callbacks.extend(ctx.commit_callbacks)
            ctx.rollback_callbacks.clear()
            ctx.commit_callbacks.clear()
        else:
            for uid, (root, from_file) in ctx.persist_roots.items():
                record = self._roots.get(uid)
                if record is not None and record.node is root:
                    record.revision += 1
                    if from_file:
                        record.loaded_revision = record.revision
                    need_save = True
        ctx.committed = True
        receipt = commit_receipt.get()
        if ctx.parent is None and receipt is not None and receipt.owner is ctx.owner:
            receipt.published = True
        return need_save

    def ROLLBACK(self, ctx: TransactionContext) -> None:
        for unit in ctx.registered:
            if isinstance(unit, type):
                unit._ROLLBACK_signal(ctx)
            else:
                unit._ROLLBACK(ctx)

    # ──────────────── 节点 commit 串行 ────────────────

    def in_node_commit(self, node: ConfigNode) -> bool:
        owner = execution_owner()
        return any(
            frame.active and frame.owner is owner and frame.node_id == id(node)
            for frame in self._committing_nodes.get()
        )

    @asynccontextmanager
    async def node_commit(self, node: ConfigNode) -> AsyncGenerator[None, None]:
        """完整批次先取得全局入口，再取节点锁；同执行者嵌套重入。"""
        async with self.execution_gate():
            if self.in_node_commit(node):
                yield
                return
            lock = node._commit_lock
            if lock is None:
                lock = asyncio.Lock()
                node._commit_lock = lock
            await lock.acquire()
            frame = _NodeCommit(id(node))
            token = self._committing_nodes.set((*self._committing_nodes.get(), frame))
            try:
                yield
            finally:
                frame.active = False
                self._committing_nodes.reset(token)
                lock.release()

    # ──────────────── 防抖落盘 ────────────────

    @property
    def persistence_errors(self) -> tuple[PersistenceFailure, ...]:
        with self._execution_condition:
            return tuple(
                PersistenceFailure(
                    root_id=uid,
                    path=failure.record.path,
                    phase=failure.error.phase,
                    error_type=type(failure.error.cause).__name__,
                    retry_count=failure.retry_count,
                    next_retry_at=failure.next_retry_at,
                )
                for uid, failure in self._save_failures.items()
            )

    def _transaction_settled(self, *, need_save: bool) -> None:
        with self._execution_condition:
            if need_save:
                self._save_requested = True
            if self._save_requested or self._save_failures:
                self._save_deadline = self._clock() + self._debounce_seconds
        self._notify_save_worker()

    def schedule_debounced_save(self) -> None:
        """登记请求；重置计时，不取消正在执行的写入。"""
        self._transaction_settled(need_save=True)

    def _next_save_due(self) -> float | None:
        with self._execution_condition:
            for uid, failure in tuple(self._save_failures.items()):
                if self._roots.get(uid) is not failure.record:
                    del self._save_failures[uid]
            deadlines = [self._save_deadline] if self._save_requested else []
            deadlines.extend(
                max(failure.next_retry_at, self._save_deadline)
                for failure in self._save_failures.values()
                if failure.next_retry_at is not None
            )
        return min(deadlines) if deadlines else None

    def _ensure_save_worker(self) -> None:
        if self._next_save_due() is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        with self._execution_condition:
            if self._save_handle is not None and not self._save_handle.done():
                return
            self._save_loop = loop
            self._save_event = asyncio.Event()
            # 只移除配置执行上下文；保留日志追踪等其它 ContextVar。
            context = copy_context()
            context.run(self._txn.set, None)
            context.run(self._committing_nodes.set, ())
            self._save_handle = loop.create_task(self._save_worker(), context=context)
            self._save_handle.add_done_callback(self._save_worker_done)

    def _notify_save_worker(self) -> None:
        self._ensure_save_worker()
        with self._execution_condition:
            loop, event = self._save_loop, self._save_event
            if loop is not None and event is not None and not loop.is_closed():
                try:
                    loop.call_soon_threadsafe(event.set)
                except RuntimeError:
                    # 其它线程提交时，所属循环可能刚刚退出；请求留待后续入口处理。
                    pass

    def _save_worker_done(self, task: asyncio.Task[None]) -> None:
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            logger.error(f"配置保存执行器异常：{type(error).__name__}")
        else:
            # 其它线程可能在执行器退出与 Task 标记 done 之间登记了新请求。
            self._ensure_save_worker()

    async def _save_worker(self) -> None:
        event = self._save_event
        assert event is not None
        while True:
            event.clear()
            # 先清唤醒位再读取期限，避免其它线程的新请求被随后 clear 吞掉。
            deadline = self._next_save_due()
            if deadline is None:
                return
            delay = deadline - self._clock()
            if delay > 0:
                try:
                    await asyncio.wait_for(event.wait(), timeout=delay)
                except TimeoutError:
                    pass
                else:
                    continue
            async with self.execution_gate():
                due = self._next_save_due()
                if due is None or due > self._clock():
                    continue
                with self._execution_condition:
                    full = self._save_requested and self._save_deadline <= self._clock()
                    if full:
                        self._save_requested = False
                try:
                    await self._debounced_save_impl(full=full)
                except BaseException:
                    # 退出 / 取消不能把尚未完成的一轮误记为已经保存。
                    with self._execution_condition:
                        self._save_requested = True
                    raise

    def _record_save_failure(
        self,
        record: RootRecord,
        error: ConfigPersistenceError,
        *,
        force: bool,
    ) -> None:
        with self._execution_condition:
            previous = self._save_failures.get(record.node.uid)
            count = previous.retry_count if previous is not None else 0
            if (
                previous is not None
                and not force
                and isinstance(previous.error.cause, OSError)
            ):
                count += 1
            next_retry = None
            if isinstance(error.cause, OSError) and count < len(
                self._save_retry_delays
            ):
                next_retry = self._clock() + self._save_retry_delays[count]
            self._save_failures[record.node.uid] = _SaveFailure(
                record=record,
                revision=record.revision,
                error=error,
                retry_count=count,
                next_retry_at=next_retry,
            )
        if previous is None:
            logger.warning(
                f"配置保存失败：{record.path}（{type(error.cause).__name__}）"
            )
        if (
            isinstance(error.cause, OSError)
            and count >= len(self._save_retry_delays)
            and (
                previous is None or previous.retry_count < len(self._save_retry_delays)
            )
        ):
            logger.error(f"配置保存自动重试已耗尽：{record.path}")

    async def _debounced_save_impl(
        self,
        *,
        full: bool = True,
        force: bool = False,
        written: set[Path] | None = None,
    ) -> list[ConfigPersistenceError]:
        """调用方持执行入口；逐根隔离失败，同步原子写入期间不让出稳定状态。"""
        errors: list[ConfigPersistenceError] = []
        for root in self.iter_persist_roots():
            record = self._roots.get(root.uid)
            if record is None or record.node is not root:
                continue
            failure = self._save_failures.get(root.uid)
            if failure is None and record.persisted_revision == record.revision:
                if not force or record.path.is_file():
                    continue
            if not force:
                if failure is not None:
                    if isinstance(failure.error.cause, OSError):
                        if (
                            failure.next_retry_at is None
                            or failure.next_retry_at > self._clock()
                        ):
                            continue
                    elif failure.revision == record.revision:
                        continue
                elif not full:
                    continue
            # 构造先登记、激活在后；未激活根没有可保存状态。
            if root.activation_state != NodeState.ACTIVE:
                continue
            if root.persist_blocked is not None:
                # 不抛：退出时的 flush 还要接着收尾；按根只记一次。
                if root.uid not in self._persist_blocked_logged:
                    self._persist_blocked_logged.add(root.uid)
                    logger.error(
                        f"配置加载出错，不写回以免丢失未加载的内容：{record.path}"
                        f"（{root.persist_blocked}）"
                    )
                continue
            phase: Literal["export", "write"] = "export"
            try:
                payload = await root.to_dict()
                if self._roots.get(root.uid) is not record:
                    continue
                phase = "write"
                # 激活、还原也会推进修订号，内容相同就保留原文件。
                if (
                    not record.path.is_file()
                    or _utils_io.read_dict_file(record.path, allow_empty=True)
                    != payload
                ):
                    _utils_io.write_file(record.path, payload)
                    if written is not None:
                        written.add(record.path.absolute())
            except Exception as exc:
                if self._roots.get(root.uid) is not record:
                    continue
                error = ConfigPersistenceError(path=record.path, phase=phase, cause=exc)
                self._record_save_failure(record, error, force=force)
                errors.append(error)
            else:
                record.persisted_revision = record.revision
                with self._execution_condition:
                    recovered = self._save_failures.pop(root.uid, None)
                if recovered is not None:
                    logger.info(f"配置保存已恢复：{record.path}")
        return errors

    async def flush(self, *, written: set[Path] | None = None) -> None:
        """跳过防抖并尝试全部根；成功代表本轮已写盘，区别于内存 commit。"""
        if self.in_transaction:
            raise RuntimeError("事务或信号回调内不能 flush，请在事务结束后保存")
        if (bridge := transaction_bridge.get()) is not None:
            await bridge.flush()
        try:
            async with self.execution_gate():
                with self._execution_condition:
                    self._save_requested = False
                try:
                    errors = await self._debounced_save_impl(
                        force=True, written=written
                    )
                except BaseException:
                    with self._execution_condition:
                        self._save_requested = True
                    raise
                if errors:
                    raise ConfigAggregateError(list(errors))
        finally:
            self._notify_save_worker()


config_manager = ConfigManager()
"""全局单例。"""


# core/__init__.py 先加载本模块；单例就绪后再导入依赖它的节点类型。
from .node import ConfigNode, ExportContext, NodeState  # noqa: E402
