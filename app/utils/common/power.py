import sys
from contextlib import AbstractContextManager, nullcontext

from app.utils import UnsupportedPlatformError
from app.utils.contracts.power import PowerSignal


def task_idle_hold() -> AbstractContextManager[None]:
    """自动托管只防止系统空闲睡眠，不保持显示器点亮。"""
    if sys.platform == "darwin":
        from app.utils.macos.power import prevent_idle_sleep

        return prevent_idle_sleep()
    return nullcontext()


class CommonDisplayHold:
    """不支持的平台上什么都不做，只记着撤没撤过。"""

    def __init__(self, owner: str) -> None:
        self.owner = owner
        self.active = True

    def release(self) -> None:
        self.active = False


class CommonPowerController:
    supported = False
    supported_actions: frozenset[PowerSignal] = frozenset()

    async def execute(self, action: PowerSignal) -> None:
        raise UnsupportedPlatformError("power")

    async def set_sleep_prevention(self, enabled: bool) -> None:
        raise UnsupportedPlatformError("prevent_sleep")

    def hold_display(self, owner: str) -> CommonDisplayHold:
        return CommonDisplayHold(owner)

    def release_display_holds(self) -> None:
        pass


power = CommonPowerController()
