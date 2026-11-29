"""只读访问当前 MAS 桌面分身；调用方持有读取器并负责关闭。"""

from app.core.desktop_session.lifecycle import DesktopSessionConflict
from app.core.desktop_session.preview import connected_session_id, desktop_frames

__all__ = ["DesktopSessionConflict", "connected_session_id", "desktop_frames"]
