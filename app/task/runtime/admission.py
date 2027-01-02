"""执行会话准入由宿主同步完成，不调用专项会话探测，也不预占资源。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from app.execution_session.errors import SessionUnsupported
from app.execution_session.types import ExecutionSessionSpec
from app.models.config import ScriptEntry
from app.models.task import TaskMode
from app.plugin.errors import PluginBusyError, PluginPrecheckError
from app.task.runtime.games import remote_binding
from app.task.user_expander import _automatic_task_config
from app.utils import get_logger

logger = get_logger("任务调度")

if TYPE_CHECKING:
    from app.plugin.base.script import ScriptTypeDecl

ExecutionSessionReason = Literal[
    "unsupported_config", "plugin_unsupported", "plugin_unavailable", "invalid_device"
]
CONFIRMABLE_REASONS = ("unsupported_config", "plugin_unsupported")
CHILD = ExecutionSessionSpec(kind="child_session")


def remote_reason(
    entry: ScriptEntry, decl: ScriptTypeDecl, session: ExecutionSessionSpec
) -> ExecutionSessionReason | None:
    """调用方已持有适配器调用门。仅检查托管，账号覆写等 L3 选中并锁定后再验证。"""
    try:
        # 显隐条件可能来自专项配置模型，检查期间禁止写配置。
        with _automatic_task_config(entry, TaskMode.AUTO_PROXY, read_only=True):
            remote_binding(entry)
    except SessionUnsupported:
        return "invalid_device"
    except Exception as error:
        logger.warning(f"无法读取托管游戏绑定：{type(error).__name__}")
        return "plugin_unavailable"
    if TaskMode.AUTO_PROXY not in decl.supported_modes:
        return "unsupported_config"
    if session.kind in (decl.unsupported_execution_sessions or ()):
        return "plugin_unsupported"
    return None


def query_task_reason(
    entry: object, session: ExecutionSessionSpec = CHILD
) -> ExecutionSessionReason | None:
    from app.core import Plugin

    if session.kind == "main":
        return None
    if entry is None:
        return "plugin_unavailable"
    if not isinstance(entry, ScriptEntry):
        return "unsupported_config"
    try:
        with Plugin.execution_adapter(entry) as (decl, _):
            return remote_reason(entry, decl, session)
    except (PluginBusyError, PluginPrecheckError):
        return "plugin_unavailable"


def reason_message(reason: ExecutionSessionReason) -> str:
    if reason == "invalid_device":
        return "目标执行会话需要有效的客户端游戏和设备（invalid_device）"
    if reason == "plugin_unsupported":
        return f"当前插件不支持目标执行会话（{reason}）"
    if reason == "unsupported_config":
        return f"当前配置不支持目标执行会话（{reason}）"
    return f"托管插件当前不可用，请检查插件状态和日志后重试（{reason}）"
