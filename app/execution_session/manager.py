"""在后端事件循环内仲裁执行会话，所有占位和计数变更均不跨 await。"""

import asyncio
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from itertools import count
from typing import Self

from .errors import (
    SessionConflict,
    SessionReadyTimeout,
    SessionUnavailable,
    SessionUnsupported,
)
from .provider import ExecutionSessionProvider, WorkerHandle
from .types import (
    CloseMode,
    CloseResult,
    ExecutionSessionOption,
    ExecutionSessionTarget,
    IdleClosePolicy,
    ReadySession,
    SessionOrigin,
    WorkerLaunchSpec,
)


@dataclass
class _Slot:
    generation: int
    provider: ExecutionSessionProvider
    ready: asyncio.Task[ReadySession]
    cancel: asyncio.Event
    drained: asyncio.Event = field(default_factory=asyncio.Event)
    task_holders: int = 0
    manual_pins: int = 0
    preview_attached: bool = False
    origin: SessionOrigin = "task_created"
    idle: asyncio.TimerHandle | None = None
    closing: asyncio.Task[CloseResult] | None = None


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
    def __init__(
        self,
        *,
        grace: float = 20,
        policy: Callable[[], IdleClosePolicy] = lambda: "logoff",
    ) -> None:
        self._grace = grace
        self._policy = policy
        self._sealed: set[ExecutionSessionTarget] = set()
        self._providers: dict[str, ExecutionSessionProvider] = {}
        self._slots: dict[ExecutionSessionTarget, _Slot] = {}
        self._generations = count(1)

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

    def preview(
        self,
        target: ExecutionSessionTarget,
        attached: bool,
        *,
        keep: bool | None = None,
    ) -> None:
        slot = self._slots.get(target)
        if slot:
            # 预览显示/后台保持只改变连接状态，不改变真实创建来源。
            # 任务创建的会话仍由任务结束回收，手动创建或接管的会话保持原归属。
            slot.preview_attached = attached
            self._schedule(target, slot)

    def invalidate(self, target: ExecutionSessionTarget) -> None:
        slot = self._slots.get(target)
        if slot and slot.ready.done() and not slot.closing:
            slot.closing = asyncio.create_task(
                self._close(target, slot, False, "disconnect")
            )

    def _reserve(self, target: ExecutionSessionTarget, preview: bool) -> _Slot:
        if target in self._sealed:
            raise SessionConflict("session_closing")
        if slot := self._slots.get(target):
            if slot.closing:
                raise SessionConflict("执行会话正在关闭")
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
        slot = _Slot(
            next(self._generations),
            provider,
            asyncio.create_task(self._start(provider, target, cancel)),
            cancel,
            origin="manual_opened" if preview else "task_created",
        )
        self._slots[target] = slot
        return slot

    async def _start(
        self,
        provider: ExecutionSessionProvider,
        target: ExecutionSessionTarget,
        cancel: asyncio.Event,
    ) -> ReadySession:
        probe = await asyncio.to_thread(provider.probe_environment)
        if not probe.available:
            raise SessionUnavailable(probe.reason)
        if cancel.is_set():
            raise asyncio.CancelledError
        session = await provider.ensure_ready(target, cancel_event=cancel)
        if session.target != target:
            raise SessionUnavailable("就绪会话与申请目标不符")
        if (
            session.adopted
            and (slot := self._slots.get(target)) is not None
            and slot.cancel is cancel
        ):
            slot.origin = "adopted"
        return session

    async def acquire_session_lease(
        self,
        target: ExecutionSessionTarget,
        *,
        timeout: float = 120,
        preview: bool = False,
        cancel_event: asyncio.Event | None = None,
    ) -> SessionLease:
        if cancel_event and cancel_event.is_set():
            raise asyncio.CancelledError
        slot = self._reserve(target, preview)
        if preview:
            slot.manual_pins += 1
        else:
            slot.task_holders += 1
        slot.drained.clear()
        stop = asyncio.create_task(cancel_event.wait()) if cancel_event else None
        try:
            # wait 不会把调用方的取消传播给共享拉起任务。
            done, _ = await asyncio.wait(
                [slot.ready, stop] if stop else [slot.ready],
                timeout=timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if cancel_event and cancel_event.is_set():
                raise asyncio.CancelledError
            if slot.ready not in done:
                raise SessionReadyTimeout("等待执行会话就绪超时")
            return SessionLease(self, slot, slot.ready.result(), preview)
        except BaseException:
            self._release(target, slot, abandoned=True, preview=preview)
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
        if slot.task_holders or slot.manual_pins:
            return
        slot.drained.set()
        if not slot.ready.done():
            slot.cancel.set()
        if abandoned and not slot.closing and not slot.preview_attached:
            if slot.ready.done() and (slot.ready.cancelled() or slot.ready.exception()):
                del self._slots[target]
            else:
                slot.closing = asyncio.create_task(
                    self._close(target, slot, True, None)
                )
        else:
            self._schedule(target, slot)

    @staticmethod
    def _idle(slot: _Slot) -> bool:
        return not (
            slot.task_holders
            or slot.manual_pins
            or slot.preview_attached
            or slot.closing
        )

    def _schedule(self, target: ExecutionSessionTarget, slot: _Slot) -> None:
        if slot.idle:
            slot.idle.cancel()
            slot.idle = None
        if slot.origin == "task_created" and self._idle(slot):
            slot.idle = asyncio.get_running_loop().call_later(
                self._grace, self._expire, target, slot
            )

    def _expire(self, target: ExecutionSessionTarget, slot: _Slot) -> None:
        if (
            self._slots.get(target) is not slot
            or slot.origin != "task_created"
            or not self._idle(slot)
            or target in self._sealed
        ):
            return
        mode = self._policy()
        if mode != "keep":
            slot.closing = asyncio.create_task(self._close(target, slot, False, mode))

    async def settle_idle(self) -> None:
        for target, slot in list(self._slots.items()):
            if slot.origin == "task_created" and self._idle(slot):
                self._expire(target, slot)
            if slot.closing:
                await asyncio.shield(slot.closing)

    async def shutdown(self) -> None:
        for slot in self._slots.values():
            if not slot.ready.done():
                slot.cancel.set()
        for target, slot in list(self._slots.items()):
            # 立即进入关闭态；尚未就绪的任务会话在 _close 内确认是否接管。
            mode: CloseMode | None
            if slot.origin in ("adopted", "manual_opened"):
                mode = "disconnect"
            elif not slot.ready.done():
                mode = None
            elif (
                not slot.ready.cancelled()
                and slot.ready.exception() is None
                and slot.ready.result().adopted
            ):
                mode = "disconnect"
            else:
                mode = "logoff"
            result = await self.request_close(target, mode=mode, force=True)
            if not result.closed:
                raise SessionUnavailable(result.reason)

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
            slot.closing = asyncio.create_task(self._close(target, slot, force, mode))
        return await asyncio.shield(slot.closing)

    async def _close(
        self,
        target: ExecutionSessionTarget,
        slot: _Slot,
        force: bool,
        mode: CloseMode | None,
    ) -> CloseResult:
        if slot.idle:
            slot.idle.cancel()
        await slot.drained.wait()
        try:
            session = await slot.ready
        except (Exception, asyncio.CancelledError):
            del self._slots[target]
            return CloseResult(True)
        try:
            if mode is None:
                mode = (
                    "disconnect"
                    if slot.origin in ("adopted", "manual_opened") or session.adopted
                    else "logoff"
                )
            result = await slot.provider.request_close(
                session.session_id, mode=mode, force=force
            )
            if result.closed:
                del self._slots[target]
            return result
        finally:
            slot.closing = None
