#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2024-2025 DLmaster361
#   Copyright © 2025-2026 AUTO-MAS Team

#   This file is part of AUTO-MAS.

#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as published
#   by the Free Software Foundation, either version 3 of the License,
#   or (at your option) any later version.

#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty
#   of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See
#   the GNU Affero General Public License for more details.

#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.

#   Contact: DLmaster_361@163.com


"""调度时间轴二期：记录每次运行与每个托管、账号的实际起止时间。

只读运行树、不改执行流程：定时器每秒采样一次正在运行的任务，看到托管或账号
进入「运行」就开区间，离开「运行」或任务结束就收尾。区间存在独立的
``data/run_spans.db``，历史库 ``records`` 的结构与版本不变，按历史保留天数一起清理。

同一个库还记两样东西，用来解释「计划了但没跑」：

- ``missed_occurrences``：定时器放弃的触发（错过补跑窗口、桌面分身未连接、派发出错），
  以及醒来后并入后一班一起派发的定时（merged，时间轴据此拿后一班的运行顶替）；
- ``uptime``：后端在线的时段（每分钟更新一次），不在线时段里的计划就是「AUTO-MAS 未运行」；
- ``plan_snapshots``：定时配置每次变化时的样子。时间轴按现在的配置展开过去的计划，
  只有当时生效的配置里也有这一班，没跑才算数，新加的定时不会被算成以前漏跑。
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import Callable, Iterable, Mapping
from contextlib import closing
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

SpanLevel = Literal["task", "script", "user"]

_USER_OUTCOME = {
    "完成": "success",
    "部分失败": "partial",
    "异常": "failed",
    "跳过": "skipped",
}
_TASK_OUTCOME = {"success": "success", "error": "failed", "cancelled": "cancelled"}
_OPEN_STATUSES = ("运行",)
_WAITING_STATUSES = ("等待", "运行")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS run_spans (
    span_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    level TEXT NOT NULL,
    parent_id TEXT,
    queue_id TEXT,
    trigger TEXT NOT NULL,
    planned_at TEXT,
    planned_wall TEXT,
    script_id TEXT,
    script_name TEXT,
    user_id TEXT,
    user_name TEXT,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    status TEXT NOT NULL,
    raw_status TEXT
);
CREATE INDEX IF NOT EXISTS run_spans_started ON run_spans(started_at);
CREATE INDEX IF NOT EXISTS run_spans_task ON run_spans(task_id);
CREATE TABLE IF NOT EXISTS missed_occurrences (
    queue_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    planned_at TEXT NOT NULL,
    planned_wall TEXT,
    slot TEXT NOT NULL,
    cause TEXT NOT NULL,
    detail TEXT,
    logged_at TEXT NOT NULL,
    PRIMARY KEY (queue_id, reason, slot)
);
CREATE TABLE IF NOT EXISTS uptime (
    started_at TEXT PRIMARY KEY,
    last_seen TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS plan_snapshots (
    taken_at TEXT PRIMARY KEY,
    timed TEXT NOT NULL
);
"""


def _columns(connection: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}


def _ensure_schema(connection: sqlite3.Connection) -> None:
    """建表；旧库补上墙钟标识列。

    定时班次按墙钟标识对账（见 schedule_plan.wall_key）。旧库的运行区间按计划时刻自带的
    偏移还原墙钟；没触发记录的主键原来含计划时刻，跳钟时会把两班撞成一条，按 slot 重建。
    """
    connection.executescript(_SCHEMA)
    if "planned_wall" not in _columns(connection, "run_spans"):
        connection.execute("ALTER TABLE run_spans ADD COLUMN planned_wall TEXT")
        rows = connection.execute(
            "SELECT span_id, planned_at FROM run_spans"
            " WHERE trigger='timed' AND planned_at IS NOT NULL"
        ).fetchall()
        connection.executemany(
            "UPDATE run_spans SET planned_wall=? WHERE span_id=?",
            [(_local_wall(datetime.fromisoformat(row[1])), row[0]) for row in rows],
        )
    if "slot" not in _columns(connection, "missed_occurrences"):
        connection.execute(
            "ALTER TABLE missed_occurrences RENAME TO missed_occurrences_old"
        )
        connection.executescript(_SCHEMA)
        rows = connection.execute(
            "SELECT queue_id, reason, planned_at, cause, detail, logged_at"
            " FROM missed_occurrences_old"
        ).fetchall()
        migrated = []
        for queue_id, reason, planned_at, cause, detail, logged_at in rows:
            wall = (
                _local_wall(datetime.fromisoformat(planned_at))
                if reason == "timed"
                else None
            )
            migrated.append(
                (queue_id, reason, planned_at, wall, wall or planned_at)
                + (cause, detail, logged_at)
            )
        connection.executemany(
            "INSERT OR IGNORE INTO missed_occurrences"
            " (queue_id, reason, planned_at, planned_wall, slot, cause, detail, logged_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            migrated,
        )
        connection.execute("DROP TABLE missed_occurrences_old")
    connection.commit()


