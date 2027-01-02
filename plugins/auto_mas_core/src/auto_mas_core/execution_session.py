"""托管实际执行位置与本机工具的只读预览。"""

from app.core.local_control_auth import authenticated_local_tool
from app.execution_session.child_session.preview import (
    connected_session_id,
    desktop_frames,
)
from app.execution_session.errors import SessionUnavailable
from app.execution_session.services import current_execution_session
from app.execution_session.types import ExecutionSessionKind

__all__ = [
    "ExecutionSessionKind",
    "current_execution_session",
    "SessionUnavailable",
    "authenticated_local_tool",
    "connected_session_id",
    "desktop_frames",
]
