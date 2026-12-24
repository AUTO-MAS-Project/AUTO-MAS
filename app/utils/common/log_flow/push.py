"""供执行侧使用的会话上报契约，不暴露来源或运行身份。"""

from collections.abc import Callable
from enum import StrEnum
from typing import Protocol, TypedDict

from .observation import DurationMs, NodeAttributes, NodeDisplayStatus, ReportedNodeKey


class _NodeOptions(TypedDict, total=False):
    item_key: ReportedNodeKey
    duration_ms: DurationMs


class SubmitResult(StrEnum):
    ACCEPTED = "accepted"
    BACKPRESSURE = "backpressure"
    TOO_LARGE = "too_large"
    CLOSED = "closed"
    INVALID = "invalid"


class PushReporter(Protocol):
    """在 MAS 事件循环内非阻塞上报；接受仅表示宿主入队。

    timestamp 为可转换为本地时间的 Unix 秒数，省略时不附时间。
    """

    def text(self, text: str, *, timestamp: float | None = None) -> SubmitResult: ...

    def node(
        self,
        node_type: str,
        text: str,
        *,
        timestamp: float | None = None,
        node_id: str | None = None,
        status: NodeDisplayStatus | None = None,
        attributes: NodeAttributes = (),
        item_key: ReportedNodeKey | None = None,
        duration_ms: DurationMs | None = None,
    ) -> SubmitResult: ...

    def withdraw(self, node_id: str) -> SubmitResult: ...


class GuardedReporter:
    """没有可用会话或插件实例已撤销时返回已关闭。"""

    def __init__(
        self, reporter: PushReporter | None, accepting: Callable[[], bool]
    ) -> None:
        self._reporter = reporter
        self._accepting = accepting

    def text(self, text: str, *, timestamp: float | None = None) -> SubmitResult:
        if self._reporter is None or not self._accepting():
            return SubmitResult.CLOSED
        return self._reporter.text(text, timestamp=timestamp)

    def node(
        self,
        node_type: str,
        text: str,
        *,
        timestamp: float | None = None,
        node_id: str | None = None,
        status: NodeDisplayStatus | None = None,
        attributes: NodeAttributes = (),
        item_key: ReportedNodeKey | None = None,
        duration_ms: DurationMs | None = None,
    ) -> SubmitResult:
        if self._reporter is None or not self._accepting():
            return SubmitResult.CLOSED
        options: _NodeOptions = {}
        if item_key is not None:
            options["item_key"] = item_key
        if duration_ms is not None:
            options["duration_ms"] = duration_ms
        return self._reporter.node(
            node_type,
            text,
            timestamp=timestamp,
            node_id=node_id,
            status=status,
            attributes=attributes,
            **options,
        )

    def withdraw(self, node_id: str) -> SubmitResult:
        if self._reporter is None or not self._accepting():
            return SubmitResult.CLOSED
        return self._reporter.withdraw(node_id)
