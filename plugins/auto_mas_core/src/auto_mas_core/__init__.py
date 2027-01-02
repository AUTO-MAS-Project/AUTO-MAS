"""AUTO-MAS 插件协议与开发 SDK。

公开能力：
- 顶层：基类、Config、Plugin（Manager 单例）、PLUGIN（核心插件入口类）
- ``auto_mas_core.utils`` / ``auto_mas_core.services``：宿主整包再导出
- ``auto_mas_core.plugin.services`` / ``.http``：插件系统总线与 HTTP（导入路径消歧）
"""

from __future__ import annotations

import tomllib
from importlib.metadata import version
from pathlib import Path
from typing import TYPE_CHECKING, Any

from packaging.version import Version

from app.config import (
    CollectionAddArguments,
    CollectionChangeEvent,
    ConfigCollection,
    ConfigEntry,
    ConfigGroup,
    ConfigTableColumn,
    DeclarativeBlock,
    DualKeyCollection,
    DualKeyEntry,
    ExecutablePath,
    FieldChangeEvent,
    FilePath,
    FolderPath,
    HostBlock,
    HostBlockName,
    JsonDictString,
    JsonListString,
    LockTicket,
    OptionHint,
    PluginBlock,
    ScriptRootPath,
    Trigger,
    UiBlock,
    UiSection,
    UiStep,
    UiVisibility,
    Virtual,
    collection,
    config_manager,
    encrypted,
    host_operation,
    select,
    trigger,
    trigger_field,
    ui,
    ui_visibility,
    virtual_field,
)
from app.config.types import STANDARD_BLOCKED_DIRS, path_policy
from app.core.background_tasks import BackgroundTaskGroup, BackgroundTaskHandle
from app.execution_session.services import current_execution_session
from app.execution_session.types import ExecutionSessionKind
from app.models.config import (
    EmulatorDeviceEntry,
    EmulatorEntry,
    GameDeviceEntry,
    GameEntry,
    PlanEntry,
    PluginConfig,
    ScriptEntry,
    ToolEntry,
    UserConfigMode,
    UserEntry,
)
from app.models.config.game_binding import AccountGameBinding, GameBinding
from app.models.config.tag import TagItem
from app.models.schema import (
    DownloadRequest,
    DownloadSnapshot,
    WSPluginMessageData,
    WSPluginMessageImageData,
)
from app.models.task import (
    LogRecord,
    TaskMode,
    TaskScriptItem,
    TaskUserItem,
)
from app.plugin.base import (
    TRIGGER_TICKET,
    BasePlugin,
    DeviceHandle,
    DeviceStatus,
    DeviceSubscribeError,
    DeviceSubscription,
    EmulatorControl,
    EmulatorExpect,
    ExtensionPlugin,
    GameAdapterPlugin,
    GameControl,
    GameTypeDecl,
    ManagedEmulatorControl,
    ScriptAdapterPlugin,
    ScriptTypeDecl,
    ToolDecl,
    ToolPlugin,
)
from app.plugin.base.client import ClientControl
from app.plugin.base.extension import ExtensionRuntime
from app.plugin.base.script import FirstAccountMode, UnsupportedExecutionSession
from app.plugin.errors import PluginBusyError, PluginError, PluginPrecheckError
from app.plugin.http import plugin_route
from app.plugin.services import ServiceResolver
from app.plugin.types import PLUGIN_API_VERSION, PluginState
from app.plugin.ws_relay import (
    PluginWsImage,
    PluginWsMessageKind,
    PluginWsRelay,
    send_plugin_ws_message,
)
from app.task import (
    MODE_WORKERS,
    AutoProxyWorker,
    ModeWorker,
    ScriptConfigWorker,
    ScriptViewWorker,
    UserExpander,
)
from app.task.user_expander import ScriptSkip
from app.utils.common.config.restore import ConfigRestorePool, RestoreContext

from .core_plugin import CorePlugin

# 源码导入跟随本项目声明；wheel 导入读取自身发行元数据。
_project = Path(__file__).resolve().parents[2] / "pyproject.toml"
__version__ = (
    str(
        Version(
            tomllib.loads(_project.read_text(encoding="utf-8"))["project"]["version"]
        )
    )
    if _project.is_file()
    else version("auto-mas-core")
)

