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
    from .manager import ConfigManager
    from .node import ConfigNode, LockTicket
    from .staging import StagedOp


class ConfigBinding(Protocol):
    def observed(self, node: ConfigNode) -> ConfigNode: ...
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
    """结束时直接抛出的错误会撤销工作区。已发布后的错误交由本地提交完成后报告。"""

    async def begin(self) -> None: ...
    async def end(self, *, commit: bool) -> BaseException | None: ...
    def begin_sync(self) -> None: ...
    def end_sync(self, *, commit: bool) -> BaseException | None: ...
    async def flush(self) -> None: ...


# 只有插件公开的事务入口需要建立对端边界。节点内部操作和本地运行树独立工作。
transaction_bridge: ContextVar[TransactionBridge | None] = ContextVar(
    "config_transaction_bridge", default=None
)


@dataclass
class CommitReceipt:
    """只观测原生提交结果。一次业务调用内部的信号或回调不占用外部操作序号。"""

    owner: object
    on_event: Callable[[ConfigNode, ConfigEvent], None]
    target: ConfigNode | None = None
    started: bool = False
    published: bool = False
    results: list[bool] = field(default_factory=list)
    additions: dict[int, int] = field(default_factory=dict)

    def start(self, node: ConfigNode, owner: object) -> bool:
        if self.started or self.target is not node or self.owner is not owner:
            return False
        self.started = True
        return True

    def record(self, op: StagedOp, *, ok: bool) -> None:
        # 集合事件和原生操作共享同一份新增参数。只保留成功操作的序号，不复制载荷。
        if ok and op.add_arguments is not None:
            self.additions[id(op.add_arguments)] = len(self.results)
        self.results.append(ok)

    def observe(
        self, sender: ConfigNode | None, event: ConfigEvent, manager: ConfigManager
    ) -> None:
        ctx = manager.current
        if (
            sender is not None
            and ctx is not None
            and ctx.owner is self.owner
            and not ctx.finishing_callbacks
        ):
            self.on_event(sender, event)


commit_receipt: ContextVar[CommitReceipt | None] = ContextVar(
    "config_receipt", default=None
)
