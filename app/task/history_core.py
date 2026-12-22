"""账号资源失败记录与旧专项兼容入口。"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from app.core import History, Publisher
from app.core.ws import protocol
from app.models.schema import (
    HistoryStatus,
    HistoryWrite,
    WSTaskNoticeData,
)
from app.utils import get_logger

if TYPE_CHECKING:
    from app.models.task import ScriptItem, TaskItem, UserItem

logger = get_logger("任务历史")


async def record_resource_failure(
    script,
    user,
    *,
    stage: str,
    error: Exception,
    history: object | None = None,
) -> None:
    """仅为未进入账号执行的资源失败保存真实历史，不采集游戏附件。"""
    from app.execution_session.services import is_worker

    message = f"{stage}游戏资源准备失败，账号未开始执行：{error}"
    record = HistoryWrite(
        time=datetime.now(timezone.utc),
        username=user.info.name,
        script_name=script.info.name,
        status="error",
        message=message,
        logs=script.current.log + message + "\n",
    )
    try:
        session = history if history is not None else (History if is_worker() else None)
        if session is not None and not isinstance(session, TaskHistorySession):
            await session.save_user_history([record], script=script, user=user)
        else:
            await History.record(record)
    except Exception as failure:
        logger.warning(f"资源准备失败的历史保存失败：{failure}")


class TaskHistorySession:
    """旧专项过渡入口。新专项逐条调用 History.record。"""

    def __init__(self, task: TaskItem) -> None:
        self.task = task

    def begin_user_history_capture(
        self, script: ScriptItem, user: UserItem, *, failed: bool
    ) -> None:
        """已弃用。兼容旧专项调用，宿主不再自动采集附件。"""

    async def save_account_results(self, script: ScriptItem) -> None:
        """为使用标准账号终态的专项归档本轮结果，未开始的账号没有历史。"""
        states: dict[str, HistoryStatus] = {
            "完成": "success",
            "异常": "error",
            "已取消": "cancelled",
            "跳过": "skipped",
        }
        for user in script.users.values():
            status = states.get(user.info.status)
            if status is None:
                continue
            logs = [item.info for item in user.logs.values()]
            # 取消可发生在子任务写日志之后，必须保留最终取消状态。
            message = (
                logs[-1].status if logs and status != "cancelled" else user.info.status
            )
            await self.save_user_history(
                [
                    HistoryWrite(
                        time=logs[-1].start_time
                        if logs
                        else datetime.now().astimezone(),
                        username=user.info.name,
                        script_name=script.info.name,
                        status=status,
                        message=message,
                        logs="".join(line for log in logs for line in log.content)
                        or message,
                    )
                ],
                script=script,
                user=user,
            )

    async def save_user_history(
        self,
        records: Sequence[HistoryWrite],
        *,
        script: ScriptItem,
        user: UserItem,
        log_warning: Callable[[str], None] | None = None,
        collect_attachments: bool = True,
    ) -> None:
        """已弃用。只保存专项提供的记录和附件，逐条隔离异常。"""
        warn = log_warning or logger.warning
        for record in records:
            try:
                await History.record(record)
            except Exception as error:
                warn(f"保存历史失败：{error}")
                try:
                    await self._report_history_save_failure(
                        f"历史记录保存失败：{error}"
                    )
                except Exception:
                    logger.opt(exception=True).warning("发送历史保存失败提示时出现异常")

    async def _report_history_save_failure(self, message: str) -> None:
        await Publisher.send(
            id=self.task.task_id,
            type=protocol.TASK_NOTICE,
            data=WSTaskNoticeData(level="warning", message=message),
        )
