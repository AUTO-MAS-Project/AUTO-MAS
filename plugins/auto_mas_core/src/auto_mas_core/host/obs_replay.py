"""OBS replay operations exposed to the OBS replay plugin."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def _service():
    from app.services import obs_replay

    return obs_replay.ObsReplay


def options(*, port: int, password: str):
    """Build a replay operation's connection options."""

    from app.services.common.obs_replay import ObsReplayOptions

    return ObsReplayOptions(port=port, password=password)


async def check(*, port: int, password: str) -> Any:
    """Check the configured OBS replay buffer."""

    return await _service().check(options(port=port, password=password))


async def capture(
    *, port: int, password: str, temporary_copy: bool = True
) -> Path:
    """Save the replay and optionally create a managed temporary copy."""

    return await _service().capture(
        options(port=port, password=password), temporary_copy=temporary_copy
    )


async def discard(path: Path) -> bool:
    """Discard a temporary copy owned by the host replay service."""

    return await _service().discard_temporary(path)


async def cleanup() -> None:
    """Remove temporary copies left by an earlier process."""

    await _service().cleanup_temporary()


async def stop() -> None:
    """Stop in-flight replay operations."""

    await _service().stop()


__all__ = ["capture", "check", "cleanup", "discard", "options", "stop"]
