"""Virtual-display operations exposed to the virtual-display plugin."""

from __future__ import annotations

from typing import Any


async def start(*, enabled: bool, mode: str) -> None:
    """Start the host display guard."""

    from app.core import DesktopGuard

    await DesktopGuard.start(enabled=enabled, mode=mode)


async def stop() -> None:
    """Stop the host display guard and release its display."""

    from app.core import DesktopGuard

    await DesktopGuard.stop()


async def ensure_now(*, enabled: bool, mode: str) -> None:
    """Run the pre-task display check immediately."""

    from app.core import DesktopGuard

    await DesktopGuard.ensure_now(enabled=enabled, mode=mode)


async def detach(reason: str = "用户手动拆除") -> bool:
    """Detach the display currently owned by the host guard."""

    from app.core import DesktopGuard

    return bool(await DesktopGuard.detach_now(reason))


async def probe() -> dict[str, Any]:
    """Probe the driver without changing desktop topology."""

    from app.core.desktop_guard import probe_virtual_display_driver

    result = await probe_virtual_display_driver()
    return result.model_dump(mode="json")


async def check(*, mode: str | None = None) -> dict[str, Any]:
    """Run the complete driver check, including a temporary display."""

    from app.core.desktop_guard import check_virtual_display_driver

    result = await check_virtual_display_driver(mode=mode)
    return result.model_dump(mode="json")


def holding() -> str | None:
    """Return the display currently owned by the guard."""

    from app.core import DesktopGuard

    return DesktopGuard.describe_holding()


def is_running() -> bool:
    """Return whether the host guard loop is active."""

    from app.core import DesktopGuard

    return bool(DesktopGuard.running)


__all__ = [
    "check",
    "detach",
    "ensure_now",
    "holding",
    "is_running",
    "probe",
    "start",
    "stop",
]
