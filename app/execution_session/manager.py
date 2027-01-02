"""在后端事件循环内仲裁执行会话，所有占位和计数变更均不跨 await。"""

import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from itertools import count
from typing import Self
from uuid import uuid4

from .errors import (
    SessionCleanupUnconfirmed,
    SessionConflict,
    SessionOpeningCleanupRequired,
    SessionReadyTimeout,
    SessionUnavailable,
    SessionUnsupported,
)
from .lifecycle_log import close_reason, lifecycle_event, lifecycle_scope
from .local_user_session.settings import (
    LocalChannel,
    LocalSessionConfig,
    LocalSessionMode,
    LocalSessionSettings,
)
from .provider import ExecutionSessionProvider, OpeningCancellation, WorkerHandle
from .types import (
    CloseMode,
    CloseResult,
    ExecutionSessionDisabledReason,
    ExecutionSessionOption,
    ExecutionSessionTarget,
    ReadySession,
    SessionControlMode,
    SessionOrigin,
    WorkerLaunchSpec,
)


@dataclass
class _Slot:
    generation: int
    provider: ExecutionSessionProvider
    ready: asyncio.Task[ReadySession]
    cancel: OpeningCancellation
    close_token: str = field(default_factory=lambda: uuid4().hex)
    drained: asyncio.Event = field(default_factory=asyncio.Event)
    task_holders: int = 0
    task_names: Counter[str] = field(default_factory=Counter)
    manual_pins: int = 0
    preview_attached: bool = False
    lease_issued: bool = False
    origin: SessionOrigin = "task_created"
    control_mode: SessionControlMode = "mas"
    task_finished: bool = False
    unavailable: bool = False
    unconfirmed_workers: list[WorkerHandle] = field(default_factory=list)
    control_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    idle: asyncio.TimerHandle | None = None
    closing: asyncio.Task[CloseResult] | None = None
    closing_for_idle: bool = False
    closing_for_user: bool = False
    logoff_error: str | None = None
    recheck: asyncio.Task[None] | None = None


class SessionWorkPlan:
    """队列保活到整轮结束；展示的待执行数则按每个托管推进，两者不互相替代。"""

    def __init__(
        self,
        manager: "ExecutionSessionManager",
        pending: Counter[ExecutionSessionTarget],
    ) -> None:
        self._manager = manager
        self._reserved = set(pending)
        self._pending = pending

    def dequeue(self, target: ExecutionSessionTarget) -> None:
        if self._pending[target] > 0:
            self._pending[target] -= 1
            self._manager._pending[target] -= 1
            if not self._manager._pending[target]:
                del self._manager._pending[target]

    def __call__(self) -> None:
        # 可多次调用：受理异常与正常收尾均使用同一释放入口。
        while self._reserved:
            target = self._reserved.pop()
            if remaining := self._pending.pop(target, 0):
                self._manager._pending[target] -= remaining
                if not self._manager._pending[target]:
                    del self._manager._pending[target]
            self._manager._planned[target] -= 1
            if not self._manager._planned[target]:
                del self._manager._planned[target]
                if slot := self._manager._slots.get(target):
                    self._manager._reschedule(target, slot)


class SessionLease:
    def __init__(
        self,
        manager: "ExecutionSessionManager",
        slot: _Slot,
        session: ReadySession,
        preview: bool = False,
        task_name: str = "",
    ):
        self._manager = manager
        self._slot = slot
        self.session = session
        self.generation = slot.generation
        self._released = False
        self._preview = preview
        self._task_name = task_name

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.release()

    def release(self, *, abandoned: bool = False) -> None:
        if not self._released:
            self._released = True
            self._manager._release(
                self.session.target,
                self._slot,
                abandoned=abandoned,
                preview=self._preview,
                task_name=self._task_name,
            )

    async def spawn_worker(self, spec: WorkerLaunchSpec) -> WorkerHandle:
        slot = self._manager._slots.get(self.session.target)
        if (
            self._released
            or slot is not self._slot
            or slot.generation != self.generation
            or slot.unavailable
            or slot.closing
            or self._manager._quitting
        ):
            raise SessionUnavailable("执行会话租约已失效")
        try:
            return await slot.provider.spawn_worker(self.session, worker_spec=spec)
        except SessionCleanupUnconfirmed:
            self.worker_cleanup_failed()
            raise

    def worker_cleanup_failed(self, worker: WorkerHandle | None = None) -> None:
        """隔离当前登录代次。已签发的其他租约也不能继续启动执行器。"""
        slot = self._slot
        if self._manager._slots.get(self.session.target) is not slot:
            return
        slot.unavailable = True
        slot.logoff_error = "worker_cleanup_unverified"
        if worker is not None:
            slot.unconfirmed_workers.append(worker)
        if slot.idle:
            slot.idle.cancel()
            slot.idle = None


