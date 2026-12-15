"""Notify 核心组件：实现位于本包，入口创建并持有全局单例。"""

from app.execution_session.services import service as _runtime_service

from .manager import NotificationManager

Notify = _runtime_service("notify", NotificationManager)

__all__ = ["Notify"]
