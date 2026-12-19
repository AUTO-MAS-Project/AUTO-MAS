"""宿主执行会话公共入口。导入时不探测环境或启动会话。"""

import platform
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.models.config import ScriptEntry
    from app.models.task import TaskScriptItem

from .child_session.provider import ChildSessionProvider
from .local_user_session.preview import LocalPreviewService
from .local_user_session.provider import LocalUserSessionProvider
from .local_user_session.settings import LocalSessionConfig
from .manager import ExecutionSessionManager, SessionLease
from .provider import ExecutionSessionProvider, WorkerHandle
from .types import (
    ExecutionSessionRef,
    ExecutionSessionSpec,
    ExecutionSessionTarget,
    QueueSessionRef,
    WorkerLaunchSpec,
)


def _local_session_config_path() -> Path:
    from app.core import Config

    return Config.config_path / "local-rdp.json"


def _local_rdp_executable() -> Path:
    import os

    from app.core import Config

    root = Path(os.getenv("AUTO_MAS_APP_ROOT") or Config.install_path)
    bundled = root / "resources" / "local-rdp" / "auto-mas-local-rdp.exe"
    if bundled.is_file() or os.getenv("AUTO_MAS_ENV") == "production":
        return bundled
    return Config.source_path / "frontend" / "build-native" / "local-rdp" / bundled.name


_LOCAL_SUPPORTED = sys.platform == "win32" and platform.machine().lower() in {
    "amd64",
    "x86_64",
}
sessions = ExecutionSessionManager(
    local_config=LocalSessionConfig(_local_session_config_path)
    if _LOCAL_SUPPORTED
    else None
)
local_preview_service = LocalPreviewService(sessions, _local_rdp_executable)
child_provider = ChildSessionProvider()
if sys.platform == "win32":
    sessions.register(child_provider)
if _LOCAL_SUPPORTED:
    sessions.register(LocalUserSessionProvider(local_preview_service))

__all__ = [
    "ExecutionSessionManager",
    "SessionLease",
    "ExecutionSessionProvider",
    "WorkerHandle",
    "WorkerLaunchSpec",
    "ExecutionSessionRef",
    "ExecutionSessionSpec",
    "ExecutionSessionTarget",
    "QueueSessionRef",
    "sessions",
    "child_provider",
    "run_remote_script",
]


async def run_remote_script(
    lease: SessionLease,
    script: "TaskScriptItem",
    entry: "ScriptEntry",
    module: str,
    spec: WorkerLaunchSpec,
) -> None:
    from .remote_runner import RemoteL3Runner

    await RemoteL3Runner(script, entry).run(lease, module, spec)
