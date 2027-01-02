"""宿主执行会话公共入口。导入时不探测环境或启动会话。"""

import asyncio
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
    ReadySession,
    WorkerLaunchSpec,
)

_preview_notify_tasks: set[asyncio.Task[None]] = set()


def _notify_task_session_ready(session: ReadySession) -> None:
    """任务进入非主执行会话后通知本机前端按静默模式处理预览窗口。"""
    from app.core import Config, Publisher
    from app.core.ws import protocol

    silent = bool(Config.setting.Function.IfSilence)
    payload: dict[str, str | bool] = {
        "target": session.target.ref,
        "kind": session.target.kind,
        "silent": silent,
    }
    if session.target.channel_id is not None:
        payload["channelId"] = session.target.channel_id

    async def publish() -> None:
        await Publisher.send(
            id=session.target.kind,
            type=protocol.EXECUTION_SESSION_PREVIEW,
            data=payload,
        )

    task = asyncio.get_running_loop().create_task(publish())
    _preview_notify_tasks.add(task)
    task.add_done_callback(_preview_notify_tasks.discard)


def _local_session_config_path() -> Path:
    from app.core import Config

    return Config.config_path / "local-rdp.json"


def _local_rdp_executable() -> Path:
    import os

    from app.core import Config

    exe_name = "auto-mas-local-rdp.exe"
    # 桌面端通过 Runtime 显式透传组件根目录，避免未打包源码复用发行目录时前后端分叉。
    explicit_root = os.getenv("AUTO_MAS_LOCAL_RDP_ROOT", "").strip()
    if explicit_root:
        return Path(explicit_root) / "local-rdp" / exe_name

    root = Path(os.getenv("AUTO_MAS_APP_ROOT") or Config.install_path)
    bundled = root / "resources" / "local-rdp" / exe_name
    dev_native = (
        Config.source_path / "frontend" / "build-native" / "local-rdp" / exe_name
    )
    if os.getenv("AUTO_MAS_ENV") == "production":
        return bundled
    if dev_native.is_file():
        return dev_native
    if bundled.is_file():
        return bundled
    return dev_native


_LOCAL_SUPPORTED = sys.platform == "win32" and platform.machine().lower() in {
    "amd64",
    "x86_64",
}
sessions = ExecutionSessionManager(
    local_config=LocalSessionConfig(_local_session_config_path)
    if _LOCAL_SUPPORTED
    else None,
    on_task_session_ready=_notify_task_session_ready,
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
    *,
    stop: asyncio.Event | None = None,
) -> None:
    from .remote_runner import RemoteL3Runner

    runner = RemoteL3Runner(script, entry)
    if stop is not None:
        runner.stop = stop
    await runner.run(lease, module, spec)
