"""设置页手动注销未接管分身。预览关闭和退出应用不走这条路径。"""

import time
from dataclasses import dataclass
from uuid import uuid4

from ..types import CloseResult, ExecutionSessionTarget, ReadySession
from .session_identity import existing_child, logoff_ready_session


@dataclass(frozen=True)
class ProcessSnapshot:
    names: tuple[str, ...] | None
    instances: frozenset[tuple[int, float]]


def _programs(session: ReadySession) -> ProcessSnapshot:
    from .inventory import unmanaged_processes

    instances: set[tuple[int, float]] = set()
    names = unmanaged_processes(session.session_id, instances=instances)
    return ProcessSnapshot(names, frozenset(instances))


@dataclass(frozen=True)
class LogoffConfirmation:
    session: ReadySession
    processes: ProcessSnapshot
    token: str
    expires: float

    @classmethod
    def inspect(cls, target: ExecutionSessionTarget) -> "LogoffConfirmation | None":
        session = existing_child(target)
        if session is None:
            return None
        return cls(session, _programs(session), uuid4().hex, time.monotonic() + 120)

    def logoff(self) -> CloseResult:
        if (
            time.monotonic() >= self.expires
            or existing_child(self.session.target) != self.session
        ):
            return CloseResult(False, "session_changed")
        current = _programs(self.session)
        # 已退出的进程无需再次确认。新增、PID 复用或原本可查的清单变为未知时停止。
        if self.processes.names is not None and current.names is None:
            return CloseResult(False, "session_changed")
        if current.instances - self.processes.instances:
            return CloseResult(False, "session_changed")
        return logoff_ready_session(self.session, require_child=True)
