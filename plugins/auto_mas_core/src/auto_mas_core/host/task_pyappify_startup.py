"""真实宿主模块 app.task.pyappify_startup 的 SDK 导出。"""

from importlib import import_module
from typing import TYPE_CHECKING, Any

__all__ = ["open_launcher_logs", "wait_for_launcher_process"]

if TYPE_CHECKING:
    from app.task.pyappify_startup import (
        open_launcher_logs as open_launcher_logs,
    )
    from app.task.pyappify_startup import (
        wait_for_launcher_process as wait_for_launcher_process,
    )
else:

    def __getattr__(name: str) -> Any:
        """按需从宿主 app.task.pyappify_startup 取得已开放的同名能力。"""
        if name not in __all__:
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
        return getattr(import_module("app.task.pyappify_startup"), name)
