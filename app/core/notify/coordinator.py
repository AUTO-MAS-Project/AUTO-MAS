"""任务报告编排；外部发送、策略读取、任务注册和反馈均由宿主注入。"""

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from typing import Any

from app.core.background_tasks import BackgroundTaskHandle
from app.models.notification import NotifyPayload
from app.models.notification.channel import DispatchResult, NotifyTarget
from app.models.notification.report import (
    NotificationDispatcher,
    ReportRenderer,
    TaskNotificationState,
    TaskReportPolicy,
    TaskReportRequest,
)
from app.utils import get_logger

logger = get_logger("任务报告")

NOTIFICATION_SEND_ATTEMPTS = 2
NOTIFICATION_RETRY_DELAY_SECONDS = 1
# 快路径覆盖一次重试后仍失败的最早返回时间；更慢的通知继续由后台任务持有。
NOTIFICATION_FAST_PATH_WAIT_SECONDS = (
    NOTIFICATION_RETRY_DELAY_SECONDS * (NOTIFICATION_SEND_ATTEMPTS - 1) + 0.1
)


def schedule_notification_feedback[T](
    feedback: Callable[[], Awaitable[None]],
    *,
    spawn: Callable[
        [Callable[[], Coroutine[Any, Any, T]]], BackgroundTaskHandle[T] | None
    ],
    result: T,
    logger: Any,
    label: str,
) -> BackgroundTaskHandle[T] | None:
    """统一注册与隔离反馈；后台返回值和任务所有权沿用调用方契约。"""

    async def report() -> T:
        try:
            await feedback()
        except Exception as exc:
            logger.warning(f"{label}反馈失败: {type(exc).__name__}")
        return result

    try:
        return spawn(report)
    except Exception as exc:
        logger.warning(f"{label}反馈注册失败: {type(exc).__name__}")
        return None


@dataclass(frozen=True)
class TaskReportDependencies:
    dispatch: NotificationDispatcher
    renderer: ReportRenderer
    read_policy: Callable[[], TaskReportPolicy]
    prepare_targets: Callable[[], tuple[NotifyTarget, ...]]
    report_failure: Callable[[DispatchResult], Awaitable[None]]
    spawn: Callable[
        [Callable[[], Coroutine[Any, Any, None]]], BackgroundTaskHandle[None] | None
    ]


class TaskReportCoordinator:
    """只持有通知状态，协调报告合并与渠道去重。"""

    def __init__(
        self,
        *,
        state: TaskNotificationState,
        dependencies: TaskReportDependencies,
    ) -> None:
        self.state = state
        self.dependencies = dependencies
        self.lock = asyncio.Lock()
        self.targets: tuple[NotifyTarget, ...] | None = None
        self.report_sent = False
        self.wait_expired = False
        self.task_finished = False
        self.delivery_task: BackgroundTaskHandle[None] | None = None
        self.reports_pending = 0

    def should_send_result(
        self,
        *,
        policy: TaskReportPolicy,
        uncompleted_count: int,
    ) -> bool:
        return policy.result_time == "任何时刻" or (
            policy.result_time == "仅失败时" and uncompleted_count != 0
        )

    def finish(self) -> None:
        """没有脚本报告（如预检失败或手动停止）时保留结清出口。"""

        self.task_finished = True

    async def dispatch_report(
        self,
        request: TaskReportRequest,
        *,
        on_accepted: Callable[[], None] | None = None,
    ) -> DispatchResult:
        """使用入口固定的策略发送任务报告。"""

        async with self.lock:
            self.targets = request.targets
            if on_accepted is not None:
                on_accepted()
            try:
                return await self._dispatch_report_payload(
                    request=request, payload=request.payload
                )
            finally:
                self.report_sent = True

    async def _dispatch_report_payload(
        self,
        *,
        request: TaskReportRequest,
        payload: NotifyPayload,
    ) -> DispatchResult:
        result = await self.dependencies.dispatch(
            payload,
            request.targets,
        )
        if result.failed:
            schedule_notification_feedback(
                lambda: self.dependencies.report_failure(result),
                spawn=self.dependencies.spawn,
                result=None,
                logger=logger,
                label="任务通知",
            )
        return result
