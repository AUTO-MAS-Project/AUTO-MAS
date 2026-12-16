"""宿主执行会话公共入口。导入时不探测环境或启动会话。"""

import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.models.config import ScriptEntry
    from app.models.task import TaskScriptItem

from .child_session.provider import ChildSessionProvider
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


def _idle_policy():
    from app.core import Config

    return Config.setting.DesktopSession.IdleClosePolicy


def _local_session_config_path() -> Path:
    from app.core import Config

    return Config.config_path / "local-rdp.json"


sessions = ExecutionSessionManager(
    policy=_idle_policy,
    local_config=LocalSessionConfig(_local_session_config_path)
    if sys.platform == "win32"
    else None,
)

child_provider = ChildSessionProvider()
if sys.platform == "win32":
    sessions.register(child_provider)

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
