class SessionUnavailable(RuntimeError):
    """目标会话无法执行当前托管。"""


class SessionReadyTimeout(SessionUnavailable):
    """等待执行会话就绪超时。"""


class SessionConflict(SessionUnavailable):
    """会话互斥或正在关闭。"""


class SessionUnsupported(SessionUnavailable):
    """没有可用的执行会话实现。"""
