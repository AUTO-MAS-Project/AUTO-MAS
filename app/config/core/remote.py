"""受管视图的内部适配接口。配置框架不依赖进程、传输协议或调度器。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
from inspect import Parameter, iscoroutinefunction, signature
from typing import TYPE_CHECKING, Any, Protocol, get_type_hints
from uuid import UUID

if TYPE_CHECKING:
    from ..signals import ConfigEvent
    from .entry import ConfigEntry
    from .node import ConfigNode, LockTicket
    from .staging import StagedOp


class ConfigBinding(Protocol):
    def locked(self, node: ConfigNode) -> bool: ...
    def stage(self, node: ConfigNode, op: StagedOp) -> None: ...
    async def commit(self, node: ConfigNode) -> None: ...
    async def update(
        self, node: ConfigEntry, other: ConfigEntry, *, check_visibility: bool
    ) -> None: ...
    def validate(self, node: ConfigEntry, data: dict[str, Any]) -> Any: ...
    def read(self, node: ConfigEntry, group: str, field: str) -> Any: ...
    def assign(
        self, node: ConfigEntry, group: str, field: str, value: object
    ) -> None: ...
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
            self, method.__name__, args, kwargs, annotation
        )

    setattr(invoke, "__config_host_operation__", method)
    return invoke


class TransactionBridge(Protocol):
    async def begin(self) -> None: ...
    async def end(self, *, commit: bool) -> None: ...
    def begin_sync(self) -> None: ...
    def end_sync(self, *, commit: bool) -> None: ...
    async def flush(self) -> None: ...


# 只有插件公开的事务入口需要建立对端边界。节点内部操作和本地运行树独立工作。
transaction_bridge: ContextVar[TransactionBridge | None] = ContextVar(
    "config_transaction_bridge", default=None
)


@dataclass
class CommitReceipt:
    """只观测原生提交结果。一次业务调用内部的信号或回调不占用外部操作序号。"""

    owner: object
    target: ConfigNode | None = None
    started: bool = False
    published: bool = False
    results: list[bool] = field(default_factory=list)
    watched: set[int] = field(default_factory=set)
    events: list[ConfigEvent] = field(default_factory=list)

    @staticmethod
    def published_event(event: ConfigEvent) -> None:
        # 显式事务可能在后续调用才发布。只写入实际完成根事务的回执。
        if (receipt := commit_receipt.get()) is not None:
            receipt.events.append(event)


commit_receipt: ContextVar[CommitReceipt | None] = ContextVar(
    "config_receipt", default=None
)