class ExecutionSessionManager:
    def __init__(
        self,
        *,
        grace: float = 60,
        local_config: LocalSessionConfig | None = None,
        recheck_interval: float = 1.0,
        recheck_timeout: float = 60.0,
        on_task_session_ready: Callable[[ReadySession], None] | None = None,
    ) -> None:
        self._grace = grace
        self._local_config = local_config
        self._recheck_interval = recheck_interval
        self._recheck_timeout = recheck_timeout
        self._on_task_session_ready = on_task_session_ready
        self._rdp_environment_busy = False
        self._sealed: set[ExecutionSessionTarget] = set()
        self._providers: dict[str, ExecutionSessionProvider] = {}
        self._slots: dict[ExecutionSessionTarget, _Slot] = {}
        self._planned: Counter[ExecutionSessionTarget] = Counter()
        self._pending: Counter[ExecutionSessionTarget] = Counter()
        self._generations = count(1)
        self._quitting = False

    def register(self, provider: ExecutionSessionProvider) -> None:
        if provider.kind in self._providers:
            raise ValueError(f"重复注册执行会话：{provider.kind}")
        self._providers[provider.kind] = provider

    def options(self, *, queue_item: bool) -> list[ExecutionSessionOption]:
        options = [ExecutionSessionOption("main", "主桌面")]
        if queue_item:
            options.insert(0, ExecutionSessionOption("inherit", "跟随托管设置"))
        # 列表是配置目录，不是准入凭证。忙、模式不符或本次不可用时不隐藏已保存目标。
        settings = self.configured_settings()
        catalog = {"child_session": "桌面分身"}
        if settings is not None:
            catalog.update(
                (f"local_user:{channel.id}", f"{channel.username} 会话")
                for channel in settings.channels
            )
        listed: set[str] = set()
        for provider in self._providers.values():
            if self._available_kind(provider.kind):
                for option in provider.list_targets():
                    if settings is None:
                        catalog.setdefault(option.value, option.label)
                    listed.add(option.value)
        for value, label in catalog.items():
            target = ExecutionSessionTarget.resolve(value)
            reason: ExecutionSessionDisabledReason | None = None
            if settings is not None and settings.mode_stale(target):
                reason = "mode_mismatch"
            elif target.kind not in self._providers:
                reason = "unsupported"
            elif value not in listed:
                reason = "unavailable"
            else:
                try:
                    self._admission_provider(target, allow_idle_wait=True)
                except SessionUnavailable:
                    reason = "unavailable"
            options.append(
                ExecutionSessionOption(value, label, reason is not None, reason)
            )
        return options

    def _available_kind(self, kind: str) -> bool:
        if self._quitting or self._rdp_environment_busy:
            return False
        if self._local_config is None:
            return True
        mode = self.local_mode()
        if kind == "child_session":
            return mode == "desktop-session" and not self._kind_occupied("local_user")
        if kind == "local_user":
            return mode == "local-rdp" and not self._kind_occupied("child_session")
        return True

    def _require_kind(self, target: ExecutionSessionTarget) -> None:
        if target.kind == "main":
            return
        if target in self._sealed:
            raise SessionConflict("session_closing")
        if not self._available_kind(target.kind):
            raise SessionConflict("local_session_mode_busy")
        if target.kind == "local_user" and self._local_config is not None:
            if not any(
                row.id == target.channel_id for row in self.local_settings().channels
            ):
                raise SessionUnavailable("local_channel_missing")

    def in_use(self, target: ExecutionSessionTarget) -> bool:
        slot = self._slots.get(target)
        return bool(slot and slot.task_holders)

    def has_work(self, target: ExecutionSessionTarget) -> bool:
        """Whether this target has admitted work, including work still queued."""
        return bool(self._planned[target]) or self.in_use(target)

    def work_status(
        self, target: ExecutionSessionTarget
    ) -> dict[str, bool | list[str]]:
        slot = self._slots.get(target)
        return {
            "activeTasks": self.in_use(target),
            "pendingTasks": bool(self._pending[target]),
            "activeTaskNames": list(slot.task_names) if slot else [],
        }

    def reserve_work(
        self, targets: Iterable[ExecutionSessionTarget]
    ) -> SessionWorkPlan:
        """已受理但尚未轮到的任务沿用会话；登记本身不启动分身。"""
        pending = Counter(target for target in targets if target.kind != "main")
        for target in pending:
            self.check_work_admission(target)
        if len({target.kind for target in pending}) > 1:
            raise SessionConflict("local_session_modes_conflict")
        self._planned.update(pending.keys())
        self._pending.update(pending)
        for target in pending:
            if (slot := self._slots.get(target)) and slot.idle:
                slot.idle.cancel()
                slot.idle = None

        return SessionWorkPlan(self, pending)

    def _kind_occupied(self, kind: str) -> bool:
        provider = self._providers.get(kind)
        return (
            any(target.kind == kind for target in self._slots)
            or any(target.kind == kind for target in self._sealed)
            or any(target.kind == kind for target in self._planned)
            or (provider is not None and provider.is_active())
        )

    def local_mode(self) -> LocalSessionMode:
        return self.local_settings().mode

    def configured_settings(self) -> LocalSessionSettings | None:
        """未启用模式配置的平台不把运行错误解释为用户已切换模式。"""
        return self._local_config.read() if self._local_config is not None else None

    def local_settings(self) -> LocalSessionSettings:
        return self.configured_settings() or LocalSessionSettings(
            mode="desktop-session", channels=[]
        )

    def local_mode_busy(self) -> bool:
        return (
            self._rdp_environment_busy
            or self._quitting
            or self._kind_occupied("child_session")
            or self._kind_occupied("local_user")
        )

    @contextmanager
    def rdp_environment_operation(
        self, *, expected_mode: LocalSessionMode | None = None
    ) -> Iterator[None]:
        if self.local_mode_busy():
            raise SessionConflict("local_session_mode_busy")
        if expected_mode is not None and self.local_mode() != expected_mode:
            raise SessionConflict("local_session_mode_busy")
        self._rdp_environment_busy = True
        try:
            yield
        finally:
            self._rdp_environment_busy = False

    async def set_local_mode(
        self,
        mode: LocalSessionMode,
        *,
        expected: LocalSessionMode,
        feature_enabled: Callable[[LocalSessionMode], bool | None],
        check_only: bool = False,
    ) -> None:
        if self._local_config is None:
            raise SessionUnsupported("local_preview_unavailable")
        if self.local_mode() != expected:
            raise SessionConflict("session_mode_changed")
        if expected == mode:
            return
        # 与新任务、预览和其他环境操作共用占位；预检与提交各自重新查询，不缓存许可。
        with self.rdp_environment_operation():
            try:
                enabled = await asyncio.to_thread(feature_enabled, expected)
            except Exception as error:
                raise SessionConflict("session_mode_unknown") from error
            if enabled is None:
                raise SessionConflict("session_mode_unknown")
            if enabled:
                raise SessionConflict("session_mode_enabled")
            if self._quitting or any(
                self._kind_occupied(kind) for kind in ("child_session", "local_user")
            ):
                raise SessionConflict("local_session_mode_busy")
            settings = self._local_config.read()
            if settings.mode != expected:
                raise SessionConflict("session_mode_changed")
            if not check_only:
                settings.mode = mode
                self._local_config.write(settings)

    async def bind_local_channel(
        self, bind: Callable[[list[LocalChannel]], Awaitable[LocalChannel]]
    ) -> None:
        if self._local_config is None:
            raise SessionUnsupported("local_preview_unavailable")
        # 凭据与通道分文件保存。等凭据落盘期间阻止切换模式或打开会话。
        with self.rdp_environment_operation(expected_mode="local-rdp"):
            settings = self._local_config.read()
            channel = await bind(settings.channels)
            if self._quitting or self._local_config.read() != settings:
                raise SessionConflict("local_session_mode_busy")
            settings.channels = [
                item for item in settings.channels if item.id != channel.id
            ]
            settings.channels.append(channel)
            self._local_config.write(settings)

    def quit_activity(self, kind: str) -> tuple[bool, bool]:
        """Report provider occupancy and admitted tasks; do not change either."""
        active_tasks = any(target.kind == kind for target in self._planned) or any(
            target.kind == kind and slot.task_holders
            for target, slot in self._slots.items()
        )
        return self._kind_occupied(kind), active_tasks

    @property
    def active(self) -> bool:
        return bool(self._slots)

    @property
    def sealed(self) -> frozenset[ExecutionSessionTarget]:
        return frozenset(self._sealed)

    @contextmanager
    def seal(self, target: ExecutionSessionTarget) -> Iterator[None]:
        if self._rdp_environment_busy:
            raise SessionConflict("local_session_mode_busy")
        if target in self._sealed:
            raise SessionConflict("session_closing")
        self._sealed.add(target)
        try:
            yield
        finally:
            self._sealed.remove(target)

    def preview(self, target: ExecutionSessionTarget, attached: bool) -> None:
        if slot := self._slots.get(target):
            slot.preview_attached = attached

    def control_mode(self, target: ExecutionSessionTarget) -> SessionControlMode | None:
        slot = self._slots.get(target)
        return slot.control_mode if slot else None

    def cleanup_pending(self, target: ExecutionSessionTarget) -> bool:
        slot = self._slots.get(target)
        return slot is not None and (slot.unavailable or slot.closing is not None)

    def close_token(self, target: ExecutionSessionTarget) -> str | None:
        slot = self._slots.get(target)
        if (
            slot
            and (not slot.unavailable or slot.logoff_error)
            and not slot.closing
            and slot.ready.done()
            and not slot.ready.cancelled()
            and slot.ready.exception() is None
        ):
            return slot.close_token
        return None

    async def set_control_mode(
        self, target: ExecutionSessionTarget, mode: SessionControlMode
    ) -> None:
        if self._quitting:
            raise SessionConflict("session_closing")
        slot = self._slots.get(target)
        if slot is None:
            raise SessionUnavailable("session_closed")
        async with slot.control_lock:
            if (
                self._slots.get(target) is not slot
                or not slot.ready.done()
                or slot.unavailable
            ):
                raise SessionUnavailable("session_closed")
            if self._quitting or slot.closing or target in self._sealed:
                raise SessionConflict("session_closing")
            # 在宿主确认新输入模式前保持会话，不能让旧的闲置计时器抢先关闭。
            slot.manual_pins += 1
            slot.drained.clear()
            if slot.idle:
                slot.idle.cancel()
                slot.idle = None
            previous = slot.control_mode
            if mode == "manual":
                # 若宿主已解锁输入但回执丢失，停机仍须保护用户的应用。
                slot.control_mode = "manual"
                slot.task_finished = False
            try:
                await slot.provider.set_control_mode(mode)
                if mode == "mas" and previous != mode:
                    slot.control_mode = "mas"
            finally:
                self._release(target, slot, preview=True)

    def preview_transport_lost(self, target: ExecutionSessionTarget) -> None:
        """失去预览连接只回收该传输；它不证明 Windows 已注销，也不是注销授权。"""
        slot = self._slots.get(target)
        if (
            slot is None
            or slot.unavailable
            or not slot.ready.done()
            or slot.ready.cancelled()
            or slot.ready.exception() is not None
        ):
            return
        slot.preview_attached = False
        slot.unavailable = True
        if not slot.closing:
            # 不停止或取消已经运行的任务。等实际租约归还后只断开原连接，
            # 即使它是 MAS 管理的。已单独提交的显式注销/应用退出由原请求完成。
            self._begin_close(target, slot, True, "disconnect")

    def _admission_provider(
        self, target: ExecutionSessionTarget, *, allow_idle_wait: bool
    ) -> ExecutionSessionProvider:
        self._require_kind(target)
        provider = self._providers.get(target.kind)
        if provider is None:
            raise SessionUnsupported(f"未注册执行会话：{target.kind}")
        if slot := self._slots.get(target):
            if slot.logoff_error:
                raise SessionCleanupUnconfirmed(slot.logoff_error)
            if slot.unavailable or (
                slot.ready.done()
                and (slot.ready.cancelled() or slot.ready.exception() is not None)
            ):
                raise SessionUnavailable("session_closed")
            # 正常闲置回收可以排队等下一代次；用户显式关闭或失败收尾不能接单。
            if slot.cancel.is_set() or (
                slot.closing is not None
                and not (
                    allow_idle_wait and (slot.closing_for_idle or slot.closing_for_user)
                )
            ):
                raise SessionConflict("session_closing")
            return provider
        for other in self._providers.values():
            if (
                other.kind in provider.conflicts_with()
                or provider.kind in other.conflicts_with()
            ):
                if self._kind_occupied(other.kind):
                    raise SessionConflict(f"与 {other.kind} 会话冲突")
        return provider

    def check_work_admission(
        self, target: ExecutionSessionTarget, *, require_listed: bool = False
    ) -> None:
        """只检查是否能接单；不占位，不启动或重开 Windows 会话。"""
        if target.kind == "main":
            return
        provider = self._admission_provider(target, allow_idle_wait=True)
        if (
            require_listed
            or (target.kind == "local_user" and self._local_config is not None)
        ) and not any(option.value == target.ref for option in provider.list_targets()):
            raise SessionUnsupported("local_session_interactive_launcher_unavailable")

    def _reserve(self, target: ExecutionSessionTarget, origin: SessionOrigin) -> _Slot:
        provider = self._admission_provider(target, allow_idle_wait=False)
        if slot := self._slots.get(target):
            if slot.idle:
                slot.idle.cancel()
                slot.idle = None
            return slot
        # A catalog may bind one equivalent provider adapter to each channel.
        # The slot then never applies another channel's control or close action.
        bind = getattr(provider, "bind_target", None)
        if bind is not None:
            provider = bind(target)
        cancel = OpeningCancellation()
        mode: SessionControlMode = "mas" if origin == "task_created" else "manual"
        slot = _Slot(
            next(self._generations),
            provider,
            asyncio.create_task(self._start(provider, target, cancel, mode)),
            cancel,
            origin=origin,
            control_mode=mode,
        )
        self._slots[target] = slot
        return slot

    async def _start(
        self,
        provider: ExecutionSessionProvider,
        target: ExecutionSessionTarget,
        cancel: asyncio.Event,
        mode: SessionControlMode,
    ) -> ReadySession:
        probe = await asyncio.to_thread(provider.probe_environment)
        if not probe.available:
            raise SessionUnavailable(probe.reason)
        if cancel.is_set():
            raise asyncio.CancelledError
        session = await provider.ensure_ready(
            target, cancel_event=cancel, control_mode=mode
        )
        if session.target != target:
            raise SessionUnavailable("就绪会话与申请目标不符")
        if (
            session.adopted
            and (slot := self._slots.get(target)) is not None
            and slot.cancel is cancel
        ):
            slot.origin = "adopted"
            slot.control_mode = "manual"
        return session

    async def acquire_session_lease(
        self,
        target: ExecutionSessionTarget,
        *,
        timeout: float | None = None,
        preview: bool = False,
        for_task: bool = False,
        task_name: str = "",
        on_task_reserved: Callable[[], None] | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> SessionLease:
        if cancel_event and cancel_event.is_set():
            raise asyncio.CancelledError
        if timeout is None:
            # 本地多用户的预览和任务都需覆盖 45 秒握手、120 秒登录确认及环境检查。
            timeout = 180 if target.kind == "local_user" else 120
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        stop = asyncio.create_task(cancel_event.wait()) if cancel_event else None
        slot: _Slot | None = None

        async def wait_for(task: asyncio.Task) -> None:
            done, _ = await asyncio.wait(
                [task, stop] if stop else [task],
                timeout=max(0, deadline - loop.time()),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if cancel_event and cancel_event.is_set():
                raise asyncio.CancelledError
            if task not in done:
                raise SessionReadyTimeout("等待执行会话就绪超时")

        try:
            # 同一目标的显式注销先取得关闭权时，任务在原租约/托管锁之外
            # 等确认，然后重新申请。不要因等待者取消而取消已提交的 Windows 操作。
            while (
                not self._quitting
                and target not in self._sealed
                and (previous := self._slots.get(target)) is not None
                and (
                    previous.closing_for_idle
                    or (previous.closing_for_user and not preview)
                )
                and (closing := previous.closing) is not None
            ):
                explicit = previous.closing_for_user
                await wait_for(closing)
                if explicit and not (result := closing.result()).closed:
                    raise SessionCleanupUnconfirmed(result.reason or "close_unverified")
            slot = self._reserve(
                target, "manual_opened" if preview and not for_task else "task_created"
            )
            if preview:
                slot.manual_pins += 1
            else:
                slot.task_holders += 1
                if task_name:
                    slot.task_names[task_name] += 1
                # Transfer this queue item's display count in the same turn as
                # acquisition, not after the (possibly interactive) native login.
                if on_task_reserved is not None:
                    on_task_reserved()
            slot.drained.clear()
            # wait 不会把调用方的取消传播给共享拉起或自动收尾。
            await wait_for(slot.ready)
            session = slot.ready.result()
            slot.lease_issued = True
            if (
                not preview
                and session.target.kind != "main"
                and self._on_task_session_ready is not None
            ):
                try:
                    self._on_task_session_ready(session)
                except Exception:
                    from app.utils import get_logger

                    get_logger("执行会话").exception("通知前端同步会话画面失败")
            return SessionLease(self, slot, session, preview, task_name)
        except BaseException:
            if slot is not None:
                # 等待者取消不撤销已交付过的会话；只收回没有交付成功的拉起。
                self._release(
                    target,
                    slot,
                    abandoned=not slot.lease_issued,
                    preview=preview,
                    task_name=task_name,
                )
            raise
        finally:
            if stop:
                stop.cancel()

    def _release(
        self,
        target: ExecutionSessionTarget,
        slot: _Slot,
        *,
        abandoned: bool = False,
        preview: bool = False,
        task_name: str = "",
    ) -> None:
        if preview:
            slot.manual_pins -= 1
        else:
            slot.task_holders -= 1
            if task_name:
                slot.task_names[task_name] -= 1
                if not slot.task_names[task_name]:
                    del slot.task_names[task_name]
            if not abandoned and slot.control_mode == "mas":
                slot.task_finished = True
        if slot.task_holders or slot.manual_pins:
            return
        slot.drained.set()
        if not slot.ready.done():
            if preview and abandoned:
                slot.cancel.abandon_preview()
            else:
                slot.cancel.set()
        if (
            abandoned
            and not slot.closing
            and not slot.preview_attached
            and not (
                self._planned[target]
                and slot.ready.done()
                and not slot.ready.cancelled()
                and slot.ready.exception() is None
            )
        ):
            # forTask opens an input-locked preview before the queue is admitted.
            # Losing that view releases only its transport, not an established login.
            self._begin_close(target, slot, True, "disconnect" if preview else None)
        else:
            self._reschedule(target, slot)

    def _reschedule(self, target: ExecutionSessionTarget, slot: _Slot) -> None:
        if slot.task_finished and not self._planned[target]:
            # 最后一个任务在资源收尾后归还租约；不把只读预览当作保活授权。
            self._expire(target, slot)
        else:
            self._schedule(target, slot)

    @staticmethod
    def _idle(slot: _Slot) -> bool:
        return not (
            slot.task_holders
            or slot.manual_pins
            or slot.closing
            or not slot.ready.done()
        )

    def _schedule(self, target: ExecutionSessionTarget, slot: _Slot) -> None:
        if slot.idle:
            slot.idle.cancel()
            slot.idle = None
        if (
            not slot.unavailable
            and slot.control_mode == "mas"
            and not self._planned[target]
            and self._idle(slot)
        ):
            slot.idle = asyncio.get_running_loop().call_later(
                self._grace, self._expire, target, slot
            )

    def _expire(self, target: ExecutionSessionTarget, slot: _Slot) -> None:
        if (
            self._slots.get(target) is not slot
            or slot.unavailable
            or slot.control_mode != "mas"
            or not self._idle(slot)
            or target in self._sealed
            or self._planned[target]
        ):
            return
        self._begin_close(target, slot, True, "logoff", for_idle=True)

    def _begin_close(
        self,
        target: ExecutionSessionTarget,
        slot: _Slot,
        force: bool,
        mode: CloseMode | None,
        *,
        for_idle: bool = False,
    ) -> None:
        slot.closing_for_idle = for_idle
        with lifecycle_scope("idle_reclaim" if for_idle else "session_close"):
            slot.closing = asyncio.create_task(self._close(target, slot, force, mode))

    async def settle_idle(self) -> None:
        for target, slot in list(self._slots.items()):
            # 其他任务的完成动作不能提前结束只读预览的交接缓冲期。
            if slot.logoff_error == "worker_cleanup_unverified" and not slot.closing:
                raise SessionCleanupUnconfirmed(slot.logoff_error)
            if slot.control_mode == "mas" and slot.task_finished and self._idle(slot):
                self._expire(target, slot)
            if slot.closing:
                result = await asyncio.shield(slot.closing)
                if (
                    not result.closed
                    and result.reason != "work_pending"
                    and slot.control_mode == "mas"
                ):
                    raise SessionCleanupUnconfirmed(result.reason)

    def cancel_openings(self) -> None:
        for slot in self._slots.values():
            if not slot.ready.done():
                slot.cancel.set()

    def _cancel_recheck(self, slot: _Slot) -> None:
        task = slot.recheck
        if task is not None:
            slot.recheck = None
            if task is not asyncio.current_task() and not task.done():
                task.cancel()

    def _start_recheck(
        self,
        target: ExecutionSessionTarget,
        slot: _Slot,
        session: ReadySession,
    ) -> None:
        verify = getattr(slot.provider, "verify_closed", None)
        if not callable(verify) or self._recheck_timeout <= 0:
            return
        self._cancel_recheck(slot)
        slot.recheck = asyncio.create_task(
            self._recheck_closed(target, slot, session, verify)
        )

    async def _recheck_closed(
        self,
        target: ExecutionSessionTarget,
        slot: _Slot,
        session: ReadySession,
        verify: Callable[[ReadySession], object],
    ) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._recheck_timeout
        try:
            while (
                self._slots.get(target) is slot
                and slot.unavailable
                and slot.closing is None
                and not self._quitting
            ):
                remaining = deadline - loop.time()
                if remaining <= 0:
                    return
                await asyncio.sleep(min(self._recheck_interval, remaining))
                if (
                    self._slots.get(target) is not slot
                    or not slot.unavailable
                    or slot.closing is not None
                    or self._quitting
                ):
                    return
                try:
                    closed = bool(await verify(session))  # type: ignore[misc]
                except Exception:
                    closed = False
                if closed:
                    if self._slots.get(target) is slot and slot.closing is None:
                        del self._slots[target]
                        with lifecycle_scope("close_recheck"):
                            lifecycle_event(
                                "session_close_result",
                                generation=slot.generation,
                                sessionId=session.session_id,
                                mode="logoff",
                                outcome="closed",
                                reason="",
                            )
                    return
        except asyncio.CancelledError:
            return
        finally:
            if slot.recheck is asyncio.current_task():
                slot.recheck = None

    def prepare_quit(self) -> None:
        self._quitting = True
        self.cancel_openings()
        for slot in self._slots.values():
            self._cancel_recheck(slot)

    def abort_quit(self) -> None:
        self._quitting = False

    async def shutdown(self, *, mode: CloseMode | None = None) -> None:
        self.cancel_openings()
        failure = None
        for target in list(self._slots):
            # 默认按控制权收尾：MAS 管理的注销，手动/接管的仅释放宿主。
            # 仅在用户于退出确认框明确同意注销后传入 mode="logoff"。
            result = await self.request_close(target, mode=mode, force=True)
            if not result.closed:
                failure = failure or result.reason or "close_unverified"
        if failure:
            raise SessionCleanupUnconfirmed(failure)

    async def manual_logoff(
        self, target: ExecutionSessionTarget, token: str | None, *, force: bool = False
    ) -> CloseResult:
        """核对代次与实际占用，和先到的任务竞争同一个槽；检查到占位之间不 await。"""
        if self.in_use(target):
            return CloseResult(False, "session_in_use")
        slot = self._slots.get(target)
        if not token or token != self.close_token(target) or slot is None:
            return CloseResult(False, "session_changed")
        if self._quitting or target in self._sealed or self._rdp_environment_busy:
            return CloseResult(False, "session_closing")
        slot.closing_for_user = True
        self._begin_close(target, slot, force, "logoff")
        assert slot.closing is not None
        return await asyncio.shield(slot.closing)

    async def request_close(
        self,
        target: ExecutionSessionTarget,
        *,
        mode: CloseMode | None = "logoff",
        force: bool = False,
    ) -> CloseResult:
        slot = self._slots.get(target)
        if not slot:
            return CloseResult(True)
        if not slot.ready.done():
            slot.cancel.set()
        if slot.closing:
            result = await asyncio.shield(slot.closing)
            # 风险检查与用户确认可能重叠，后到的明确授权必须生效。
            if result.closed or not force or self._slots.get(target) is not slot:
                return result
        if not slot.closing:
            self._begin_close(target, slot, force, mode)
        assert slot.closing is not None
        return await asyncio.shield(slot.closing)

    async def _close(
        self,
        target: ExecutionSessionTarget,
        slot: _Slot,
        force: bool,
        mode: CloseMode | None,
    ) -> CloseResult:
        # 此包也由 pythonw 执行器导入；日志只能在宿主实际收尾时初始化。
        from app.utils import get_logger

        phase = "wait_for_idle"
        recheck_session: ReadySession | None = None
        try:
            lifecycle_event(
                "session_close_begin",
                target=target.kind,
                generation=slot.generation,
                taskHolders=slot.task_holders,
            )
            if slot.idle:
                slot.idle.cancel()
                slot.idle = None
            self._cancel_recheck(slot)
            await slot.drained.wait()
            # 仅重查本代已持有的进程句柄，不按 PID 猜测或终止其他进程。
            while slot.unconfirmed_workers:
                try:
                    async with asyncio.timeout(5):
                        await slot.unconfirmed_workers[-1].wait()
                except Exception:
                    return CloseResult(False, "worker_cleanup_unverified")
                slot.unconfirmed_workers.pop()
            phase = "resolve_session"
            try:
                session = await slot.ready
            except SessionOpeningCleanupRequired as error:
                # 拉起没有交付租约，但已确认是本次 MAS 新建的登录。复用正常的
                # provider 身份核对、注销及重试，不把预览进程退出当成登录已结束。
                slot.unavailable = True
                session = error.session
                if (
                    session.target != target
                    or session.adopted
                    or slot.origin != "task_created"
                    or slot.control_mode != "mas"
                ):
                    return CloseResult(False, "close_unverified")
                force, mode = True, "logoff"
            except SessionCleanupUnconfirmed as error:
                slot.unavailable = True
                if error.is_gone and await asyncio.to_thread(error.is_gone):
                    del self._slots[target]
                    lifecycle_event("session_close_result", outcome="opening_gone")
                    return CloseResult(True)
                lifecycle_event("session_close_result", outcome="opening_unverified")
                return CloseResult(False, str(error) or "close_unverified")
            except (Exception, asyncio.CancelledError):
                del self._slots[target]
                lifecycle_event("session_close_result", outcome="opening_ended")
                return CloseResult(True)
            if slot.closing_for_idle:
                if slot.unavailable:
                    # 计时器刚触发、尚未提交系统操作时，预览传输失联优先只断开。
                    mode = "disconnect"
                elif self._planned[target]:
                    lifecycle_event("session_close_result", outcome="work_pending")
                    return CloseResult(False, "work_pending")
            if mode is None:
                mode = "logoff" if slot.control_mode == "mas" else "disconnect"
            phase = "close_provider"
            lifecycle_event(
                "session_close_plan",
                target=target.kind,
                generation=slot.generation,
                sessionId=session.session_id,
                controlMode=slot.control_mode,
                mode=mode,
                force=force,
                adopted=session.adopted,
            )
            closed = False
            verify = getattr(slot.provider, "verify_closed", None)
            if slot.unavailable and mode == "logoff" and callable(verify):
                # 退出准备会取消后台复查；重试先核实原登录是否已结束，
                # 避免已注销会话的用户名等附属查询失败永久阻断退出。
                try:
                    closed = bool(await verify(session))
                except Exception:
                    closed = False
            result = (
                CloseResult(True)
                if closed
                else await slot.provider.request_close(session, mode=mode, force=force)
            )
            if result.closed:
                del self._slots[target]
            elif (force or slot.closing_for_user) and mode == "logoff":
                if slot.closing_for_user:
                    slot.logoff_error = result.reason or "close_unverified"
                # 保留此登录以便退出时重新核对；不把新任务派回收尾失败的会话。
                slot.unavailable = True
                get_logger("执行会话").warning("执行会话注销未确认：{}", result.reason)
                # 末次查询失败也不能失去后续恢复机会；复查只读且有界，
                # 仍由 provider 证明原登录已结束，不补发注销。
                if not self._quitting:
                    recheck_session = session
            lifecycle_event(
                "session_close_result",
                generation=slot.generation,
                sessionId=session.session_id,
                mode=mode,
                outcome="closed" if result.closed else "unconfirmed",
                reason=close_reason(result.reason),
            )
            return result
        except Exception:
            slot.unavailable = True
            if slot.closing_for_user:
                slot.logoff_error = "close_unverified"
            lifecycle_event("session_close_result", outcome="error", phase=phase)
            get_logger("执行会话").exception("关闭执行会话失败")
            return CloseResult(False, "close_unverified")
        finally:
            slot.closing = None
            slot.closing_for_idle = False
            slot.closing_for_user = False
            if recheck_session is not None and not self._quitting:
                self._start_recheck(target, slot, recheck_session)
