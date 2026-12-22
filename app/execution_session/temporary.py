"""预览和单次派发只使用本轮有效项；不修改托管或队列的常规会话设置。"""

import hashlib
import json
from collections.abc import Iterator
from dataclasses import dataclass
from uuid import UUID

from app.execution_session import ExecutionSessionSpec
from app.execution_session.admission import CHILD as CHILD
from app.execution_session.admission import query_task_reason
from app.models.config import QueueItem, ScriptConfigType, UserConfigType, UserEntry
from app.models.config.game_binding import AccountGameBinding, GameBinding
from app.models.config.shared import AccountNameFields
from app.models.schema import TaskSelectionNode
from app.models.script_access import script_users
from app.models.task import TaskMode
from app.plugin.base.script import ExecutionSessionReason
from app.task.selection import current_schedule_day, effective_queue_entries

type Structure = tuple[tuple[UUID, UUID, str], ...]


class TemporaryPlanChanged(ValueError):
    """当前计划与用户查看的不一致，不能沿用旧的选择和确认。"""


def _binding(entry: object) -> tuple[str, str] | None:
    binding = getattr(entry, "game", None)
    if isinstance(binding, (GameBinding, AccountGameBinding)):
        return str(binding.game_id), str(binding.device_id)
    return None


def _enabled(user: UserConfigType) -> bool:
    # 仅标识宿主启用开关的变化，不按它过滤账号；专项私有筛选仍在 L3。
    if isinstance(user, UserEntry) and not isinstance(user.Info, AccountNameFields):
        return user.info.enabled
    return user.Info.Status


def candidate_scope(
    item: QueueItem | None, entry: ScriptConfigType, selected_ids: list[UUID] | None
) -> str:
    """一次确认的宿主范围，不读取专项业务字段、凭据或设备状态。"""
    selected = set(selected_ids) if selected_ids is not None else None
    users = tuple(
        (str(uid), id(user), _enabled(user), _binding(user))
        for uid, user in script_users(entry).items()
        if selected is None or uid in selected
    )
    # 热重载可保留 UID 却换掉节点；进程内身份仅进入摘要，不输出地址。
    return _revision((id(item), id(entry), selected is None, _binding(entry), users))


def _revision(values: object) -> str:
    raw = json.dumps(values, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True)
class Candidate:
    item_id: UUID
    script_id: UUID
    label: str
    reason: ExecutionSessionReason | None
    scope: str


def plan_revision(
    target: UUID, session: ExecutionSessionSpec, rows: list[Candidate]
) -> str:
    """短期计划版本，不授予运行权限；只随有效项、目标或准入结果变化。"""
    return _revision(
        (
            str(target),
            session.ref,
            [(str(r.item_id), str(r.script_id), r.scope, r.reason) for r in rows],
        )
    )


def _candidates(target: UUID, day: str) -> Iterator[tuple[UUID, ScriptConfigType, str]]:
    """结构筛选无插件探测，预览与 L1 配置事务复用。"""
    from app.core import Config

    queue = Config.QueueConfig.get(target)
    if queue is None:
        entry = Config.ScriptConfig.get(target)
        if entry is None:
            raise ValueError(f"托管不存在：{target}")
        yield target, entry, candidate_scope(None, entry, None)
        return
    for uid, entry in effective_queue_entries(queue, Config.ScriptConfig, day):
        item = queue.QueueItem[uid]
        yield uid, entry, candidate_scope(item, entry, item.Info.UserIds)


async def preview(
    target: UUID, session: ExecutionSessionSpec = CHILD
) -> list[Candidate]:
    from app.core.task_manager import script_config_name

    # 先冻结结构再等待能力探测，避免迭代过程中队列被另一个请求修改。
    items = list(_candidates(target, current_schedule_day()))
    return [
        Candidate(
            uid,
            entry.uid,
            script_config_name(entry),
            await query_task_reason(entry, session),
            scope,
        )
        for uid, entry, scope in items
    ]


class PreparedTemporarySessions(dict[UUID, tuple[UUID, ExecutionSessionSpec]]):
    """仅伴随一次派发，L1 可在建树事务内同步复核范围，不重复探测整队。"""

    def __init__(
        self, target: UUID, session: ExecutionSessionSpec, structure: Structure
    ) -> None:
        super().__init__()
        self.target = target
        self.session = session
        self._structure = structure

    def validate(self, *, day: str) -> None:
        current = tuple(
            (uid, entry.uid, scope)
            for uid, entry, scope in _candidates(self.target, day)
        )
        if current != self._structure:
            raise TemporaryPlanChanged()


async def launch(
    target: UUID,
    confirmed_main: set[tuple[UUID, UUID]],
    *,
    session: ExecutionSessionSpec = CHILD,
    main_only: bool = False,
    expected_revision: str | None = None,
) -> UUID | None:
    from app.core import Config, TaskManager

    is_queue = Config.QueueConfig.get(target) is not None
    rows = await preview(target, session)
    revision = plan_revision(target, session, rows)
    if expected_revision is not None and expected_revision != revision:
        raise TemporaryPlanChanged()
    # 查不到插件并非“不支持分身”：不能据此向主桌面派发任何项目。
    if any(row.reason == "plugin_unavailable" for row in rows):
        return None
    # 本地多用户只接受整队运行在指定通道，不接受分身的主桌面确认语义。
    if session.kind == "local_user" and (
        main_only or confirmed_main or any(row.reason is not None for row in rows)
    ):
        return None
    children: dict[int, TaskSelectionNode] = {}
    overrides = PreparedTemporarySessions(
        target, session, tuple((r.item_id, r.script_id, r.scope) for r in rows)
    )
    for row in rows:
        if main_only and row.reason is None:
            continue
        if (
            row.reason is not None
            and (row.item_id, row.script_id) not in confirmed_main
        ):
            continue
        overrides[row.item_id] = (
            row.script_id,
            ExecutionSessionSpec() if row.reason else session,
        )
        children[len(children)] = TaskSelectionNode(uid=str(row.item_id))
    # 空子树是全选，绝不能提交过滤后的空集合。
    if not children:
        return None
    node = TaskSelectionNode(uid=str(target) if is_queue else "-", children=children)
    return await TaskManager.start(
        TaskMode.AUTO_PROXY, {0: node}, temporary_sessions=overrides
    )
