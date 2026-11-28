"""OBS replay operations exposed to the OBS replay plugin."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def _service():
    from app.services import obs_replay

    return obs_replay.ObsReplay


def _options():
    from app.core import Config

    return Config.obs_replay_options()


async def check() -> Any:
    """Check the configured OBS replay buffer."""

    return await _service().check(_options())


async def capture(*, temporary_copy: bool = True) -> Path:
    """Save the replay and optionally create a managed temporary copy."""

    return await _service().capture(_options(), temporary_copy=temporary_copy)


async def discard(path: Path) -> bool:
    """Discard a temporary copy owned by the host replay service."""

    return await _service().discard_temporary(path)


async def cleanup() -> None:
    """Remove temporary copies left by an earlier process."""

    await _service().cleanup_temporary()


async def stop() -> None:
    """Stop in-flight replay operations."""

    await _service().stop()


__all__ = ["capture", "check", "cleanup", "discard", "stop"]
