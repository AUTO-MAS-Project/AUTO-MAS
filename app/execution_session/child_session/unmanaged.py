"""设置页手动注销未接管分身。预览关闭和退出应用不走这条路径。"""

import time
from dataclasses import dataclass
from uuid import uuid4

from ..types import CloseResult, ExecutionSessionTarget, ReadySession
from .session_identity import existing_child, logoff_ready_session


def _programs(session: ReadySession) -> tuple[str, ...] | None:
    from .inventory import unmanaged_processes

    return unmanaged_processes(session.session_id)


@dataclass(frozen=True)
class LogoffConfirmation:
    session: ReadySession
    programs: tuple[str, ...] | None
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
        if self.programs is not None:
            current = _programs(self.session)
            if current is None or set(current).difference(self.programs):
                return CloseResult(False, "session_changed")
        return logoff_ready_session(self.session, require_child=True)
