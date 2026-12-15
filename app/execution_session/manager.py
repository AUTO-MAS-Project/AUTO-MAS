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
    drained: asyncio.Event = field(default_factory=asyncio.Event)
    task_holders: int = 0
    manual_pins: int = 0
    preview_attached: bool = False
    origin: SessionOrigin = "task_created"
    control_mode: SessionControlMode = "mas"
    explicit_mas: bool = False
    control_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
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

    def preview(self, target: ExecutionSessionTarget, attached: bool) -> None:
        if slot := self._slots.get(target):
            slot.preview_attached = attached

    def control_mode(self, target: ExecutionSessionTarget) -> SessionControlMode | None:
        slot = self._slots.get(target)
        return slot.control_mode if slot else None

    def idle_close_policy(self, target: ExecutionSessionTarget) -> IdleClosePolicy:
        slot = self._slots.get(target)
        if not slot or slot.control_mode == "manual":
            return "keep"
        return "logoff" if slot.explicit_mas else self._policy()

    async def set_control_mode(
        self, target: ExecutionSessionTarget, mode: SessionControlMode
    ) -> None:
        slot = self._slots.get(target)
        if slot is None:
            raise SessionUnavailable("session_closed")
        async with slot.control_lock:
            if self._slots.get(target) is not slot or not slot.ready.done():
                raise SessionUnavailable("session_closed")
            if slot.closing or target in self._sealed:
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
                slot.explicit_mas = False
            try:
                await slot.provider.set_control_mode(mode)
                if mode == "mas" and previous != mode:
                    slot.control_mode = "mas"
                    slot.explicit_mas = True
            finally:
                self._release(target, slot, preview=True)

    def invalidate(self, target: ExecutionSessionTarget) -> None:
        slot = self._slots.get(target)
        if slot and slot.ready.done() and not slot.closing:
            slot.closing = asyncio.create_task(
                self._close(target, slot, False, "disconnect")
            )

    def _reserve(self, target: ExecutionSessionTarget, origin: SessionOrigin) -> _Slot:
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
        slot = self._reserve(
            target, "manual_opened" if preview and not for_task else "task_created"
        )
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
            or slot.closing
            or not slot.ready.done()
        )

    def _schedule(self, target: ExecutionSessionTarget, slot: _Slot) -> None:
        if slot.idle:
            slot.idle.cancel()
            slot.idle = None
        if slot.control_mode == "mas" and self._idle(slot):
            slot.idle = asyncio.get_running_loop().call_later(
                self._grace, self._expire, target, slot
            )

    def _expire(self, target: ExecutionSessionTarget, slot: _Slot) -> None:
        if (
            self._slots.get(target) is not slot
            or slot.control_mode != "mas"
            or not self._idle(slot)
            or target in self._sealed
        ):
            return
        mode = self.idle_close_policy(target)
        if mode != "keep":
            slot.closing = asyncio.create_task(self._close(target, slot, False, mode))

    async def settle_idle(self) -> None:
        for target, slot in list(self._slots.items()):
            if slot.control_mode == "mas" and self._idle(slot):
                self._expire(target, slot)
            if slot.closing:
                await asyncio.shield(slot.closing)

    async def shutdown(self) -> None:
        for slot in self._slots.values():
            if not slot.ready.done():
                slot.cancel.set()
        for target, slot in list(self._slots.items()):
            # 在已有切换完成后（或连接确认是否接管后）再读取控制权。
            result = await self.request_close(target, mode=None, force=True)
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
                mode = "logoff" if slot.control_mode == "mas" else "disconnect"
            result = await slot.provider.request_close(
                session.session_id, mode=mode, force=force
            )
            if result.closed:
                del self._slots[target]
            return result
        finally:
            slot.closing = None
