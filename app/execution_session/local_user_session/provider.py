"""Local RDP catalog and its channel-bound adapters; no task/runtime duplication."""

import asyncio
import sys
from contextvars import ContextVar
from typing import ClassVar
from uuid import uuid4

from ..errors import (
    SessionCleanupUnconfirmed,
    SessionConflict,
    SessionOpeningCleanupRequired,
    SessionUnavailable,
)
from ..provider import WorkerHandle
from ..types import (
    CloseMode,
    CloseResult,
    EnvironmentProbeResult,
    ExecutionSessionOption,
    ExecutionSessionTarget,
    ReadySession,
    SessionControlMode,
    WorkerLaunchSpec,
)
from .preview import LocalPreview, LocalPreviewService
from .settings import LocalChannel

# Only the confirmed preview request may transfer an existing Windows login.
confirmed_takeover: ContextVar[LocalPreview | None] = ContextVar(
    "confirmed_takeover", default=None
)


class LocalUserSessionProvider:
    kind: ClassVar[str] = "local_user"

    def __init__(self, previews: LocalPreviewService):
        self._previews = previews

    def list_targets(self) -> list[ExecutionSessionOption]:
        if sys.platform != "win32":
            return []
        from app.utils.windows.host import IS_ELEVATED

        if not IS_ELEVATED or not self.probe_environment().available:
            return []
        return [
            ExecutionSessionOption(
                f"local_user:{item.id}", f"本地通道 · {item.username}"
            )
            for item in self._previews.sessions.local_settings().channels
        ]

    def probe_environment(self) -> EnvironmentProbeResult:
        if sys.platform != "win32":
            return EnvironmentProbeResult(False, "local_preview_unavailable")
        return EnvironmentProbeResult(
            self._previews.executable().is_file(), "local_preview_host_missing"
        )

    def conflicts_with(self) -> tuple[str, ...]:
        return ("child_session",)

    def is_active(self) -> bool:
        return bool(self._previews.connections)

    async def ensure_ready(
        self,
        target: ExecutionSessionTarget,
        *,
        timeout: float | None = None,
        control_mode: SessionControlMode = "mas",
        cancel_event: asyncio.Event | None = None,
    ) -> ReadySession:
        raise SessionUnavailable("local_session_requires_binding")

    async def set_control_mode(self, mode: SessionControlMode) -> None:
        raise SessionUnavailable("local_session_requires_binding")

    async def request_close(
        self, session: ReadySession, *, mode: CloseMode = "logoff", force: bool = False
    ) -> CloseResult:
        return CloseResult(False, "local_session_requires_binding")

    async def spawn_worker(
        self, session: ReadySession, *, worker_spec: WorkerLaunchSpec
    ) -> WorkerHandle:
        raise SessionUnavailable("local_session_requires_binding")

    def bind_target(self, target: ExecutionSessionTarget) -> "LocalUserConnection":
        if target.kind != self.kind:
            raise SessionUnavailable("local_channel_missing")
        settings = self._previews.sessions.local_settings()
        if settings.mode != "local-rdp":
            raise SessionConflict("desktop_session_mode_active")
        for channel in settings.channels:
            if channel.id == target.channel_id:
                # 在新槽绑定时捕获本轮预览尺寸；后续显示旧会话不会重设连接配置。
                return LocalUserConnection(
                    self._previews,
                    channel,
                    target,
                    self._previews.startup_size(channel.id),
                )
        raise SessionUnavailable("local_channel_missing")


