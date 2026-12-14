"""「打开分身并启动任务」的单次选择。不修改托管、队列项或常规启动的会话设置。"""

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from app.execution_session import ExecutionSessionSpec
from app.models.config import ScriptEntry
from app.models.schema import TaskSelectionNode
from app.models.task import TaskMode
from app.plugin.base.script import ExecutionSessionCheckContext, ExecutionSessionReason
from app.plugin.errors import PluginPrecheckError

CHILD = ExecutionSessionSpec(kind="child_session")


@dataclass(frozen=True)
class Candidate:
    item_id: UUID
    script_id: UUID
    label: str
    reason: Literal["unsupported_config", "admin_required", "plugin_unavailable"] | None


async def preview(target: UUID) -> list[Candidate]:
    from app.core import Config
    from app.core.task_manager import script_config_name

    queue = Config.QueueConfig.get(target)
    items = (
        [
            (uid, UUID(str(row.Info.ScriptId)))
            for uid, row in queue.QueueItem.items()
            if row.Info.ScriptId != "-"
        ]
        if queue is not None
        else [(target, target)]
    )
    result = []
    for uid, sid in items:
        entry = Config.ScriptConfig.get(sid)
        if entry is None:
            raise ValueError(f"托管不存在：{sid}")
        reason = await query_task_reason(entry)
        result.append(Candidate(uid, sid, script_config_name(entry), reason))
    return result


async def launch(target: UUID, confirmed_main: set[tuple[UUID, UUID]]) -> UUID | None:
    from app.core import Config, TaskManager

    is_queue = Config.QueueConfig.get(target) is not None
    children: dict[int, TaskSelectionNode] = {}
    overrides: dict[UUID, tuple[UUID, ExecutionSessionSpec]] = {}
    # 重新检查，避免在弹窗等待期间更换的托管沿用旧的主桌面授权。
    for row in await preview(target):
        if row.reason and (row.item_id, row.script_id) not in confirmed_main:
            continue
        overrides[row.item_id] = (
            row.script_id,
            ExecutionSessionSpec() if row.reason else CHILD,
        )
        children[len(children)] = TaskSelectionNode(uid=str(row.item_id))
    # 选择树的空子集表示全选。全部跳过时不得提交空队列或执行电源动作。
    if not children:
        return None
    node = TaskSelectionNode(uid=str(target) if is_queue else "-", children=children)
    return await TaskManager.start(
        TaskMode.AUTO_PROXY, {0: node}, temporary_sessions=overrides
    )


async def query_task_reason(entry: object) -> ExecutionSessionReason | None:
    from app.core import Plugin
    from app.utils import IS_ELEVATED

    check = ExecutionSessionCheckContext(CHILD, IS_ELEVATED)
    reason: (
        Literal["unsupported_config", "admin_required", "plugin_unavailable"] | None
    ) = "unsupported_config"
    if isinstance(entry, ScriptEntry):
        try:
            with Plugin.execution_adapter(entry) as (decl, _):
                reason = await decl.execution_session_reason(entry, check)
        except PluginPrecheckError:
            reason = "plugin_unavailable"
    return reason
