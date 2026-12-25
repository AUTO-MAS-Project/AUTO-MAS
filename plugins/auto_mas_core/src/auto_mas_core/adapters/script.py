from typing import Literal

from app.config.task_fields import TASK_INPUT
from app.models.config.plan import ScriptPlanEntry
from app.models.task import TaskItem
from app.plugin.base.script import (
    ExecutionSessionCheckContext,
    ExecutionSessionCheckReason,
    ExecutionSessionProbe,
    FirstAccountMode,
    ScriptAdapterPlugin,
    ScriptTypeDecl,
)
from app.task import (
    MODE_WORKERS,
    AutoProxyWorker,
    ModeWorker,
    ScriptConfigWorker,
    ScriptViewWorker,
    UserExpander,
)
from app.task.run_flow import (
    RunPoint,
    begin_attempt,
    game_update_result,
    observe_run,
    operation,
    point,
)
from app.task.user_expander import ScriptSkip


async def send_task_notice(
    task: TaskItem, *, level: Literal["info", "warning", "error"], message: str
) -> None:
    """向任务视图发送文本提示。消息类型和载荷由宿主固定。"""
    from app.core import Publisher
    from app.models.schema import WSTaskNoticeData

    await Publisher.send(
        id=task.task_id,
        type="task.notice",
        data=WSTaskNoticeData(level=level, message=message),
    )


__all__ = [
    "ScriptPlanEntry",
    "TASK_INPUT",
    "send_task_notice",
    "ExecutionSessionCheckContext",
    "ExecutionSessionCheckReason",
    "ExecutionSessionProbe",
    "FirstAccountMode",
    "MODE_WORKERS",
    "AutoProxyWorker",
    "ScriptViewWorker",
    "ModeWorker",
    "ScriptAdapterPlugin",
    "ScriptConfigWorker",
    "UserExpander",
    "ScriptSkip",
    "ScriptTypeDecl",
    "RunPoint",
    "begin_attempt",
    "game_update_result",
    "observe_run",
    "operation",
    "point",
]
