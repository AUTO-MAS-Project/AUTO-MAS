"""受管视图的内部适配接口。配置框架不依赖进程、传输协议或调度器。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
from inspect import Parameter, iscoroutinefunction, signature
from typing import TYPE_CHECKING, Any, Protocol, get_type_hints
from uuid import UUID

if TYPE_CHECKING:
    from contextlib import AbstractAsyncContextManager, AbstractContextManager
    from pathlib import Path

    from pydantic import SerializationInfo

    from ..signals import CollectionAddArguments, ConfigEvent
    from .entry import ConfigEntry
    from .group import ConfigGroup
    from .node import ConfigNode, LockTicket


class ConfigBinding(Protocol):
    def locked(self, node: ConfigNode) -> bool: ...
    def registration(
        self, node: ConfigNode, operation: str, value: str | None = None
    ) -> None: ...
    def write(
        self, node: ConfigEntry, group: str, field: str, value: object
    ) -> None: ...
    def subscribe(
        self, node: ConfigNode, fn: Callable, *, disconnect: bool, **options: Any
    ) -> None: ...
    async def send(
        self, node: ConfigNode, event: ConfigEvent, *, anonymous: bool
    ) -> None: ...
    def query(
        self, node: ConfigNode, operation: str, key: UUID | str | None = None
    ) -> Any: ...
    def effective(self, node: ConfigNode) -> Any: ...
    def deleted(self, node: ConfigNode) -> bool: ...
    def read(self, node: ConfigEntry, group: str, field: str) -> Any: ...
    def visibility(self, node: ConfigEntry, group: str, field: str | None) -> str: ...
    def dump(
        self, node: ConfigNode, group: str | None, as_json: bool, /, **options: Any
    ) -> Any: ...
    def dump_nested(
        self, node: ConfigNode, info: SerializationInfo, group: str | None = None
    ) -> dict[str, Any]: ...
    def group_equals(
        self, node: ConfigEntry, group: str, other: ConfigGroup
    ) -> bool: ...
    def collect_trigger_tasks(
        self, entry: ConfigEntry
    ) -> AbstractContextManager[dict[str, UUID]]: ...
    def trigger(
        self,
        node: ConfigEntry,
        group: str,
        field: str,
        value: bool | None,
        *,
        direct: bool,
    ) -> UUID | None: ...
    async def invoke(
        self,
        node: ConfigEntry,
        operation: str,
        args: tuple,
        kwargs: dict,
        result_type: Any,
    ) -> Any: ...
    async def lock(
        self, node: ConfigNode, *, exclusive: bool, cascade: bool
    ) -> LockTicket: ...
    async def try_lock_x(
        self, node: ConfigNode, *, cascade: bool
    ) -> LockTicket | None: ...
    async def unlock(self, node: ConfigNode, ticket: LockTicket) -> None: ...


def host_operation(
    method: Callable[..., Awaitable[Any]],
) -> Callable[..., Awaitable[Any]]:
    """显式声明需要宿主资源的异步配置方法。仅登记的方法能被跨进程调用。"""
    if not iscoroutinefunction(method) or any(
        param.kind in (Parameter.VAR_POSITIONAL, Parameter.VAR_KEYWORD)
        for param in signature(method).parameters.values()
    ):
        raise TypeError("宿主配置操作必须是参数明确的异步方法")

    @wraps(method)
    async def invoke(self: ConfigEntry, *args: Any, **kwargs: Any) -> Any:
        if self._remote is None:
            return await method(self, *args, **kwargs)
        annotation = get_type_hints(method).get("return")
        return await self._remote.invoke(
            node=self,
            operation=method.__name__,
            args=args,
            kwargs=kwargs,
            result_type=annotation,
        )

    setattr(invoke, "__config_host_operation__", method)
    return invoke


class TransactionBridge(Protocol):
    """公开事务与回调直接转给实际执行这些操作的管理器。"""

    async def begin(self, *, new_boundary: bool) -> None: ...
    async def end(self, *, commit: bool) -> None: ...
    def begin_sync(self, *, new_boundary: bool) -> None: ...
    def end_sync(self, *, commit: bool) -> None: ...
    def register(self, fn: Callable, *, rollback: bool) -> None: ...
    def subscribe_class(
        self, cls: type[ConfigNode], fn: Callable, **options: Any
    ) -> bool: ...
    def in_transaction(self) -> bool: ...
    def owns_execution(self) -> bool: ...
    def execution_gate(self, *, wait: bool) -> AbstractAsyncContextManager[None]: ...
    def trigger_target(self, uid: UUID) -> ConfigEntry: ...
    def trigger_cancelling(self, uid: UUID) -> bool: ...
    def active_trigger_count(self) -> int: ...
    def iter_persist_roots(self) -> Iterator[ConfigNode]: ...
    async def export(self, target: Path) -> None: ...
    async def flush(self, *, written: set[Path] | None) -> None: ...


transaction_bridge: ContextVar[TransactionBridge | None] = ContextVar(
    "config_transaction_bridge"
)
_worker_bridge: Callable[[], TransactionBridge | None] | None = None


@contextmanager
def worker_bridge(provider: Callable[[], TransactionBridge | None]) -> Iterator[None]:
    """一个分身进程只服务一条连接。普通线程不继承 ContextVar，也须走该连接。"""
    global _worker_bridge
    previous, _worker_bridge = _worker_bridge, provider
    # 业务主线程显式挂载和归还当前连接，避免进程自身的初始化与退出清理误用宿主事务。
    token = transaction_bridge.set(None)
    try:
        yield
    finally:
        transaction_bridge.reset(token)
        _worker_bridge = previous


def current_bridge() -> TransactionBridge | None:
    return transaction_bridge.get(_worker_bridge() if _worker_bridge else None)


@dataclass(frozen=True)
class RemoteInvocation:
    """现场同步函数先返回调用结果。若结果仍需等待，在信号的第二阶段执行。"""

    invoke: Callable[[], Awaitable[object]]


@dataclass(frozen=True)
class DeferredInput:
    """原生字段在应用时读取可变实参，跨进程引用也在该位置取值。"""

    read: Callable[[], Awaitable[object]]


@dataclass
class CommitReceipt:
    """原生提交的进度和结果。内部信号或回调不占用外部操作序号。"""

    owner: object
    on_create: Callable[[ConfigNode, CollectionAddArguments | ConfigNode], None]
    resolve_target: Callable[[], ConfigNode] | None = None
    started: bool = False
    published: bool = False
    results: list[bool] = field(default_factory=list)

    def start(self, node: ConfigNode, owner: object) -> bool:
        if self.started or self.owner is not owner or self.resolve_target is None:
            return False
        # 此时原生提交已取得写入口，重新解析等待期间可能失效的目标。
        if self.resolve_target() is not node:
            return False
        self.started = True
        return True


commit_receipt: ContextVar[CommitReceipt | None] = ContextVar(
    "config_receipt", default=None
)
