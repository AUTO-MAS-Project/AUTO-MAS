"""Common execution-worker launcher boundary for Windows providers."""

from .provider import WorkerHandle
from .types import ReadySession, WorkerLaunchSpec


async def spawn_local_worker(
    session: ReadySession, spec: WorkerLaunchSpec, *, allowed_sid: str
) -> WorkerHandle:
    # Keep the shared launcher and narrow IPC supervision used by desktop-session.
    from .child_session.worker import spawn

    return await spawn(session, spec, local_worker_sid=allowed_sid)