if TYPE_CHECKING:
    from app.core.config import Config as Config
    from app.core.history import History as History
    from app.core.plugin import Plugin as Plugin
    from app.core.ws import Publisher as Publisher
    from app.core.ws import protocol as protocol
    from app.models.schema import WSTaskNoticeData as WSTaskNoticeData

# 发现入口：核心插件类（非 Manager）
PLUGIN = CorePlugin
AdapterRuntime = ExtensionRuntime  # 兼容已发布插件的旧导入名。

_LAZY = {
    "Config": ("app.core.config", "Config"),
    "Plugin": ("app.core.plugin", "Plugin"),
    "Publisher": ("app.core.ws", "Publisher"),
    "protocol": ("app.core.ws", "protocol"),
    "WSTaskNoticeData": ("app.models.schema", "WSTaskNoticeData"),
    "History": ("app.core", "History"),
}


if not TYPE_CHECKING:

    def __getattr__(name: str) -> Any:
        """按 SDK 公开导出表惰性取得宿主能力并缓存，未公开的名称按属性缺失处理。"""
        target = _LAZY.get(name)
        if target is None:
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
        module_name, attr = target
        from importlib import import_module

        value = getattr(import_module(module_name), attr)
        globals()[name] = value
        return value


__all__ = [
    "CollectionAddArguments",
    "CollectionChangeEvent",
    "BackgroundTaskGroup",
    "BackgroundTaskHandle",
    "DownloadRequest",
    "DownloadSnapshot",
    "MODE_WORKERS",
    "AutoProxyWorker",
    "ModeWorker",
    "ScriptConfigWorker",
    "ScriptViewWorker",
    "ExtensionRuntime",
    "AdapterRuntime",
    "ServiceResolver",
    "TRIGGER_TICKET",
    "ClientControl",
    "BasePlugin",
    "Config",
    "config_manager",
    "ConfigCollection",
    "DualKeyCollection",
    "DualKeyEntry",
    "ConfigEntry",
    "host_operation",
    "ConfigGroup",
    "GameBinding",
    "AccountGameBinding",
    "ConfigRestorePool",
    "ConfigTableColumn",
    "CorePlugin",
    "DeviceHandle",
    "DeviceStatus",
    "DeviceSubscribeError",
    "DeviceSubscription",
    "EmulatorControl",
    "ManagedEmulatorControl",
    "EmulatorDeviceEntry",
    "EmulatorEntry",
    "EmulatorExpect",
    "ExecutablePath",
    "FilePath",
    "FirstAccountMode",
    "FolderPath",
    "JsonDictString",
    "JsonListString",
    "ExtensionPlugin",
    "FieldChangeEvent",
    "GameAdapterPlugin",
    "GameControl",
    "GameTypeDecl",
    "GameDeviceEntry",
    "GameEntry",
    "LogRecord",
    "History",
    "__version__",
    "LockTicket",
    "OptionHint",
    "RestoreContext",
    "ScriptRootPath",
    "HostBlockName",
    "HostBlock",
    "DeclarativeBlock",
    "PluginBlock",
    "UiBlock",
    "UiSection",
    "UiStep",
    "UiVisibility",
    "PLUGIN",
    "PLUGIN_API_VERSION",
    "Plugin",
    "PluginConfig",
    "PlanEntry",
    "PluginBusyError",
    "PluginError",
    "Publisher",
    "PluginWsImage",
    "PluginWsMessageKind",
    "PluginWsRelay",
    "ScriptEntry",
    "TagItem",
    "ToolDecl",
    "ToolEntry",
    "ToolPlugin",
    "TaskMode",
    "TaskScriptItem",
    "TaskUserItem",
    "UserEntry",
    "UserConfigMode",
    "UserExpander",
    "ScriptSkip",
    "WSTaskNoticeData",
    "WSPluginMessageData",
    "WSPluginMessageImageData",
    "encrypted",
    "protocol",
    "select",
    "send_plugin_ws_message",
    "virtual_field",
    "PluginPrecheckError",
    "PluginState",
    "ScriptAdapterPlugin",
    "ScriptTypeDecl",
    "UnsupportedExecutionSession",
    "ExecutionSessionKind",
    "current_execution_session",
    "Trigger",
    "Virtual",
    "collection",
    "plugin_route",
    "trigger",
    "trigger_field",
    "ui",
    "ui_visibility",
    "STANDARD_BLOCKED_DIRS",
    "path_policy",
]
