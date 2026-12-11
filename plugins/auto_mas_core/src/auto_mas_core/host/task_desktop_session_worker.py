"""真实宿主模块 app.task.desktop_session_worker 的 SDK 导出：只开放 ``__all__`` 列出的名字。"""

from importlib import import_module
from typing import TYPE_CHECKING, Any

__all__ = [
    "GameMaintenanceDetected",
    "MAINTENANCE_RETURN_CODE",
    "detect_desktop_maintenance",
    "request_desktop_action",
    "run_desktop_action",
]

if TYPE_CHECKING:
    from app.task.desktop_session_worker import (
        MAINTENANCE_RETURN_CODE as MAINTENANCE_RETURN_CODE,
    )
    from app.task.desktop_session_worker import (
        GameMaintenanceDetected as GameMaintenanceDetected,
    )
    from app.task.desktop_session_worker import (
        detect_desktop_maintenance as detect_desktop_maintenance,
    )
    from app.task.desktop_session_worker import (
        request_desktop_action as request_desktop_action,
    )
    from app.task.desktop_session_worker import run_desktop_action as run_desktop_action
else:

    def __getattr__(name: str) -> Any:
        """按需从宿主 app.task.desktop_session_worker 取得已开放的同名能力；其余名字不对插件承诺。"""
        if name not in __all__:
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
        return getattr(import_module("app.task.desktop_session_worker"), name)
