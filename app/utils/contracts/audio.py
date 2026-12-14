"""AudioAPI 的平台无关调用契约。"""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class SystemMuteState:
    """系统默认输出端点在静音前的归属与状态。

    ``endpoint_id`` 是还原的唯一依据：调用方必须按这个 ID 找回同一台设备，不能拿
    布尔值去改「当时恰好是默认输出」的另一台设备。
    """

    endpoint_id: str
    muted: bool


class AudioAPI(Protocol):
    async def mute_once(self, pids: Iterable[int]) -> dict[int, bool]: ...

    async def restore_processes(self, states: dict[int, bool]) -> dict[int, bool]: ...

    async def mute_system_once(self) -> SystemMuteState | None: ...

    async def restore_system(self, state: SystemMuteState) -> bool: ...
