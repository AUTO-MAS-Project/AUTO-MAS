import asyncio
from typing import ClassVar, Protocol

from .protocol import Reader, Writer
from .types import (
    CloseMode,
    CloseResult,
    EnvironmentProbeResult,
    ExecutionSessionOption,
    ExecutionSessionTarget,
    ReadySession,
    SessionControlMode,
    WorkerLaunchSpec,
)


class OpeningCancellation(asyncio.Event):
    """One slot's opening stop; a discarded preview never authorizes logging off."""

    preview_only = False

    def abandon_preview(self) -> None:
        if not self.is_set():
            self.preview_only = True
            self.set()

    @staticmethod
    def preserves_login(stop: asyncio.Event | None, error: BaseException) -> bool:
        return (
            isinstance(error, asyncio.CancelledError)
            and isinstance(stop, OpeningCancellation)
            and stop.preview_only
        )


class WorkerHandle(Protocol):
    pid: int
    session: ReadySession

    @property
    def stdin(self) -> Writer | None: ...
    @property
    def stdout(self) -> Reader | None: ...

    async def wait(self) -> int: ...
    async def terminate(self) -> None: ...


class PreviewSessionProvider(Protocol):
    def probe_environment(self) -> EnvironmentProbeResult: ...

    async def ensure_ready(
        self,
        target: ExecutionSessionTarget,
        *,
        timeout: float | None = None,
        control_mode: SessionControlMode = "mas",
        cancel_event: asyncio.Event | None = None,
    ) -> ReadySession: ...

    async def set_control_mode(self, mode: SessionControlMode) -> None: ...

    async def request_close(
        self, session: ReadySession, *, mode: CloseMode = "logoff", force: bool = False
    ) -> CloseResult: ...


class ExecutionSessionProvider(PreviewSessionProvider, Protocol):
    kind: ClassVar[str]

    def list_targets(self) -> list[ExecutionSessionOption]: ...
    def conflicts_with(self) -> tuple[str, ...]: ...
    def is_active(self) -> bool: ...

    async def spawn_worker(
        self, session: ReadySession, *, worker_spec: WorkerLaunchSpec
    ) -> WorkerHandle: ...
