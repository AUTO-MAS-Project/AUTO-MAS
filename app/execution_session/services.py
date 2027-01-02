"""插件执行期间的实际会话。宿主负责绑定，插件只读。"""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from .types import ExecutionSessionKind


@dataclass
class _Execution:
    kind: ExecutionSessionKind
    active: bool = True


_current: ContextVar[_Execution | None] = ContextVar("execution_session", default=None)


@contextmanager
def bind_execution_session(kind: ExecutionSessionKind):
    execution = _Execution(kind)
    token = _current.set(execution)
    try:
        yield
    finally:
        # 继承上下文的后台任务不能在本次托管结束后继续读到旧位置。
        execution.active = False
        _current.reset(token)


def current_execution_session() -> ExecutionSessionKind:
    """返回当前托管实际执行位置。仅用于诊断或必要的环境适配，请保持各会话业务逻辑一致。"""
    execution = _current.get()
    if execution is None or not execution.active:
        raise RuntimeError("当前不在托管执行上下文中")
    return execution.kind
