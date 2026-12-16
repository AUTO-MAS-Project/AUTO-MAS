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
from .local_user_session.settings import (
    LocalChannel,
    LocalSessionConfig,
    LocalSessionMode,
    LocalSessionSettings,
)
from .provider import ExecutionSessionProvider, PreviewSessionProvider, WorkerHandle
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
    provider: PreviewSessionProvider
    ready: asyncio.Task[ReadySession]
    cancel: asyncio.Event
    preview_only: bool = False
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
        provider = self._manager._providers.get(self.session.target.kind)
        if (
            self._released
            or slot is not self._slot
            or slot.generation != self.generation
            or slot.preview_only
            or provider is None
            or provider is not slot.provider
        ):
            raise SessionUnavailable("执行会话租约已失效")
        return await provider.spawn_worker(self.session, worker_spec=spec)


class ExecutionSessionManager:
    def __init__(
        self,
        *,
        grace: float = 20,
        policy: Callable[[], IdleClosePolicy] = lambda: "logoff",
        local_config: LocalSessionConfig | None = None,
    ) -> None:
        self._grace = grace
        self._policy = policy
        self._local_config = local_config
        self._sealed: set[ExecutionSessionTarget] = set()
        self._providers: dict[str, ExecutionSessionProvider] = {}
        self._slots: dict[ExecutionSessionTarget, _Slot] = {}
        self._generations = count(1)
        self._shutdown_lock = asyncio.Lock()
        self._rdp_environment_busy = False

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

    def _kind_occupied(self, kind: str) -> bool:
        provider = self._providers.get(kind)
        return (
            any(target.kind == kind for target in self._slots)
            or any(target.kind == kind for target in self._sealed)
            or (provider is not None and provider.is_active())
        )

    def local_mode(self) -> LocalSessionMode:
        return self.local_settings().mode

    def local_settings(self) -> LocalSessionSettings:
        if self._local_config:
            return self._local_config.read()
        return LocalSessionSettings(mode="desktop-session", channels=[])

    def local_mode_busy(self) -> bool:
        return (
            self._rdp_environment_busy
            or self._shutdown_lock.locked()
            or self._kind_occupied("child_session")
            or self._kind_occupied("local_user")
        )

    @contextmanager
    def rdp_environment_operation(self) -> Iterator[None]:
        if self.local_mode_busy():
            raise SessionConflict("local_session_mode_busy")
        self._rdp_environment_busy = True
        try:
            yield
        finally:
            self._rdp_environment_busy = False

    def set_local_mode(self, mode: LocalSessionMode) -> None:
        if self._local_config is None:
            raise SessionUnsupported("local_preview_unavailable")
        settings = self._local_config.read()
        if settings.mode == mode:
            return
        if self.local_mode_busy():
            raise SessionConflict("local_session_mode_busy")
        settings.mode = mode
        self._local_config.write(settings)

    def bind_local_channel(
        self, bind: Callable[[list[LocalChannel]], LocalChannel]
    ) -> None:
        if self._local_config is None:
            raise SessionUnsupported("local_preview_unavailable")
        settings = self._local_config.read()
        if settings.mode != "local-rdp" or self.local_mode_busy():
            raise SessionConflict("local_session_mode_busy")
        channel = bind(settings.channels)
        settings.channels = [
            item for item in settings.channels if item.id != channel.id
        ]
        settings.channels.append(channel)
        self._local_config.write(settings)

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

    def idle_close_policy(self, target: ExecutionSessionTarget) -> IdleClosePolicy:
        slot = self._slots.get(target)
        if not slot or slot.control_mode == "manual":
            return "keep"
        policy = "logoff" if slot.explicit_mas else self._policy()
        return "disconnect" if slot.preview_only and policy == "logoff" else policy

    async def set_control_mode(
        self,
        target: ExecutionSessionTarget,
        mode: SessionControlMode,
        *,
        expected_provider: PreviewSessionProvider | None = None,
    ) -> None:
        slot = self._slots.get(target)
        if slot is None or (
            expected_provider is not None and slot.provider is not expected_provider
        ):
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

    def _reserve(
        self,
        target: ExecutionSessionTarget,
        origin: SessionOrigin,
        preview_provider: PreviewSessionProvider | None,
    ) -> _Slot:
        if self._rdp_environment_busy:
            raise SessionConflict("local_session_mode_busy")
        if self._shutdown_lock.locked():
            raise SessionConflict("session_closing")
        if target.kind == "child_session" and (
            self.local_mode() != "desktop-session" or self._kind_occupied("local_user")
        ):
            raise SessionConflict("当前为本地多用户模式，无法启动桌面分身")
        if target in self._sealed:
            raise SessionConflict("session_closing")
        execution_provider = self._providers.get(target.kind)
        provider = (
            preview_provider if preview_provider is not None else execution_provider
        )
        if provider is None:
            raise SessionUnsupported(f"未注册执行会话：{target.kind}")
        if slot := self._slots.get(target):
            if slot.closing or slot.cancel.is_set():
                raise SessionConflict("执行会话正在关闭")
            if slot.provider is not provider or slot.preview_only != (
                preview_provider is not None
            ):
                raise SessionConflict("session_in_use")
            if slot.idle:
                slot.idle.cancel()
                slot.idle = None
            return slot
        if preview_provider is None and execution_provider is not None:
            for other in self._providers.values():
                if (
                    other.kind in execution_provider.conflicts_with()
                    or target.kind in other.conflicts_with()
                ) and self._kind_occupied(other.kind):
                    raise SessionConflict(f"与 {other.kind} 会话冲突")
        cancel = asyncio.Event()
        mode: SessionControlMode = "mas" if origin == "task_created" else "manual"
        slot = _Slot(
            next(self._generations),
            provider,
            asyncio.create_task(self._start(provider, target, cancel, mode)),
            cancel,
            preview_only=preview_provider is not None,
            origin=origin,
            control_mode=mode,
        )
        self._slots[target] = slot
        return slot

    async def _start(
        self,
        provider: PreviewSessionProvider,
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
        return await self._acquire(
            target,
            "manual_opened" if preview and not for_task else "task_created",
            timeout=timeout,
            preview=preview,
            cancel_event=cancel_event,
        )

    async def acquire_local_preview(
        self,
        channel_id: str,
        provider: PreviewSessionProvider,
        *,
        timeout: float = 120,
        cancel_event: asyncio.Event | None = None,
    ) -> SessionLease:
        """连接适配器负责在就绪失败前收尾，并在确认断开后才报告关闭成功。"""
        if self._local_config is None:
            raise SessionUnsupported("local_preview_unavailable")
        settings = self._local_config.read()
        if settings.mode != "local-rdp" or self._kind_occupied("child_session"):
            raise SessionConflict("desktop_session_mode_active")
        if not any(channel.id == channel_id for channel in settings.channels):
            raise SessionUnavailable("local_channel_missing")
        return await self._acquire(
            ExecutionSessionTarget(kind="local_user", channel_id=channel_id),
            "manual_opened",
            timeout=timeout,
            preview=True,
            cancel_event=cancel_event,
            preview_provider=provider,
        )

    async def _acquire(
        self,
        target: ExecutionSessionTarget,
        origin: SessionOrigin,
        *,
        timeout: float,
        preview: bool,
        cancel_event: asyncio.Event | None,
        preview_provider: PreviewSessionProvider | None = None,
    ) -> SessionLease:
        if cancel_event and cancel_event.is_set():
            raise asyncio.CancelledError
        slot = self._reserve(target, origin, preview_provider)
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
        async with self._shutdown_lock:
            for slot in self._slots.values():
                if not slot.ready.done():
                    slot.cancel.set()
            for target in list(self._slots):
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
        expected_provider: PreviewSessionProvider | None = None,
    ) -> CloseResult:
        slot = self._slots.get(target)
        if not slot or (
            expected_provider is not None and slot.provider is not expected_provider
        ):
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
            if slot.preview_only:
                mode = "disconnect"
            result = await slot.provider.request_close(
                session.session_id, mode=mode, force=force
            )
            if result.closed:
                del self._slots[target]
            return result
        finally:
            slot.closing = None
