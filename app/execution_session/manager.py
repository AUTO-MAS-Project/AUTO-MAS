"""在后端事件循环内仲裁执行会话，所有占位和计数变更均不跨 await。"""

import asyncio
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from itertools import count
from typing import Self
from uuid import uuid4

from .errors import (
    SessionCleanupUnconfirmed,
    SessionConflict,
    SessionReadyTimeout,
    SessionUnavailable,
    SessionUnsupported,
)
from .lifecycle_log import close_reason, lifecycle_event, lifecycle_scope
from .provider import ExecutionSessionProvider, WorkerHandle
from .types import (
    CloseMode,
    CloseResult,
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
    cancel: asyncio.Event
    close_token: str = field(default_factory=lambda: uuid4().hex)
    drained: asyncio.Event = field(default_factory=asyncio.Event)
    task_holders: int = 0
    manual_pins: int = 0
    preview_attached: bool = False
    lease_issued: bool = False
    origin: SessionOrigin = "task_created"
    control_mode: SessionControlMode = "mas"
    task_finished: bool = False
    unavailable: bool = False
    control_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    idle: asyncio.TimerHandle | None = None
    closing: asyncio.Task[CloseResult] | None = None
    closing_for_idle: bool = False


class SessionLease:
    def __init__(
        self,
        manager: "ExecutionSessionManager",
        slot: _Slot,
        session: ReadySession,
        preview: bool = False,
    ):
        self._manager = manager
        self._slot = slot
        self.session = session
        self.generation = slot.generation
        self._released = False
        self._preview = preview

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
            )

    async def spawn_worker(self, spec: WorkerLaunchSpec) -> WorkerHandle:
        slot = self._manager._slots.get(self.session.target)
        if (
            self._released
            or slot is not self._slot
            or slot.generation != self.generation
        ):
            raise SessionUnavailable("执行会话租约已失效")
        return await slot.provider.spawn_worker(self.session, worker_spec=spec)


