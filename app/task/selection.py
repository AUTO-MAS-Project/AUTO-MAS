"""队列本轮的宿主可知范围。此处不判断账号业务条件，也不获取资源。"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator
from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

if TYPE_CHECKING:
    from app.config import ConfigCollection
    from app.models.config import QueueConfig, ScriptConfigType


def current_schedule_day() -> str:
    return datetime.now().astimezone().strftime("%A")


def runs_on_day(days: Collection[str] | None, day: str) -> bool:
    return days is None or day in days


def resolve_saved_queue_users(
    saved: Iterable[UUID], available: Iterable[UUID]
) -> tuple[list[UUID], int]:
    """按托管账号顺序展开队列的显式名单；空交集不能回落为全选。"""
    wanted = set(saved)
    matches = [uid for uid in available if uid in wanted]
    return matches, len(wanted) - len(matches)


def effective_queue_entries(
    queue: QueueConfig,
    scripts: ConfigCollection[ScriptConfigType],
    day: str,
    *,
    only: Collection[UUID] | None = None,
) -> Iterator[tuple[UUID, ScriptConfigType]]:
    """临时预览与正式受理复核同一队列项范围；不展开、裁剪插件看到的配置。"""
    from app.models.script_access import script_users

    for uid, item in queue.QueueItem.items():
        if only is not None and uid not in only:
            continue
        sid = item.Info.ScriptId
        if sid == "-" or not runs_on_day(item.Schedule.Days, day):
            continue
        entry = scripts.get(sid)
        if entry is None:
            raise ValueError(f"托管不存在：{sid}")
        saved = item.Info.UserIds
        if saved is not None:
            matches, _ = resolve_saved_queue_users(saved, script_users(entry).keys())
            if not matches:
                continue
        yield uid, entry
