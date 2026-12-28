"""起止记录：时间轴上每一块结束时记一条，跑过的画面、日志和预计时长都从这里取。

跑着的时候也留个底，编号和正式的一样，跑完就换掉；软件中途没了，留下的就是没跑完的那一次。
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from statistics import median
from typing import TYPE_CHECKING, Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, Field

from app.core import Config
from app.core.timeline.lanes import DEFAULT_BACKGROUND_LANE
from app.core.timeline.run_watch import RunWatch, Span, WatchedTask
from app.models.script_access import script_users
from app.utils import UTC4, get_logger

if TYPE_CHECKING:
    from app.models.task import TaskItem, TaskScriptItem

logger = get_logger("起止记录")

type RunStatus = Literal["done", "failed", "stopped", "skipped"]
# 一律按本机时区交出去，库里读回来的也在这里换
Moment = Annotated[datetime, AfterValidator(datetime.astimezone)]

_STATUSES: dict[str, RunStatus] = {
    "完成": "done",
    "已取消": "stopped",
    "跳过": "skipped",
}
_ESTIMATE_SAMPLES = 9
# 直接运行的，和 .vbs 这类交给系统打开的
_FILE_DONE = ("执行成功", "已请求通过系统默认程序打开")
_LOG_MAX_CHARS = 200_000
# 跑着的时候最多隔这么久留一次底，中途退出的结束时刻也就差这么多
_KEEP_SECONDS = 60
# 整块的日志存在这个键下，其余键是账号
_BLOCK = ""


class RunUserRecord(BaseModel):
    id: str = Field(description="账号 ID")
    name: str = Field(description="账号名")
    status: str = Field(description="账号状态，和运行树里的一样")
    startedAt: Moment | None = Field(default=None, description="开跑时刻")
    endedAt: Moment | None = Field(default=None, description="结束时刻")


class RunRecord(BaseModel):
    recordId: str = Field(
        description="记录 ID：托管是运行树里节点的 ID，脚本文件是任务 ID 后面加 /before 或 /after，"
        "只有脚本文件的队列就是任务 ID"
    )
    taskId: str = Field(description="任务 ID")
    queueId: str | None = Field(description="队列 ID，直接跑托管时为空")
    queueItemId: str | None = Field(
        description="队列项 ID，直接跑托管的、脚本文件的为空"
    )
    scriptId: str | None = Field(description="托管 ID，脚本文件为空")
    scriptName: str = Field(description="托管名或文件名")
    scriptFile: str | None = Field(description="脚本文件，托管为空")
    fileRole: Literal["before", "after"] | None = Field(
        default=None, description="脚本文件在队列的运行前还是运行后，托管为空"
    )
    lane: str = Field(description="在哪一行跑")
    trigger: str = Field(description="触发方式")
    users: list[RunUserRecord] = Field(description="这一次的账号")
    acceptedAt: Moment = Field(description="受理时刻")
    plannedAt: Moment | None = Field(
        default=None, description="原定几点，排过队的才有，比受理早"
    )
    dueAt: Moment | None = Field(description="轮到它的时刻，跳过的为空")
    startedAt: Moment | None = Field(description="开跑时刻，没跑起来为空")
    endedAt: Moment = Field(description="结束时刻")
    status: RunStatus = Field(description="结果")
    interrupted: bool = Field(
        default=False,
        description="没跑完软件就退出了；结束时刻是最后一次知道它还在跑的时刻",
    )


@dataclass(frozen=True)
class _Entry:
    record: RunRecord
    # 能算进预计时长的用时，折算成启用的账号全跑一遍；没跑成的为空
    minutes: float | None
    # 历史记录里没有的日志，自己存一份
    logs: dict[str, str]
    # 账号 → 历史记录编号
    history: dict[str, list[str]]

    @property
    def begin(self) -> datetime:
        return self.record.dueAt or self.record.startedAt or self.record.endedAt

    def row(self) -> tuple[object, ...]:
        record = self.record
        return (
            record.recordId,
            self.begin.timestamp(),
            record.endedAt.timestamp(),
            record.scriptId or record.scriptFile,
            self.minutes,
            record.model_dump_json(),
            json.dumps(self.logs, ensure_ascii=False),
            json.dumps(self.history),
        )


def _whole_run_factor(script: TaskScriptItem) -> float | None:
    """这一次的用时乘几倍，才相当于启用着的账号全跑一遍；有没跑成的就不算。"""
    from app.models.task import TaskMode
    from app.task.user_expander import can_run_task_user

    entry = Config.ScriptConfig.get(script.info.script_id)
    states = {user.info.user_id: user.info.status for user in script.users.values()}
    done = {uid for uid, status in states.items() if status == "完成"}
    if entry is None or not done or set(states.values()) - {"完成", "跳过"}:
        return None
    enabled = {
        str(uid)
        for uid, account in script_users(entry).items()
        if can_run_task_user(account, TaskMode.AUTO_PROXY)
    }
    return len(enabled | done) / len(done)


def _tail(text: str) -> str:
    return text[-_LOG_MAX_CHARS:]


class _RunRecords:
    def __init__(self) -> None:
        # 没写进库的，下次写的时候一起补
        self._unwritten: dict[str, _Entry] = {}
        self._pruned_on: date | None = None

    @property
    def database(self) -> Path:
        return Config.data_path / "timeline_runs.db"

    def _connect(self) -> sqlite3.Connection:
        self.database.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.database, timeout=1)
        try:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS runs ("
                "record_id TEXT PRIMARY KEY, begin_at REAL NOT NULL, end_at REAL NOT NULL,"
                " subject TEXT, minutes REAL,"
                " record TEXT NOT NULL, logs TEXT NOT NULL, history TEXT NOT NULL)"
            )
            connection.execute("CREATE INDEX IF NOT EXISTS runs_end ON runs(end_at)")
        except BaseException:
            connection.close()
            raise
        return connection

    # ---- 写

    async def record(self, task: TaskItem, watched: WatchedTask) -> None:
        """任务结束后给每一块记一条；记不下来只写日志。"""
        try:
            entries = await self._build(task, watched)
            if watched.keeping is not None:
                # 留的底写完了再登记正式的：别的任务也会来写，先写了就会被留的底盖掉
                await watched.keeping
            for entry in entries:
                self._unwritten[entry.record.recordId] = entry
            await self._flush()
            await self._prune_daily()
        except Exception as error:
            logger.opt(exception=True).warning(
                f"起止记录没写成：{task.info.name}：{error}"
            )

    async def keep(self, task: TaskItem, watched: WatchedTask) -> None:
        """跑完以前，有变化就留个底，没变化也隔一阵留一次。"""
        while task.uid in RunWatch.tasks:
            watched.changed.clear()
            try:
                await self._write(await self._build(task, watched, unfinished=True))
            except Exception as error:
                logger.warning(f"没给正在跑的留底：{task.info.name}：{error}")
            try:
                await asyncio.wait_for(watched.changed.wait(), _KEEP_SECONDS)
            except TimeoutError:
                pass

    async def _build(
        self, task: TaskItem, watched: WatchedTask, *, unfinished: bool = False
    ) -> list[_Entry]:
        """``unfinished`` 是还在跑就先写的，跑着的那几块当成中途退出。"""
        ended = datetime.now().astimezone()
        entries = self._file_entries(task, watched, ended, unfinished)
        if watched.script_file is not None:
            return entries
        for uid, script in task.scripts.items():
            due = watched.turns.get(uid, watched.accepted_at)
            span = watched.spans.get(uid, Span())
            place = watched.places[uid]
            # 停掉整个任务时，正在跑的写成「已取消」，没轮到的停在「等待」、不记
            status = _STATUSES.get(script.info.status, "failed")
            cut = script.info.status in ("等待", "运行")
            if cut:
                if span.started_at is None:
                    continue
                status = "failed" if unfinished else "stopped"
            until = span.ended_at or ended
            minutes = None
            if status == "done" and span.started_at:
                factor = _whole_run_factor(script)
                if factor is not None:
                    minutes = (until - span.started_at).total_seconds() / 60 * factor
            record = RunRecord(
                recordId=str(uid),
                taskId=task.task_id,
                queueId=watched.queue_id,
                queueItemId=place.queue_item_id,
                scriptId=script.info.script_id,
                scriptName=script.info.name,
                scriptFile=None,
                lane=place.lane,
                trigger=task.info.trigger.value,
                users=[
                    RunUserRecord(
                        id=user.info.user_id,
                        name=user.info.name,
                        status=user.info.status,
                        startedAt=(times := watched.spans.get(key, Span())).started_at,
                        endedAt=times.ended_at,
                    )
                    for key, user in script.users.items()
                ],
                acceptedAt=watched.accepted_at,
                plannedAt=watched.planned_at,
                dueAt=None if status == "skipped" else due,
                startedAt=span.started_at,
                endedAt=until,
                status=status,
                interrupted=cut and unfinished,
            )
            # 从真开跑算起：等着的时候，同一个托管的上一次可能还在写
            history = await self._history_ids(script, span.started_at or due, until)
            logs = {
                user.info.user_id: _tail(text)
                for user in script.users.values()
                if user.info.user_id not in history
                and (
                    text := "".join(
                        "".join(log.info.content) for log in user.logs.values()
                    )
                )
            }
            # 旧专项把游戏日志也抄进托管日志，历史里已经有了就不再存。
            if script.current.log and not history:
                logs[_BLOCK] = _tail(script.current.log)
            entries.append(_Entry(record, minutes, logs, history))
        return entries

    @staticmethod
    def _file_entries(
        task: TaskItem, watched: WatchedTask, ended: datetime, unfinished: bool
    ) -> list[_Entry]:
        """队列运行前、运行后的脚本文件各记一条。"""
        only = watched.script_file is not None
        stopped = task.info.status == "cancelled"
        entries = []
        for file in watched.files:
            started = file.span.started_at
            if file.role == "after" and not only:
                # 托管都结束了才轮到它，中途停掉的没跑
                if any(
                    s.info.status in ("等待", "运行", "已取消")
                    for s in task.scripts.values()
                ):
                    continue
                ends = [span.ended_at for span in watched.spans.values()]
                started = max(filter(None, ends), default=None)
            started = started or watched.accepted_at
            until = file.span.ended_at or ended
            log = file.log or task._custom_script_log or ""
            # 脚本的成败上游只写在输出最后一行，不影响任务状态
            last_line = log[log.rstrip().rfind("\n") + 1 :]
            succeeded = any(words in last_line for words in _FILE_DONE)
            status: RunStatus = "done" if succeeded else "failed"
            cut = file.span.ended_at is None
            if cut and (stopped or unfinished):
                status = "failed" if unfinished else "stopped"
            record = RunRecord(
                recordId=task.task_id if only else f"{task.task_id}/{file.role}",
                taskId=task.task_id,
                queueId=watched.queue_id,
                queueItemId=None,
                scriptId=None,
                scriptName=file.path.name,
                scriptFile=str(file.path),
                fileRole=file.role,
                lane=DEFAULT_BACKGROUND_LANE,
                trigger=task.info.trigger.value,
                users=[],
                acceptedAt=watched.accepted_at,
                plannedAt=watched.planned_at,
                dueAt=started,
                startedAt=started,
                endedAt=until,
                status=status,
                interrupted=cut and unfinished,
            )
            minutes = (until - started).total_seconds() / 60
            logs = {_BLOCK: _tail(log)} if log else {}
            entries.append(
                _Entry(record, minutes if status == "done" else None, logs, {})
            )
        return entries

    async def _history_ids(
        self, script: TaskScriptItem, start: datetime, end: datetime
    ) -> dict[str, list[str]]:
        """找出这一块写进历史记录的那几条。

        专项直接写历史，不经过这里。历史里只有名字，按托管名、账号名和这一块的起止时间找；
        同名的托管同时在跑、账号也同名时会认混。
        """
        if not script.users:
            return {}
        from app.core import History
        from app.core.history import HistoryStorageError

        try:
            days = await History.search(
                # 历史的日期按 MAS 的一天算，和这里差几个小时；前后多拿一天，再按时刻筛
                start_date=start.date() - timedelta(days=1),
                end_date=end.date() + timedelta(days=1),
                mode="DAILY",
            )
        except HistoryStorageError as error:
            logger.warning(f"没查到这一次的历史记录：{error}")
            return {}
        found = [
            record
            for users in days.values()
            for bucket in users.values()
            for record in bucket.index
            if record.script_name == script.info.name and start <= record.time <= end
        ]
        by_name: defaultdict[str, list[str]] = defaultdict(list)
        for record in sorted(found, key=lambda one: one.time):
            by_name[record.username].append(str(record.id))
        return {
            user.info.user_id: by_name[user.info.name]
            for user in script.users.values()
            if user.info.name in by_name
        }

    async def _flush(self) -> None:
        entries = list(self._unwritten.values())
        await self._write(entries)
        for entry in entries:
            self._unwritten.pop(entry.record.recordId, None)

    async def _write(self, entries: list[_Entry]) -> None:
        if not entries:
            return

        def write() -> None:
            with closing(self._connect()) as connection, connection:
                connection.executemany(
                    "INSERT OR REPLACE INTO runs VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    [entry.row() for entry in entries],
                )

        await asyncio.to_thread(write)

    async def _try_flush(self) -> None:
        try:
            await self._flush()
        except (sqlite3.Error, OSError) as error:
            logger.warning(f"起止记录补写失败，留到下次：{error}")

    # ---- 读

    async def query(self, *, start: datetime, end: datetime) -> list[RunRecord]:
        """和这段时间有重叠的记录，按先后排列；任务还没跑完的，里面跑完的几块也不算。"""
        await RunWatch.settled()
        running = set(RunWatch.tasks)
        await self._try_flush()

        def read() -> list[RunRecord]:
            with closing(self._connect()) as connection:
                rows = connection.execute(
                    "SELECT record FROM runs WHERE end_at >= ? AND begin_at <= ?",
                    (start.timestamp(), end.timestamp()),
                ).fetchall()
            return [RunRecord.model_validate_json(row[0]) for row in rows]

        kept = await asyncio.to_thread(read)
        # 读的时候刚跑完的、刚开跑的，库里可能还是留的底
        running |= set(RunWatch.tasks)
        records = {
            record.recordId: record
            for record in kept
            if UUID(record.taskId) not in running
        }
        records |= {
            entry.record.recordId: entry.record
            for entry in self._unwritten.values()
            if entry.record.endedAt >= start and entry.begin <= end
        }
        return sorted(
            records.values(), key=lambda record: record.startedAt or record.endedAt
        )

    async def log(self, record_id: str, user_id: str | None = None) -> str:
        """那一次的日志；不给账号就是整块的，找不到为空。"""
        await self._try_flush()

        def read() -> tuple[dict[str, str], dict[str, list[str]]]:
            with closing(self._connect()) as connection:
                row = connection.execute(
                    "SELECT logs, history FROM runs WHERE record_id=?", (record_id,)
                ).fetchone()
            return (json.loads(row[0]), json.loads(row[1])) if row else ({}, {})

        entry = self._unwritten.get(record_id)
        logs, history = (
            (entry.logs, entry.history)
            if entry is not None
            else await asyncio.to_thread(read)
        )
        parts = [
            await self._history_text(history[uid])
            if uid in history
            else logs.get(uid, "")
            for uid in (
                dict.fromkeys([_BLOCK, *history, *logs])
                if user_id is None
                else [user_id]
            )
        ]
        # 账号名下没有日志的（整个托管跳过、还没派发就失败、没轮到它），给整块的日志。
        return "\n".join(filter(None, parts)) or logs.get(_BLOCK, "")

    @staticmethod
    async def _history_text(record_ids: list[str]) -> str:
        from app.core import History
        from app.core.history import HistoryNotFoundError

        texts: list[str] = []
        for record_id in record_ids:
            try:
                detail = await History.get_detail(record_id=UUID(record_id))
            except HistoryNotFoundError:
                continue
            texts.append(detail.log_content or "")
        return "\n".join(filter(None, texts))

    async def estimated_minutes(self) -> dict[str, int]:
        """每个托管近 9 次的用时中位数（整分钟，最少 1），不含开跑以前的排队。

        有账号没跑成的那次不算；只跑了几个账号的，折算成启用的全跑一遍。
        键是托管 ID；脚本文件的键是路径。
        """

        def read() -> list[tuple[str, float]]:
            with closing(self._connect()) as connection:
                return connection.execute(
                    "SELECT subject, minutes FROM ("
                    "SELECT subject, minutes, ROW_NUMBER() OVER"
                    " (PARTITION BY subject ORDER BY end_at DESC) AS nth"
                    " FROM runs WHERE minutes IS NOT NULL) WHERE nth <= ?",
                    (_ESTIMATE_SAMPLES,),
                ).fetchall()

        samples: defaultdict[str, list[float]] = defaultdict(list)
        try:
            rows = await asyncio.to_thread(read)
        except (sqlite3.Error, OSError) as error:
            # 没有预计时长照样能排，页面不能因此打不开。
            logger.warning(f"预计时长读取失败：{error}")
            return {}
        for subject, minutes in rows:
            samples[subject].append(minutes)
        return {
            subject: max(1, round(median(values)))
            for subject, values in samples.items()
        }

    # ---- 清理

    async def _prune_daily(self) -> None:
        today = datetime.now(tz=UTC4).date()
        if self._pruned_on != today:
            self._pruned_on = today
            await self.prune(
                today=today,
                retention_days=Config.setting.Function.HistoryRetentionTime,
            )

    async def prune(self, *, today: date, retention_days: int) -> None:
        """跟着历史记录的保留天数清理，0 = 一直留着；参数和 ``History.prune`` 一样。"""
        if retention_days == 0:
            return
        cutoff = datetime.combine(
            today - timedelta(days=retention_days), time.min, tzinfo=UTC4
        )

        def delete() -> None:
            with closing(self._connect()) as connection, connection:
                connection.execute(
                    "DELETE FROM runs WHERE end_at < ?", (cutoff.timestamp(),)
                )

        await asyncio.to_thread(delete)


RunRecords = _RunRecords()


__all__ = ["RunRecord", "RunRecords", "RunUserRecord"]
