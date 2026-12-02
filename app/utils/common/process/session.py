"""Windows 进程会话的归属核验。"""

from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

_parent_scope: Callable[[], int | None] | None = None


@dataclass(frozen=True)
class DesktopProcessTarget:
    session_id: int
    source: Path
    root: Path
    can_enter: Callable[[], bool] = field(
        default=lambda: True, compare=False, repr=False
    )


desktop_process_target: ContextVar[DesktopProcessTarget | None] = ContextVar(
    "desktop_process_target", default=None
)

# 仅在受理时传递跟随模式的专项快照；None 表示本次请求的全部专项。
desktop_script_ids: ContextVar[frozenset[str] | None] = ContextVar(
    "desktop_script_ids", default=None
)


def configure_parent_scope(resolve: Callable[[], int | None]) -> None:
    global _parent_scope
    _parent_scope = resolve


def restricted_session() -> int | None:
    target = desktop_process_target.get()
    if target is not None:
        return target.session_id
    return _parent_scope() if _parent_scope is not None else None


def process_in_scope(pid: int) -> bool:
    return matches_session(pid, restricted_session())


def matches_session(pid: int, session_id: int | None) -> bool:
    if session_id is None:
        return True
    from app.utils.windows.desktop_session.native import process_session

    try:
        return process_session(pid) == session_id
    except OSError:
        return False