def _local_wall(planned_at: datetime) -> str:
    """带偏移的计划时刻按它自己的偏移还原成墙钟标识。"""
    return planned_at.replace(tzinfo=None).isoformat(timespec="seconds")


# blocked 由旧版定时器在桌面分身断联时写入；断联处理移出定时器后不再产生，保留以读旧记录。
MissCause = Literal["late", "blocked", "error", "merged"]
UPTIME_INTERVAL = timedelta(minutes=1)
# SQL 粗筛的放宽量：大于任何两个 UTC 偏移之差。
_SQL_SLACK = timedelta(days=1)

_COLUMNS = (
    "span_id",
    "task_id",
    "level",
    "parent_id",
    "queue_id",
    "trigger",
    "planned_at",
    "planned_wall",
    "script_id",
    "script_name",
    "user_id",
    "user_name",
    "started_at",
    "ended_at",
    "status",
    "raw_status",
)


@dataclass
class RunSpan:
    span_id: str
    task_id: str
    level: SpanLevel
    trigger: str
    started_at: datetime
    status: str
    parent_id: str | None = None
    queue_id: str | None = None
    planned_at: datetime | None = None
    # 定时班次的墙钟标识（schedule_plan.wall_key）；对账用它，planned_at 只排位置。
    planned_wall: str | None = None
    script_id: str | None = None
    script_name: str | None = None
    user_id: str | None = None
    user_name: str | None = None
    ended_at: datetime | None = None
    raw_status: str | None = None

    def to_row(self) -> tuple[Any, ...]:
        values = {
            **self.__dict__,
            "started_at": self.started_at.isoformat(),
            "ended_at": self.ended_at.isoformat() if self.ended_at else None,
            "planned_at": self.planned_at.isoformat() if self.planned_at else None,
        }
        return tuple(values[name] for name in _COLUMNS)

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> RunSpan:
        data = dict(row)
        for name in ("started_at", "ended_at", "planned_at"):
            if data[name]:
                data[name] = datetime.fromisoformat(data[name])
        return cls(**data)


@dataclass
class MissedOccurrence:
    """一次计划了但没有派发的触发。"""

    queue_id: str
    reason: str
    planned_at: datetime
    cause: str
    logged_at: datetime
    detail: str | None = None
    # 定时班次的墙钟标识；循环为 None。
    planned_wall: str | None = None

    @property
    def slot(self) -> str:
        """同一次触发的去重键：定时按墙钟标识，循环按计划时刻。"""
        return self.planned_wall or self.planned_at.isoformat()


@dataclass
class _TaskTrack:
    task: Any
    span: RunSpan
    open_spans: dict[str, RunSpan] = field(default_factory=dict)
    seen: set[str] = field(default_factory=set)


def _status(node: Any) -> str:
    info = getattr(node, "info", None)
    return str(getattr(info, "status", "") or "")


def _values(collection: Any) -> Iterable[Any]:
    return list(collection.values()) if collection is not None else []