class LocalUserConnection(LocalUserSessionProvider):
    def __init__(
        self,
        previews: LocalPreviewService,
        channel: LocalChannel,
        target: ExecutionSessionTarget,
        startup_size: tuple[int, int],
    ):
        super().__init__(previews)
        self._startup_size = startup_size
        self._channel = channel
        self._target = target
        self._host: LocalPreview | None = None
        self._ready: ReadySession | None = None
        self._cleanup_unconfirmed = False
        self._managed_adopted = False

    async def ensure_ready(
        self,
        target: ExecutionSessionTarget,
        *,
        timeout: float | None = None,
        control_mode: SessionControlMode = "mas",
        cancel_event: asyncio.Event | None = None,
    ) -> ReadySession:
        if target != self._target or self._channel.id in self._previews.connections:
            raise SessionConflict("session_in_use")
        if control_mode == "mas":
            from app.utils.windows.host import IS_ELEVATED

            if not IS_ELEVATED:
                raise SessionUnavailable(
                    "local_session_interactive_launcher_unavailable"
                )
        host = LocalPreview(
            self._channel,
            None,
            uuid4(),
            self._previews.executable(),
            self._previews.stopped,
            asyncio.Event(),
            startup_size=self._startup_size,
        )
        self._host = host
        self._previews.connections[self._channel.id] = host
        try:
            self._ready = await host.ensure_ready(
                target,
                timeout=timeout,
                control_mode=control_mode,
                cancel_event=cancel_event,
            )
            return self._ready
        except SessionOpeningCleanupRequired as error:
            # Only available to request_close; the manager never issues a lease on failure.
            self._ready = error.session
            raise
        except BaseException:
            # Retain occupancy if stopping the newly started origin was not confirmed.
            if host._process is None or host._process.returncode is not None:
                self._previews.stopped(host)
            raise

    async def set_control_mode(self, mode: SessionControlMode) -> None:
        if self._ready is None or self._host is None:
            raise SessionUnavailable("session_closed")
        if mode == "manual":
            self._managed_adopted = False
        elif self._ready.adopted and confirmed_takeover.get() is not self._host:
            raise SessionUnavailable("local_session_not_owned")
        await self._host.set_control_mode(mode)
        # Grant only after the native client has confirmed read-only input.
        self._managed_adopted = mode == "mas" and self._ready.adopted

    async def spawn_worker(
        self, session: ReadySession, *, worker_spec: WorkerLaunchSpec
    ) -> WorkerHandle:
        from ..windows_workers import spawn_local_worker

        if self._cleanup_unconfirmed:
            raise SessionCleanupUnconfirmed("local_worker_start_cleanup_unverified")

        if (
            session != self._ready
            or self._host is None
            or self._host.stop.is_set()
            or not self._host.is_live
        ):
            raise SessionUnavailable("local_session_identity_unverified")
        try:
            return await spawn_local_worker(
                session, worker_spec, allowed_sid=self._channel.sid
            )
        except SessionCleanupUnconfirmed:
            self._cleanup_unconfirmed = True
            raise

    async def verify_closed(self, session: ReadySession) -> bool:
        from ..child_session.session_identity import login_ended

        if session != self._ready or self._host is None:
            return False
        if not await asyncio.to_thread(login_ended, session):
            return False
        result = await self._host.request_close(
            session.session_id, mode="disconnect", force=True
        )
        return result.closed

    async def request_close(
        self, session: ReadySession, *, mode: CloseMode = "logoff", force: bool = False
    ) -> CloseResult:
        from ..windows_session import logoff_local_login

        if session != self._ready or self._host is None:
            return CloseResult(False, "session_changed")
        if self._cleanup_unconfirmed:
            # 未交付进程句柄时，只有旧 Windows 登录已结束才可解除隔离。
            if await self.verify_closed(session):
                return CloseResult(True)
            return CloseResult(False, "local_worker_start_cleanup_unverified")
        if mode == "logoff":
            result = await asyncio.to_thread(
                logoff_local_login,
                session,
                self._channel.sid,
                # 应用退出和手动注销均明确要求注销；logoff_local_login 仍核对 SID 与登录代次。
                explicit=True,
            )
            if not result.closed:
                return result
        return await self._host.request_close(
            session.session_id, mode="disconnect", force=force
        )