class ExecutionSessionManager:
    def __init__(self, *, grace: float = 60) -> None:
        self._grace = grace
        self._sealed: set[ExecutionSessionTarget] = set()
        self._providers: dict[str, ExecutionSessionProvider] = {}
        self._slots: dict[ExecutionSessionTarget, _Slot] = {}
        self._planned: Counter[ExecutionSessionTarget] = Counter()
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
        for provider in self._providers.values():
            options.extend(provider.list_targets())
        return options

    def in_use(self, target: ExecutionSessionTarget) -> bool:
        slot = self._slots.get(target)
        return bool(slot and slot.task_holders)

    def reserve_work(
        self, targets: Iterable[ExecutionSessionTarget]
    ) -> Callable[[], None]:
        """已受理但尚未轮到的任务沿用会话；登记本身不启动分身。"""
        pending = {target for target in targets if target.kind != "main"}
        self._planned.update(pending)
        for target in pending:
            if (slot := self._slots.get(target)) and slot.idle:
                slot.idle.cancel()
                slot.idle = None

        def release() -> None:
            while pending:
                target = pending.pop()
                self._planned[target] -= 1
                if self._planned[target]:
                    continue
                del self._planned[target]
                if slot := self._slots.get(target):
                    self._reschedule(target, slot)

        return release

    @property
    def active(self) -> bool:
        return bool(self._slots)

    @property
    def sealed(self) -> frozenset[ExecutionSessionTarget]:
        return frozenset(self._sealed)

    @contextmanager
    def seal(self, target: ExecutionSessionTarget) -> Iterator[None]:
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

    def close_token(self, target: ExecutionSessionTarget) -> str | None:
        slot = self._slots.get(target)
        if (
            slot
            and not slot.unavailable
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

    def invalidate(self, target: ExecutionSessionTarget) -> None:
        slot = self._slots.get(target)
        if slot and slot.ready.done():
            # 宿主消失不等于登录消失。由原控制权收尾，仍以原登录身份为准。
            slot.unavailable = True
            if not slot.closing:
                self._begin_close(target, slot, True, None)

    def _reserve(self, target: ExecutionSessionTarget, origin: SessionOrigin) -> _Slot:
        if self._quitting or target in self._sealed:
            raise SessionConflict("session_closing")
        if slot := self._slots.get(target):
            if slot.closing:
                raise SessionConflict("执行会话正在关闭")
            if slot.unavailable:
                raise SessionUnavailable("session_closed")
            if slot.idle:
                slot.idle.cancel()
                slot.idle = None
            return slot
        provider = self._providers.get(target.kind)
        if provider is None:
            raise SessionUnsupported(f"未注册执行会话：{target.kind}")
        for other in self._providers.values():
            if (
                other.kind in provider.conflicts_with()
                or provider.kind in other.conflicts_with()
            ):
                if any(t.kind == other.kind for t in self._slots) or other.is_active():
                    raise SessionConflict(f"与 {other.kind} 会话冲突")
        cancel = asyncio.Event()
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
        timeout: float = 120,
        preview: bool = False,
        for_task: bool = False,
        cancel_event: asyncio.Event | None = None,
    ) -> SessionLease:
        if cancel_event and cancel_event.is_set():
            raise asyncio.CancelledError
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
            # 自动收尾已开始时允许后到的任务等待旧登录结束；显式关闭仍由封口处理。
            while (
                not self._quitting
                and target not in self._sealed
                and (previous := self._slots.get(target)) is not None
                and previous.closing_for_idle
                and previous.closing is not None
            ):
                await wait_for(previous.closing)
            slot = self._reserve(
                target, "manual_opened" if preview and not for_task else "task_created"
            )
            if preview:
                slot.manual_pins += 1
            else:
                slot.task_holders += 1
            slot.drained.clear()
            # wait 不会把调用方的取消传播给共享拉起或自动收尾。
            await wait_for(slot.ready)
            session = slot.ready.result()
            slot.lease_issued = True
            return SessionLease(self, slot, session, preview)
        except BaseException:
            if slot is not None:
                # 等待者取消不撤销已交付过的会话；只收回没有交付成功的拉起。
                self._release(
                    target, slot, abandoned=not slot.lease_issued, preview=preview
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
    ) -> None:
        if preview:
            slot.manual_pins -= 1
        else:
            slot.task_holders -= 1
            if not abandoned and slot.control_mode == "mas":
                slot.task_finished = True
        if slot.task_holders or slot.manual_pins:
            return
        slot.drained.set()
        if not slot.ready.done():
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
            self._begin_close(target, slot, True, None)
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
            slot.control_mode == "mas"
            and not self._planned[target]
            and self._idle(slot)
        ):
            slot.idle = asyncio.get_running_loop().call_later(
                self._grace, self._expire, target, slot
            )

    def _expire(self, target: ExecutionSessionTarget, slot: _Slot) -> None:
        if (
            self._slots.get(target) is not slot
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

    def prepare_quit(self) -> None:
        self._quitting = True
        self.cancel_openings()

    def abort_quit(self) -> None:
        self._quitting = False

    async def shutdown(self) -> None:
        self.cancel_openings()
        failure = None
        for target in list(self._slots):
            # 在已有切换完成后（或连接确认是否接管后）再读取控制权。
            result = await self.request_close(target, mode=None, force=True)
            if not result.closed:
                failure = failure or result.reason or "close_unverified"
        if failure:
            raise SessionCleanupUnconfirmed(failure)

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
            await slot.drained.wait()
            phase = "resolve_session"
            try:
                session = await slot.ready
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
            if slot.closing_for_idle and self._planned[target]:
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
            result = await slot.provider.request_close(session, mode=mode, force=force)
            if result.closed:
                del self._slots[target]
            elif force and mode == "logoff":
                # 保留此登录以便退出时重新核对；不把新任务派回收尾失败的会话。
                slot.unavailable = True
                get_logger("执行会话").warning("执行会话注销未确认：{}", result.reason)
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
            lifecycle_event("session_close_result", outcome="error", phase=phase)
            get_logger("执行会话").exception("关闭执行会话失败")
            return CloseResult(False, "close_unverified")
        finally:
            slot.closing = None
            slot.closing_for_idle = False
