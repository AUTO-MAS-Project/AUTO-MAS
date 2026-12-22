"""「打开分身并启动任务」的单次选择。不修改托管、队列项或常规启动的会话设置。"""

from dataclasses import dataclass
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
    reason: ExecutionSessionReason | None


async def preview(
    target: UUID, session: ExecutionSessionSpec = CHILD
) -> list[Candidate]:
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
        reason = await query_task_reason(entry, session)
        result.append(Candidate(uid, sid, script_config_name(entry), reason))
    return result


async def launch(
    target: UUID,
    confirmed_main: set[tuple[UUID, UUID]],
    *,
    session: ExecutionSessionSpec = CHILD,
    main_only: bool = False,
) -> UUID | None:
    from app.core import Config, TaskManager

    is_queue = Config.QueueConfig.get(target) is not None
    children: dict[int, TaskSelectionNode] = {}
    overrides: dict[UUID, tuple[UUID, ExecutionSessionSpec]] = {}
    # 重新检查，避免在弹窗等待期间更换的托管沿用旧的主桌面授权。
    for row in await preview(target, session):
        # 仅主桌面派发没有连接分身：配置在确认后发生变化时，也不能启动分身任务。
        if main_only and not row.reason:
            continue
        if row.reason and (row.item_id, row.script_id) not in confirmed_main:
            continue
        overrides[row.item_id] = (
            row.script_id,
            ExecutionSessionSpec() if row.reason else session,
        )
        children[len(children)] = TaskSelectionNode(uid=str(row.item_id))
    # 选择树的空子集表示全选。全部跳过时不得提交空队列或执行电源动作。
    if not children:
        return None
    node = TaskSelectionNode(uid=str(target) if is_queue else "-", children=children)
    return await TaskManager.start(
        TaskMode.AUTO_PROXY, {0: node}, temporary_sessions=overrides
    )


async def query_task_reason(
    entry: object,
    session: ExecutionSessionSpec = CHILD,
) -> ExecutionSessionReason | None:
    """选择、受理和临时派发共用插件声明；能力查询不连接目标会话。"""
    from app.core import Plugin
    from app.task.user_expander import _automatic_task_config

    reason: ExecutionSessionReason | None = "unsupported_config"
    if isinstance(entry, ScriptEntry):
        try:
            with _automatic_task_config(entry, TaskMode.AUTO_PROXY, read_only=True):
                with Plugin.execution_adapter(entry) as (decl, _):
                    reason = await decl.execution_session_reason(
                        entry, ExecutionSessionCheckContext(session)
                    )
        except PluginPrecheckError:
            reason = "plugin_unavailable"
    return reason
