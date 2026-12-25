from app.config.task_fields import _TaskField
from app.models.config.plan import ScriptPlanEntry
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

# 仅开放将字段标记为输入的能力。结果写回和锁的裁决仍由宿主管理。
TASK_INPUT = _TaskField.INPUT

__all__ = [
    "ScriptPlanEntry",
    "TASK_INPUT",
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
