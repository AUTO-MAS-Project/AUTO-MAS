"""旁听运行树：记下每个任务几点受理，每一块几点开跑、几点结束。

听的是现成的配置信号和任务结束信号，不参与受理、展开和执行。
「跑完后再跑」和「排着等」靠它报信才知道谁开跑了、谁跑完了。
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from app.config import FieldChangeEvent
from app.core import Config
from app.core.task_manager import _TaskManager
from app.core.timeline.lanes import DEFAULT_BACKGROUND_LANE, script_lane
from app.core.timeline.run_follow import RunFollow
from app.core.timeline.run_wait import RunWait
from app.models.task import TaskItem, TaskMode, TaskScriptItem, TaskUserItem
from app.utils import get_logger

if TYPE_CHECKING:
    from app.models.config import QueueConfig

logger = get_logger("运行旁听")

# 托管和账号写下这几种状态就算结束；专项也用这套中文状态。
_FINISHED = frozenset({"完成", "部分失败", "异常", "跳过", "已取消"})


@dataclass
class Span:
    started_at: datetime | None = None
    ended_at: datetime | None = None


@dataclass(frozen=True)
class Place:
    """这一块是队列里的哪一项、画在哪一行。"""

    lane: str
    queue_item_id: str | None = None


@dataclass
class FileRun:
    """队列运行前、运行后的脚本文件。"""

    path: Path
    role: Literal["before", "after"]
    span: Span = field(default_factory=Span)
    log: str = ""


@dataclass
class WatchedTask:
    accepted_at: datetime
    queue_id: str | None
    # 没有任务、只有脚本的队列，那个脚本就是要画的一块
    script_file: Path | None
    files: list[FileRun]
    # 键都是运行树里的节点
    places: dict[UUID, Place]
    # 排过队的，原定几点
    planned_at: datetime | None = None
    spans: dict[UUID, Span] = field(default_factory=dict)
    # 每个托管几点轮到
    turns: dict[UUID, datetime] = field(default_factory=dict)
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    # 跑着的时候隔一阵留个底的那个
    keeping: asyncio.Task[None] | None = None


def _queue_items(task: TaskItem, queue: QueueConfig | None) -> dict[UUID, str]:
    """运行树里的托管各是队列里的哪一项；树里不带项的编号，按先后对回去。"""
    if queue is None:
        return {}
    items = [
        (str(uid), str(item.Info.ScriptId))
        for uid, item in queue.QueueItem.items()
        if item.Info.ScriptId != "-"
    ]
    nodes = [(uid, script.info.script_id) for uid, script in task.scripts.items()]
    # 从中间往后跑的是最后几项；同一个托管排了两次时，按末尾对才不会认错
    tail = items[-len(nodes) :] if nodes else []
    if [script_id for _, script_id in tail] == [script_id for _, script_id in nodes]:
        items = tail
    found: dict[UUID, str] = {}
    rest = iter(items)
    for node, script_id in nodes:
        for item_id, item_script in rest:
            if item_script == script_id:
                found[node] = item_id
                break
    return found


class _RunWatch:
    def __init__(self) -> None:
        self._tasks: dict[UUID, WatchedTask] = {}
        self._writing: set[asyncio.Task[None]] = set()

    @property
    def tasks(self) -> Mapping[UUID, WatchedTask]:
        return self._tasks

    def begin(self, task: TaskItem) -> None:
        from app.core import TaskManager
        from app.core.timeline.run_records import RunRecords

        if task.mode != TaskMode.AUTO_PROXY:
            return
        run = TaskManager.task_handler.get(task.uid)
        queue = Config.QueueConfig.get(run.target_id or "") if run else None
        items = _queue_items(task, queue)
        if queue is not None:
            RunFollow.begin(str(queue.uid), task.info.trigger)
        places: dict[UUID, Place] = {}
        for uid, script in task.scripts.items():
            entry = Config.ScriptConfig.get(script.info.script_id)
            item_id = items.get(uid)
            row = queue.QueueItem[UUID(item_id)].Info.BackgroundRow if item_id else ""
            lane = entry and script_lane(
                entry, script.info.execution_session, background=row
            )
            places[uid] = Place(lane or "", item_id)
        now = datetime.now().astimezone()
        before, after = task.execution.script_before, task.execution.script_after
        files = [FileRun(before, "before", Span(now))] if before else []
        if after:
            files.append(FileRun(after, "after"))
        self._tasks[task.uid] = watched = WatchedTask(
            accepted_at=now,
            queue_id=str(queue.uid) if queue is not None else None,
            script_file=None if places else before or after,
            files=files if places else files[:1],
            places=places or {task.uid: Place(DEFAULT_BACKGROUND_LANE)},
            planned_at=RunWait.planned_at(task.uid),
        )
        watched.keeping = asyncio.create_task(RunRecords.keep(task, watched))

    def turn(self, task: TaskItem) -> None:
        """轮到下一个托管；轮到第一个，就是运行前的脚本跑完了。"""
        watched = self._tasks.get(task.uid)
        if watched is None or task.current.index not in watched.places:
            return
        now = datetime.now().astimezone()
        if not watched.turns:
            for file in watched.files:
                if file.role == "before":
                    file.span.ended_at = now
                    file.log = task._custom_script_log or ""
        watched.turns[task.current.index] = now

    def note(self, task: TaskItem, node: UUID, status: object) -> None:
        watched = self._tasks.get(task.uid)
        if watched is None:
            return
        span = watched.spans.setdefault(node, Span())
        now = datetime.now().astimezone()
        if status == "运行":
            span.started_at = span.started_at or now
            span.ended_at = None
        elif status in _FINISHED:
            span.ended_at = now
        watched.changed.set()

    def finish(self, task: TaskItem) -> None:
        from app.core.timeline.run_records import RunRecords

        if (watched := self._tasks.pop(task.uid, None)) is None:
            return
        watched.changed.set()
        if watched.queue_id is not None:
            RunFollow.finish(
                watched.queue_id, cancelled=task.info.status == "cancelled"
            )
        writing = asyncio.create_task(RunRecords.record(task, watched))
        self._writing.add(writing)
        writing.add_done_callback(self._writing.discard)

    async def settled(self) -> None:
        """等刚结束的几个任务写完记录。"""
        if self._writing:
            await asyncio.wait(self._writing)


RunWatch = _RunWatch()


@TaskItem.connect(phase="runtime")
@TaskScriptItem.connect(phase="runtime")
@TaskUserItem.connect(phase="runtime")
def _status_changed(sender: object, event: object) -> None:
    # 同步的接收者先跑，赶在运行树自己清掉脚本日志之前
    from app.execution_session.services import is_worker

    if (
        not isinstance(event, FieldChangeEvent)
        or not isinstance(root := event.node.root, TaskItem)
        or is_worker()
    ):
        return
    what = (event.group, event.field)
    try:
        if what == ("current", "index") and event.node is root:
            RunWatch.turn(root)
        elif what != ("info", "status"):
            return
        elif event.node is not root:
            RunWatch.note(root, event.node.uid, event.value)
        elif event.value == "running":
            RunWatch.begin(root)
    except Exception as error:
        logger.opt(exception=True).warning(f"没记下起止：{error}")


async def _task_ended(sender: object, *, task: TaskItem) -> None:
    """跑完关机的倒计时也听这个信号，这里出错不能挡住它。"""
    try:
        RunWatch.finish(task)
    except Exception as error:
        logger.opt(exception=True).warning(f"没记下结束：{error}")
    RunWait.task_ended()


_TaskManager.task_ended.connect(_task_ended)


__all__ = ["FileRun", "Place", "RunWatch", "Span", "WatchedTask"]
