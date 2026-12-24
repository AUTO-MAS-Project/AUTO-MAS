from collections.abc import Callable

from .types import ReadySession


class SessionUnavailable(RuntimeError):
    """目标会话无法执行当前托管。"""


class SessionReadyTimeout(SessionUnavailable):
    """等待执行会话就绪超时。"""


class SessionConflict(SessionUnavailable):
    """会话互斥或正在关闭。"""


class SessionCleanupUnconfirmed(SessionUnavailable):
    """平台未能确认会话已经结束；不能把它当作已完成的退出收尾。"""

    def __init__(self, reason: str, *, is_gone: Callable[[], bool] | None = None):
        super().__init__(reason)
        self.is_gone = is_gone


class SessionOpeningCleanupRequired(SessionUnavailable):
    """A new, verified login still belongs to this failed opening, never to a worker."""

    def __init__(self, reason: str, session: ReadySession):
        super().__init__(reason)
        self.session = session


class SessionUnsupported(SessionUnavailable):
    """没有可用的执行会话实现。"""
