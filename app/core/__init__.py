#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2024-2025 DLmaster361
#   Copyright © 2025 MoeSnowyFox
#   Copyright © 2025-2026 AUTO-MAS Team

#   This file is part of AUTO-MAS.

#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of
#   the License, or (at your option) any later version.

#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty
#   of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See
#   the GNU Affero General Public License for more details.

#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.

#   Contact: DLmaster_361@163.com


from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .background_tasks import BackgroundTaskManager as BackgroundTaskManager
    from .change_drain import ChangeGate as ChangeGate
    from .change_drain import TaskAdmissionClosed as TaskAdmissionClosed
    from .community import Community as Community
    from .config import Config as Config
    from .desktop_guard import DesktopGuard as DesktopGuard
    from .downloads import Downloads as Downloads
    from .game_calendar import GameCalendar as GameCalendar
    from .game_maintenance import GameMaintenance as GameMaintenance
    from .game_manager import GameManager as GameManager
    from .history import History as History
    from .i18n import I18n as I18n
    from .lifecycle import ShutdownCoordinator as ShutdownCoordinator
    from .maa_manager import MaaFWManager as MaaFWManager
    from .mcp import MCP as MCP
    from .notify import Notify as Notify
    from .plugin import Plugin as Plugin
    from .power import Power as Power
    from .startup import Startup as Startup
    from .startup_mute import StartupMute as StartupMute
    from .task_manager import TaskManager as TaskManager
    from .taskboard import Taskboard as Taskboard
    from .timer import MainTimer as MainTimer
    from .ws import Commands as Commands
    from .ws import Dispatcher as Dispatcher
    from .ws import MainConnection as MainConnection
    from .ws import Publisher as Publisher

_LAZY_EXPORTS = {
    "ChangeGate": (".change_drain", "ChangeGate"),
    "TaskAdmissionClosed": (".change_drain", "TaskAdmissionClosed"),
    "Plugin": (".plugin", "Plugin"),
    "Downloads": (".downloads", "Downloads"),
    "GameManager": (".game_manager", "GameManager"),
    "Power": (".power", "Power"),
    "Config": (".config", "Config"),
    "Notify": (".notify", "Notify"),
    "BackgroundTaskManager": (".background_tasks", "BackgroundTaskManager"),
    "MCP": (".mcp", "MCP"),
    "TaskManager": (".task_manager", "TaskManager"),
    "MainTimer": (".timer", "MainTimer"),
    "Startup": (".startup", "Startup"),
    "StartupMute": (".startup_mute", "StartupMute"),
    "MaaFWManager": (".maa_manager", "MaaFWManager"),
    "DesktopGuard": (".desktop_guard", "DesktopGuard"),
    "GameCalendar": (".game_calendar", "GameCalendar"),
    "GameMaintenance": (".game_maintenance", "GameMaintenance"),
    "History": (".history", "History"),
    "I18n": (".i18n", "I18n"),
    "ShutdownCoordinator": (".lifecycle", "ShutdownCoordinator"),
    "Community": (".community", "Community"),
    "Taskboard": (".taskboard", "Taskboard"),
    "MainConnection": (".ws", "MainConnection"),
    "Commands": (".ws", "Commands"),
    "Dispatcher": (".ws", "Dispatcher"),
    "Publisher": (".ws", "Publisher"),
}


def __getattr__(name: str):
    if name not in _LAZY_EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from app.execution_session.services import require_service

    require_service(name)
    module_name, attribute_name = _LAZY_EXPORTS[name]
    value = getattr(import_module(module_name, __name__), attribute_name)
    globals()[name] = value
    return value


__all__ = [
    "ChangeGate",
    "TaskAdmissionClosed",
    "Plugin",
    "Downloads",
    "GameManager",
    "Power",
    "Config",
    "Notify",
    "BackgroundTaskManager",
    "MCP",
    "TaskManager",
    "MainTimer",
    "Startup",
    "StartupMute",
    "MaaFWManager",
    "DesktopGuard",
    "GameCalendar",
    "GameMaintenance",
    "History",
    "I18n",
    "ShutdownCoordinator",
    "Community",
    "Taskboard",
    "MainConnection",
    "Commands",
    "Dispatcher",
    "Publisher",
]
