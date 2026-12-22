"""插件系统统一异常。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.config.errors import ReportableError


class PluginError(ReportableError):
    """插件系统基类错误；消息会作为插件命令的失败原因显示给用户。"""

    def __init__(self, message: str, *, payload: dict[str, Any] | None = None) -> None:
        """保存插件错误消息与结构化附加信息，供生命周期和接口层报告失败原因。"""
        super().__init__(message, payload=payload)


class PluginBusyError(PluginError):
    """忙锁占用：禁止并发生命周期动作。"""


class PluginPrecheckError(PluginError):
    """预检失败：不进入过渡态、不执行预设。"""


class PluginNotFoundError(PluginError):
    """列表中不存在该插件。"""


class PluginStateError(PluginError):
    """当前状态或操作限制不允许该操作。"""


class PluginOperationError(PluginError):
    """预检已通过，执行阶段失败。"""


@dataclass
class VersionConflict:
    plugin_name: str
    distribution: str
    required: str
    proposed: str
    message: str