class RunSpanRecorder:
    """采样运行树并把区间写进独立数据库；所有数据库操作在线程中进行。"""

    def __init__(
        self,
        database: Path,
        *,
        queues: Callable[[], Mapping[Any, Any]] | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.database = database
        self._queues = queues
        self._now = now or (lambda: datetime.now().astimezone())
        self._tracks: dict[str, _TaskTrack] = {}
        # 定时器派发时选中的班次（任务 ID → (计划时刻, 墙钟标识)），开始记录该任务时取用
        self._planned: dict[str, tuple[datetime, str]] = {}
        # 写库失败后留待下一轮重写的区间（区间 ID → 最新状态）
        self._unwritten: dict[str, RunSpan] = {}
        self._initialized = False
        self._lock = asyncio.Lock()
        self._session_start: datetime | None = None
        self._last_beat: datetime | None = None
        # 最近一次写进库的定时配置（JSON）；本进程第一次采样时总会写一份
        self._plan_written: str | None = None

    # ---- 数据库 ----

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database, timeout=5)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize_sync(self, now: datetime) -> None:
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection:
            _ensure_schema(connection)
            # 上次进程没收尾的区间：标成中断，结束时间取那次进程最后一次心跳（没有就取开始时刻），
            # 不再显示为运行中，也不会因为没有结束时间而落进之后每一次查询。
            beats = [
                datetime.fromisoformat(row["last_seen"])
                for row in connection.execute("SELECT last_seen FROM uptime")
            ]
            open_rows = connection.execute(
                "SELECT span_id, started_at FROM run_spans WHERE ended_at IS NULL"
            ).fetchall()
            for row in open_rows:
                started = datetime.fromisoformat(row["started_at"])
                ended = max(
                    (beat for beat in beats if beat >= started), default=started
                )
                connection.execute(
                    "UPDATE run_spans SET ended_at=?,"
                    " status=CASE WHEN status='running' THEN 'interrupted' ELSE status END"
                    " WHERE span_id=?",
                    (ended.isoformat(), row["span_id"]),
                )
            connection.commit()

    async def initialize(self) -> None:
        if self._initialized:
            return
        await asyncio.to_thread(self._initialize_sync, self._now())
        self._initialized = True

    def _write_sync(self, spans: list[RunSpan]) -> None:
        placeholders = ",".join("?" for _ in _COLUMNS)
        with closing(self._connect()) as connection:
            connection.executemany(
                f"INSERT OR REPLACE INTO run_spans ({','.join(_COLUMNS)}) VALUES ({placeholders})",
                [span.to_row() for span in spans],
            )
            connection.commit()

    async def _write(self, spans: list[RunSpan]) -> None:
        if spans:
            await asyncio.to_thread(self._write_sync, spans)

    def note_planned(self, task_id: Any, wall: datetime, planned_at: datetime) -> None:
        """定时器受理一次定时派发后调用，告诉记录器这个任务对应哪一班计划。

        ``wall`` 是班次的本地墙钟，``planned_at`` 是它对应的真实时刻
        （schedule_plan.dispatched_instant）。一次派发收下几班时传最晚的那班；
        其余由定时器记为并入。
        """
        from .schedule_plan import wall_key

        self._planned[str(task_id)] = (
            planned_at if planned_at.tzinfo else planned_at.astimezone(),
            wall_key(wall),
        )

    # ---- 采样 ----

    def _queue_for(self, target_id: str | None) -> tuple[str | None, Any]:
        if not target_id or self._queues is None:
            return None, None
        for uid, queue in self._queues().items():
            if str(uid) == str(target_id):
                return str(uid), queue
        return None, None

    def _start_task(self, task_id: str, run: Any, now: datetime) -> _TaskTrack:
        task = run.task_info
        trigger = getattr(task.info.trigger, "value", str(task.info.trigger))
        queue_id, queue = self._queue_for(getattr(run, "target_id", None))
        # 只认定时器交来的计划时刻，不按开始时间倒推，免得配错相邻的计划
        planned_at, planned_wall = (
            self._planned.pop(task_id, (None, None))
            if trigger == "timed"
            else (None, None)
        )
        span = RunSpan(
            span_id=task_id,
            task_id=task_id,
            level="task",
            trigger=trigger,
            queue_id=queue_id,
            planned_at=planned_at,
            planned_wall=planned_wall,
            started_at=now,
            status="running",
        )
        return _TaskTrack(task=task, span=span)

    def _observe(self, track: _TaskTrack, now: datetime) -> list[RunSpan]:
        """对照当前状态开、关托管与账号区间，返回需要写入的区间。"""
        changed: list[RunSpan] = []
        task = track.task
        for script in _values(getattr(task, "scripts", None)):
            script_key = str(script.uid)
            script_status = _status(script)
            for user in _values(getattr(script, "users", None)):
                key = str(user.uid)
                status = _status(user)
                opened = track.open_spans.get(key)
                if (
                    opened is None
                    and status in _OPEN_STATUSES
                    and key not in track.seen
                ):
                    opened = RunSpan(
                        span_id=key,
                        task_id=track.span.task_id,
                        level="user",
                        parent_id=script_key,
                        trigger=track.span.trigger,
                        queue_id=track.span.queue_id,
                        script_id=str(script.info.script_id) or None,
                        script_name=script.info.name or None,
                        user_id=str(user.info.user_id) or None,
                        user_name=user.info.name or None,
                        started_at=now,
                        status="running",
                    )
                    track.open_spans[key] = opened
                    track.seen.add(key)
                    changed.append(opened)
                    self._ensure_script(track, script, now, changed)
                elif opened is not None and status not in _OPEN_STATUSES:
                    self._close(opened, now, _USER_OUTCOME.get(status, "other"), status)
                    del track.open_spans[key]
                    changed.append(opened)
            if script_status in _OPEN_STATUSES:
                self._ensure_script(track, script, now, changed)
            elif (
                script_key in track.open_spans
                and script_status not in _WAITING_STATUSES
            ):
                span = track.open_spans.pop(script_key)
                self._close(span, now, self._script_outcome(script), script_status)
                changed.append(span)
        return changed

    def _ensure_script(
        self, track: _TaskTrack, script: Any, now: datetime, changed: list[RunSpan]
    ) -> None:
        key = str(script.uid)
        if key in track.open_spans or key in track.seen:
            return
        span = RunSpan(
            span_id=key,
            task_id=track.span.task_id,
            level="script",
            parent_id=track.span.task_id,
            trigger=track.span.trigger,
            queue_id=track.span.queue_id,
            script_id=str(script.info.script_id) or None,
            script_name=script.info.name or None,
            started_at=now,
            status="running",
        )
        track.open_spans[key] = span
        track.seen.add(key)
        changed.append(span)

    @staticmethod
    def _script_outcome(script: Any) -> str:
        if _status(script) == "异常":
            return "failed"
        statuses = [
            _status(user)
            for user in _values(getattr(script, "users", None))
            if _status(user) != "跳过"
        ]
        if not statuses:
            return "skipped"
        if any(status == "异常" for status in statuses):
            return "failed"
        if all(status in ("完成", "部分失败") for status in statuses):
            return "partial" if "部分失败" in statuses else "success"
        return "other"

    @staticmethod
    def _close(span: RunSpan, now: datetime, status: str, raw: str | None) -> None:
        span.ended_at = now
        span.status = status
        span.raw_status = raw

    def _finish(self, track: _TaskTrack, now: datetime) -> list[RunSpan]:
        changed = self._observe(track, now)
        task = track.task
        cancelled = _status(task) == "cancelled"
        for key, span in list(track.open_spans.items()):
            if span.level == "script":
                script = next(
                    (s for s in _values(task.scripts) if str(s.uid) == key), None
                )
                outcome = (
                    self._script_outcome(script) if script is not None else "other"
                )
            else:
                outcome = "cancelled" if cancelled else "other"
            self._close(span, now, "cancelled" if cancelled else outcome, None)
            changed.append(span)
        track.open_spans.clear()
        self._close(
            track.span, now, _TASK_OUTCOME.get(_status(task), "other"), _status(task)
        )
        changed.append(track.span)
        return changed

    async def sample(self, running: Mapping[Any, Any]) -> None:
        """传入当前运行登记（任务 ID → 执行器）；维护任务不记录。"""
        async with self._lock:
            await self.initialize()
            now = self._now()
            changed: list[RunSpan] = []
            current: set[str] = set()
            # 单个任务的结构读不出来时跳过它，不连累其他任务的记录和在线心跳；
            # 第一个错误在本轮写完后抛给定时器记日志。
            failure: Exception | None = None
            for uid, run in list(running.items()):
                if getattr(run, "maintenance", False):
                    continue
                task_id = str(uid)
                current.add(task_id)
                try:
                    track = self._tracks.get(task_id)
                    if track is None:
                        track = self._start_task(task_id, run, now)
                        self._tracks[task_id] = track
                        changed.append(track.span)
                    changed.extend(self._observe(track, now))
                except Exception as error:
                    failure = failure or error
            # 派发后还没被采样就已结束的任务不会再出现，丢掉它的计划时刻
            for task_id in [key for key in self._planned if key not in current]:
                del self._planned[task_id]
            for task_id in [key for key in self._tracks if key not in current]:
                track = self._tracks.pop(task_id)
                try:
                    changed.extend(self._finish(track, now))
                except Exception as error:
                    failure = failure or error
            plan: str | None = None
            try:
                plan = self._plan_changed()
            except Exception as error:
                failure = failure or error
            # 同一区间一轮内可能先开后关，只写最终状态。上一轮没写进去的（如库被锁）
            # 一起再写：结束的任务已经移出 _tracks，这是它的结束记录唯一的一份。
            pending = {**self._unwritten}
            pending.update((span.span_id, span) for span in changed)
            try:
                try:
                    await self._write(list(pending.values()))
                except BaseException:
                    self._unwritten = pending
                    raise
                self._unwritten = {}
                if plan is not None:
                    # 写不进去时 _plan_written 不变，下一轮再写
                    await asyncio.to_thread(self._plan_sync, now, plan)
                    self._plan_written = plan
            finally:
                await self._beat(now)
            if failure is not None:
                raise failure

    def _plan_changed(self) -> str | None:
        """定时配置和上次写进库的不同时返回新的 JSON，否则返回 None。

        一个队列都没有时不记：启动时记录器可能先于队列配置读完开始采样，这时记下的
        空配置会把这几秒里到点的定时误判成当时没排；没有队列本来也没有任何计划。
        """
        if self._queues is None:
            return None
        from app.core.schedule_plan import timed_config

        queues = dict(self._queues().items())
        if not queues:
            return None
        plan = json.dumps(timed_config(queues), ensure_ascii=False, sort_keys=True)
        return None if plan == self._plan_written else plan

    def _plan_sync(self, now: datetime, plan: str) -> None:
        with closing(self._connect()) as connection:
            connection.execute(
                "INSERT OR REPLACE INTO plan_snapshots (taken_at, timed) VALUES (?, ?)",
                (now.isoformat(), plan),
            )
            connection.commit()

    async def _beat(self, now: datetime) -> None:
        """在线时段：本进程第一次采样开一段，之后每分钟把末端推到现在。"""
        if self._session_start is None:
            self._session_start = now
        elif self._last_beat is not None and now - self._last_beat < UPTIME_INTERVAL:
            return
        self._last_beat = now
        await asyncio.to_thread(self._beat_sync, self._session_start, now)

    def _beat_sync(self, started: datetime, now: datetime) -> None:
        with closing(self._connect()) as connection:
            connection.execute(
                "INSERT OR REPLACE INTO uptime (started_at, last_seen) VALUES (?, ?)",
                (started.isoformat(), now.isoformat()),
            )
            connection.commit()

    # ---- 没派发的触发 ----

    def _missed_sync(self, items: list[MissedOccurrence]) -> None:
        # 同一次触发只留第一次的缘由；但被挡住、出错的定时之后又并入后一班派发出去时，
        # 改记为 merged：它最终跑了，时间轴要拿后一班的运行顶替它。
        with closing(self._connect()) as connection:
            connection.executemany(
                "INSERT INTO missed_occurrences"
                " (queue_id, reason, planned_at, planned_wall, slot, cause, detail,"
                " logged_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT (queue_id, reason, slot) DO UPDATE SET"
                " cause=excluded.cause, detail=excluded.detail, logged_at=excluded.logged_at"
                " WHERE excluded.cause='merged'",
                [
                    (
                        item.queue_id,
                        item.reason,
                        item.planned_at.isoformat(),
                        item.planned_wall,
                        item.slot,
                        item.cause,
                        item.detail,
                        item.logged_at.isoformat(),
                    )
                    for item in items
                ],
            )
            connection.commit()

    async def record_missed(
        self, items: Iterable[tuple[str, str, datetime, str]]
    ) -> None:
        """记下没派发的触发：(队列, 原因, 计划时刻, 缘由)；同一次触发只记第一次，merged 除外。

        定时的计划时刻是定时器展开的本地墙钟（不带偏移），按墙钟标识去重、按
        schedule_plan.wall_instant 排位置；循环的计划时刻带偏移，原样记下。
        """
        from .schedule_plan import wall_instant, wall_key

        now = self._now()
        batch = []
        for queue_id, reason, planned, cause in items:
            wall = None
            if reason == "timed":
                wall = wall_key(
                    planned if planned.tzinfo is None else planned.astimezone()
                )
                planned = planned if planned.tzinfo else wall_instant(planned)
            batch.append(
                MissedOccurrence(
                    queue_id=str(queue_id),
                    reason=reason,
                    planned_at=planned if planned.tzinfo else planned.astimezone(),
                    planned_wall=wall,
                    cause=cause,
                    logged_at=now,
                )
            )
        if not batch:
            return
        async with self._lock:
            await self.initialize()
            await asyncio.to_thread(self._missed_sync, batch)

    # ---- 查询与清理 ----

    def _plans_sync(self) -> list[tuple[datetime, dict[str, list[list]]]]:
        if not self.database.exists():
            return []
        with closing(self._connect()) as connection:
            _ensure_schema(connection)
            rows = connection.execute(
                "SELECT taken_at, timed FROM plan_snapshots"
            ).fetchall()
        return sorted(
            ((datetime.fromisoformat(row[0]), json.loads(row[1])) for row in rows),
            key=lambda item: item[0],
        )

    async def plan_snapshots(
        self, start: datetime, end: datetime
    ) -> list[tuple[datetime, dict[str, list[list]]]]:
        """区间内生效过的定时配置：区间开始时生效的那份，加上区间内的每次变化，按时间排序。"""
        plans = await asyncio.to_thread(self._plans_sync)
        before = [item for item in plans if item[0] <= start][-1:]
        return before + [item for item in plans if start < item[0] <= end]

    def _query_sync(self, start: datetime, end: datetime) -> list[RunSpan]:
        if not self.database.exists():
            return []
        with closing(self._connect()) as connection:
            _ensure_schema(connection)
            # 库里是带偏移的本地 ISO 字符串，偏移不同（夏令时前后、换过时区）时字符串顺序
            # 不等于时间顺序：SQL 只按前后各放宽一天粗筛，真实时刻在下面逐条判断。
            rows = connection.execute(
                "SELECT * FROM run_spans WHERE task_id IN ("
                " SELECT task_id FROM run_spans WHERE level='task'"
                " AND started_at <= ? AND (ended_at IS NULL OR ended_at >= ?))"
                " ORDER BY started_at",
                ((end + _SQL_SLACK).isoformat(), (start - _SQL_SLACK).isoformat()),
            ).fetchall()
        spans = [RunSpan.from_row(row) for row in rows]
        tasks = {
            span.task_id
            for span in spans
            if span.level == "task"
            and span.started_at <= end
            and (span.ended_at is None or span.ended_at >= start)
        }
        return [span for span in spans if span.task_id in tasks]

    async def query(self, start: datetime, end: datetime) -> list[RunSpan]:
        """区间内（有交叠）的运行及其托管、账号区间；含进行中的。"""
        spans = await asyncio.to_thread(self._query_sync, start, end)
        live = {span.span_id: span for span in spans}
        # 还没写进库的最新状态优先于库里的旧行
        live.update(self._unwritten)
        for track in self._tracks.values():
            for span in (track.span, *track.open_spans.values()):
                live[span.span_id] = span
        tasks = {
            span.task_id
            for span in live.values()
            if span.level == "task"
            and span.started_at <= end
            and (span.ended_at is None or span.ended_at >= start)
        }
        return sorted(
            (span for span in live.values() if span.task_id in tasks),
            key=lambda span: span.started_at,
        )

    def _missed_query_sync(
        self, start: datetime, end: datetime
    ) -> list[MissedOccurrence]:
        if not self.database.exists():
            return []
        with closing(self._connect()) as connection:
            _ensure_schema(connection)
            rows = connection.execute(
                "SELECT * FROM missed_occurrences ORDER BY planned_at"
            ).fetchall()
        result = []
        for row in rows:
            planned = datetime.fromisoformat(row["planned_at"])
            if start <= planned <= end:
                result.append(
                    MissedOccurrence(
                        queue_id=row["queue_id"],
                        reason=row["reason"],
                        planned_at=planned,
                        cause=row["cause"],
                        detail=row["detail"],
                        logged_at=datetime.fromisoformat(row["logged_at"]),
                        planned_wall=row["planned_wall"],
                    )
                )
        return result

    async def missed(self, start: datetime, end: datetime) -> list[MissedOccurrence]:
        """区间内计划时刻对应的没派发记录。"""
        return await asyncio.to_thread(self._missed_query_sync, start, end)

    def _uptime_sync(self) -> list[tuple[datetime, datetime]]:
        if not self.database.exists():
            return []
        with closing(self._connect()) as connection:
            _ensure_schema(connection)
            rows = connection.execute(
                "SELECT started_at, last_seen FROM uptime ORDER BY started_at"
            ).fetchall()
        return [
            (datetime.fromisoformat(row[0]), datetime.fromisoformat(row[1]))
            for row in rows
        ]

    async def uptime(
        self, start: datetime, end: datetime
    ) -> tuple[datetime | None, list[tuple[datetime, datetime]]]:
        """开始记录的时刻与区间内的在线时段；本进程的时段末端取现在。"""
        rows = await asyncio.to_thread(self._uptime_sync)
        if self._session_start is not None:
            rows = [row for row in rows if row[0] != self._session_start]
            rows.append((self._session_start, self._now()))
        since = min((row[0] for row in rows), default=None)
        spans = sorted(
            (begin, finish)
            for begin, finish in rows
            if begin <= end and finish >= start
        )
        return since, spans

    def _durations_sync(self, limit: int) -> dict[str, list[float]]:
        if not self.database.exists():
            return {}
        with closing(self._connect()) as connection:
            _ensure_schema(connection)
            rows = connection.execute(
                "SELECT queue_id, started_at, ended_at FROM run_spans"
                " WHERE level='task' AND queue_id IS NOT NULL AND ended_at IS NOT NULL"
                " AND status IN ('success', 'failed') ORDER BY started_at DESC",
            ).fetchall()
        result: dict[str, list[float]] = {}
        for row in rows:
            samples = result.setdefault(row["queue_id"], [])
            if len(samples) < limit:
                seconds = (
                    datetime.fromisoformat(row["ended_at"])
                    - datetime.fromisoformat(row["started_at"])
                ).total_seconds()
                samples.append(max(seconds, 0.0))
        return result

    async def estimated_durations(
        self, *, limit: int = 9
    ) -> dict[str, tuple[int, int]]:
        """各队列最近 ``limit`` 次完整运行耗时的中位数（秒）与样本数。"""
        from statistics import median

        samples = await asyncio.to_thread(self._durations_sync, limit)
        return {
            queue_id: (int(median(values)), len(values))
            for queue_id, values in samples.items()
            if values
        }

    def _prune_sync(self, cutoff: str) -> int:
        if not self.database.exists():
            return 0
        with closing(self._connect()) as connection:
            _ensure_schema(connection)
            cursor = connection.execute(
                "DELETE FROM run_spans WHERE task_id IN ("
                " SELECT task_id FROM run_spans WHERE level='task' AND started_at < ?)",
                (cutoff,),
            )
            removed = cursor.rowcount
            connection.execute(
                "DELETE FROM missed_occurrences WHERE planned_at < ?", (cutoff,)
            )
            connection.execute("DELETE FROM uptime WHERE last_seen < ?", (cutoff,))
            # 保留期前的配置只留最后一份：它在保留期开头仍然生效
            connection.execute(
                "DELETE FROM plan_snapshots WHERE taken_at < ? AND taken_at <>"
                " (SELECT MAX(taken_at) FROM plan_snapshots WHERE taken_at < ?)",
                (cutoff, cutoff),
            )
            connection.commit()
            return removed

    async def prune(self, *, today: date, retention_days: int) -> int:
        """按历史保留天数删除整轮运行；0 表示永久保留。"""
        if retention_days <= 0:
            return 0
        cutoff = (today - timedelta(days=retention_days)).isoformat()
        return await asyncio.to_thread(self._prune_sync, cutoff)


_recorder: RunSpanRecorder | None = None


def get_recorder() -> RunSpanRecorder:
    """宿主共用的记录器，数据库放在 ``data/run_spans.db``。"""
    global _recorder
    if _recorder is None:
        from app.core import Config

        _recorder = RunSpanRecorder(
            Config.data_path / "run_spans.db", queues=lambda: Config.QueueConfig
        )
    return _recorder
