"""插件核心组件；本包创建并持有唯一的宿主插件管理器。"""

from app.execution_session.services import service as _runtime_service

from .manager import _PluginManager

Plugin = _runtime_service("plugin", _PluginManager)

__all__ = ["Plugin"]
