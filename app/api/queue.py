#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2024-2025 DLmaster361
#   Copyright © 2025 MoeSnowyFox
#   Copyright © 2025-2026 AUTO-MAS Team

#   This file is part of AUTO-MAS.

#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of
#   the License, or (at your option) any later version.

#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty
#   of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See
#   the GNU Affero General Public License for more details.

#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.

#   Contact: DLmaster_361@163.com


import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import (
    TYPE_CHECKING,
    Dict,
    List,
    Literal,
    Optional,
)
from uuid import UUID

from fastapi import APIRouter, Body
from pydantic import (
    AwareDatetime,
    BaseModel,
    Field,
    model_validator,
)

import app.models.config as _config_models
from app.api._config_editors import config_update_result
from app.config.errors import ConfigAggregateError
from app.config.wire import ConfigInput, ConfigPayload
from app.core import Commands, Config
from app.core.config.manager import QueueItemNotFoundError, QueueNotFoundError
from app.core.schedule_plan import (
    PlannedOccurrence,
    host_offsets,
    past_evidence_occurrences,
    plan_occurrences,
    timed_config_has,
)
from app.models.schema import ConfigSnapshotOut, ConfigUpdateOut, OutBase
from app.utils import get_logger
from app.utils.contracts.power import PowerSignal
from app.utils.remote_origin import (
    REMOTE_RESTART_UNAVAILABLE,
    remote_restart_unavailable,
)

if TYPE_CHECKING:
    from app.core.run_spans import RunSpan

QueueConfig = ConfigPayload[_config_models.QueueConfig]
QueueConfigInput = ConfigInput[_config_models.QueueConfig]
QueueItem = ConfigPayload[_config_models.QueueItem]
QueueItemInput = ConfigInput[_config_models.QueueItem]
TimeSet = ConfigPayload[_config_models.TimeSet]
TimeSetInput = ConfigInput[_config_models.TimeSet]


class QueueIndexItem(BaseModel):
    uid: str = Field(..., description="唯一标识符")
    type: Literal["QueueConfig"] = Field(..., description="配置类型")


class QueueItemIndexItem(BaseModel):
    uid: str = Field(..., description="唯一标识符")
    type: Literal["QueueItem"] = Field(..., description="配置类型")


class TimeSetIndexItem(BaseModel):
    uid: str = Field(..., description="唯一标识符")
    type: Literal["TimeSet"] = Field(..., description="配置类型")


class QueueCreateOut(OutBase):
    queueId: str = Field(..., description="新创建的队列ID")
    data: QueueConfig = Field(..., description="队列配置数据")


class QueueGetIn(BaseModel):
    queueId: Optional[str] = Field(
        default=None, description="队列ID, 未携带时表示获取所有队列数据"
    )


class QueueGetOut(ConfigSnapshotOut):
    index: List[QueueIndexItem] = Field(..., description="队列索引列表")
    data: Dict[str, QueueConfig] = Field(
        ..., description="队列数据字典, key来自于index列表的uid"
    )


class QueueUpdateIn(BaseModel):
    queueId: str = Field(..., description="队列ID")
    data: QueueConfigInput = Field(..., description="队列更新数据")


class QueueDeleteIn(BaseModel):
    queueId: str = Field(..., description="队列ID")


class QueueSetInBase(BaseModel):
    queueId: str = Field(..., description="所属队列ID")


class TimeSetGetIn(QueueSetInBase):
    timeSetId: Optional[str] = Field(
        default=None, description="时间设置ID, 未携带时表示获取所有时间设置数据"
    )


class TimeSetGetOut(ConfigSnapshotOut):
    index: List[TimeSetIndexItem] = Field(..., description="时间设置索引列表")
    data: Dict[str, TimeSet] = Field(
        ..., description="时间设置数据字典, key来自于index列表的uid"
    )


class TimeSetCreateOut(OutBase):
    timeSetId: str = Field(..., description="新创建的时间设置ID")
    data: TimeSet = Field(..., description="时间设置配置数据")


class TimeSetUpdateIn(QueueSetInBase):
    timeSetId: str = Field(..., description="时间设置ID")
    data: TimeSetInput = Field(..., description="时间设置更新数据")


class TimeSetDeleteIn(QueueSetInBase):
    timeSetId: str = Field(..., description="时间设置ID")


class TimeSetReorderIn(QueueSetInBase):
    indexList: List[str] = Field(..., description="时间设置ID列表, 按新顺序排列")


class QueueItemGetIn(QueueSetInBase):
    queueItemId: Optional[str] = Field(
        default=None, description="队列项ID, 未携带时表示获取所有队列项数据"
    )


class QueueItemGetOut(ConfigSnapshotOut):
    index: List[QueueItemIndexItem] = Field(..., description="队列项索引列表")
    data: Dict[str, QueueItem] = Field(
        ..., description="队列项数据字典, key来自于index列表的uid"
    )


class QueueItemCreateOut(OutBase):
    queueItemId: str = Field(..., description="新创建的队列项ID")
    data: QueueItem = Field(..., description="队列项配置数据")


class QueueItemUpdateIn(QueueSetInBase):
    queueItemId: str = Field(..., description="队列项ID")
    data: QueueItemInput = Field(..., description="队列项更新数据")
    expectedScriptId: str | None = Field(
        default=None, description="编辑账号时原托管 ID"
    )


class QueueItemDeleteIn(QueueSetInBase):
    queueItemId: str = Field(..., description="队列项ID")


class QueueItemReorderIn(QueueSetInBase):
    indexList: List[str] = Field(..., description="队列项ID列表, 按新顺序排列")


# 时间轴一次最多查询的跨度；周视图前后翻页足够，避免循环队列展开过多。
TIMELINE_MAX_SPAN = timedelta(days=31)
# 区间离现在的最远距离：再远没有意义，也避免前后放宽一天时日期越界。
TIMELINE_MAX_DISTANCE = timedelta(days=3650)


class QueueTimelineIn(BaseModel):
    start: AwareDatetime = Field(..., description="查询区间起点（含），带时区偏移")
    end: AwareDatetime = Field(..., description="查询区间终点（含），带时区偏移")

    @model_validator(mode="after")
    def check_span(self) -> "QueueTimelineIn":
        if self.end <= self.start:
            raise ValueError("end 必须晚于 start")
        if self.end - self.start > TIMELINE_MAX_SPAN:
            raise ValueError("查询跨度不能超过 31 天")
        now = datetime.now().astimezone()
        if (
            self.start < now - TIMELINE_MAX_DISTANCE
            or self.end > now + TIMELINE_MAX_DISTANCE
        ):
            raise ValueError("查询区间不能距今超过 10 年")
        return self


class QueueTimelineItem(BaseModel):
    queueItemId: str = Field(..., description="队列项ID")
    scriptId: Optional[str] = Field(
        default=None, description="托管ID, 队列项未选择托管时为空"
    )
    name: str = Field(..., description="托管显示名称, 未选择或已失效时为空字符串")
    days: List[str] = Field(..., description="该队列项允许执行的星期")


class QueueTimelineQueue(BaseModel):
    queueId: str = Field(..., description="队列ID")
    name: str = Field(..., description="队列名称")
    timeEnabled: bool = Field(..., description="是否启用定时启动")
    cycleEnabled: bool = Field(..., description="是否启用循环运行")
    cycleIntervalMinutes: int = Field(..., description="循环间隔, 单位分钟")
    startupMode: Literal["Never", "Always", "DailyFirst"] = Field(
        ..., description="启动时运行模式"
    )
    startupWillRun: bool = Field(
        ..., description="下次启动 AUTO-MAS 时是否会按启动时运行触发该队列"
    )
    items: List[QueueTimelineItem] = Field(..., description="队列项, 按队列顺序")
    timeSetCount: int = Field(
        default=0, description="已启用的定时数; 队列关闭定时启动时仍照实统计"
    )
    estimatedSeconds: Optional[int] = Field(
        default=None, description="最近几次完整运行耗时的中位数, 单位秒; 无记录时为空"
    )
    estimateSamples: int = Field(default=0, description="估计耗时用到的运行次数")


class QueueTimelineOccurrence(BaseModel):
    queueId: str = Field(..., description="队列ID")
    reason: Literal["timed", "cycle"] = Field(..., description="触发原因")
    plannedAt: datetime = Field(
        ...,
        description="计划时刻, 带主机时区偏移; 只用来排位置: 春季跳钟时不存在的定时班次"
        " 取跳钟那一刻, 秋季回拨重复的时刻取第一次",
    )
    plannedWall: Optional[str] = Field(
        default=None,
        description="定时班次的主机本地墙钟日期与时刻 (YYYY-MM-DDTHH:MM:SS, 不带偏移),"
        " 与运行、没触发记录对账时用它; 循环为空",
    )
    timeSetId: Optional[str] = Field(
        default=None, description="定时触发对应的时间设置ID"
    )
    estimated: bool = Field(
        ..., description="是否为估计值; 循环第二次起按间隔外推, 实际以每次受理时刻为准"
    )
    skippedQueueItemIds: List[str] = Field(
        ...,
        description="按计划日期的星期不会执行的队列项ID, 按现在的设置算;"
        " 按当时的配置或记录补回的过去定时不知道当时的设置, 为空",
    )
    scheduledThen: Optional[bool] = Field(
        default=None,
        description="已过去的定时: 当时生效的定时配置里也有这一班为 true, 没有为 false"
        " (按现在的配置推算出来的), 没有当时的配置记录或不是过去的定时为空;"
        " 现在的配置已不再展开、按当时的配置或记录补回的计划也为 true",
    )


class QueueTimelineRunUser(BaseModel):
    spanId: str = Field(..., description="运行树中的账号节点ID")
    userId: Optional[str] = Field(default=None, description="账号ID")
    name: str = Field(..., description="账号名称")
    startedAt: datetime = Field(..., description="开始时刻")
    endedAt: Optional[datetime] = Field(
        default=None, description="结束时刻, 运行中为空"
    )
    status: str = Field(
        ...,
        description="running / success / partial / failed / skipped / cancelled / interrupted / other",
    )


class QueueTimelineRunScript(BaseModel):
    spanId: str = Field(..., description="运行树中的托管节点ID")
    scriptId: Optional[str] = Field(default=None, description="托管ID")
    name: str = Field(..., description="托管名称")
    startedAt: datetime = Field(..., description="开始时刻")
    endedAt: Optional[datetime] = Field(
        default=None, description="结束时刻, 运行中为空"
    )
    status: str = Field(..., description="同账号状态")
    users: List[QueueTimelineRunUser] = Field(..., description="账号区间, 按开始时刻")


class QueueTimelineRun(BaseModel):
    taskId: str = Field(..., description="任务ID")
    queueId: Optional[str] = Field(
        default=None, description="队列ID, 单独运行托管时为空"
    )
    trigger: str = Field(..., description="manual / startup / timed / cycle")
    plannedAt: Optional[datetime] = Field(
        default=None, description="定时触发对应的计划时刻"
    )
    plannedWall: Optional[str] = Field(
        default=None, description="定时触发对应班次的主机本地墙钟, 同计划的 plannedWall"
    )
    startedAt: datetime = Field(..., description="受理时刻")
    endedAt: Optional[datetime] = Field(
        default=None, description="结束时刻, 运行中为空"
    )
    status: str = Field(
        ..., description="running / success / failed / cancelled / interrupted / other"
    )
    scripts: List[QueueTimelineRunScript] = Field(
        ..., description="托管区间, 按开始时刻"
    )


class QueueTimelineMissed(BaseModel):
    queueId: str = Field(..., description="队列ID")
    reason: str = Field(..., description="timed / cycle")
    plannedAt: datetime = Field(..., description="计划时刻")
    plannedWall: Optional[str] = Field(
        default=None,
        description="定时班次的主机本地墙钟, 同计划的 plannedWall; 循环为空",
    )
    cause: str = Field(
        ...,
        description="late（错过补跑窗口）/ blocked（桌面分身未连接，只见于旧版本写下的记录）/ error（派发出错）/ merged（并入后一班一起派发）",
    )


class QueueTimelineSpan(BaseModel):
    start: datetime = Field(..., description="开始时刻")
    end: datetime = Field(..., description="结束时刻")


class QueueTimelineOffset(BaseModel):
    since: datetime = Field(..., description="从这一时刻起使用该偏移")
    minutes: int = Field(..., description="主机相对 UTC 的偏移分钟数")


class QueueTimelineOut(OutBase):
    now: datetime = Field(..., description="主机当前时刻, 带主机时区偏移")
    hostUtcOffsetMinutes: int = Field(..., description="主机当前相对 UTC 的偏移分钟数")
    automationPaused: bool = Field(
        default=False, description="开发后端是否暂停了启动、定时和循环自动运行"
    )
    truncated: bool = Field(
        default=False, description="是否有循环队列因展开次数上限被截断"
    )
    queues: List[QueueTimelineQueue] = Field(..., description="队列, 按队列顺序")
    runs: List[QueueTimelineRun] = Field(
        default_factory=list, description="区间内有交叠的实际运行, 含进行中的"
    )
    occurrences: List[QueueTimelineOccurrence] = Field(
        ..., description="区间内的计划触发, 按计划时刻排序"
    )
    missed: List[QueueTimelineMissed] = Field(
        default_factory=list, description="区间内计划了但定时器没有派发的触发"
    )
    uptime: List[QueueTimelineSpan] = Field(
        default_factory=list, description="区间内后端在线的时段, 按开始时刻"
    )
    recordingSince: Optional[datetime] = Field(
        default=None, description="开始记录实际运行的时刻; 之前的计划没有实际数据"
    )
    hostOffsets: List[QueueTimelineOffset] = Field(
        default_factory=list,
        description="查询区间前后各一天内主机时区偏移的变化, 按时刻排序; 用于夏令时前后排位置",
    )


router = APIRouter(prefix="/api/queue", tags=["调度队列管理"])
logger = get_logger("调度队列 API")


@Commands.register("queue.add")
@router.post(
    "/add",
    tags=["Add"],
    summary="添加调度队列",
    response_model=QueueCreateOut,
    status_code=200,
)
async def add_queue() -> QueueCreateOut:

    try:
        uid, config = await Config.add_queue()
        data = QueueConfig(**config.model_dump(context={"audience": "api"}))
    except Exception as e:
        logger.opt(exception=True).warning(f"add_queue失败: {type(e).__name__}: {e}")
        return QueueCreateOut(
            code=500,
            status="error",
            message=f"{type(e).__name__}: {str(e)}",
            queueId="",
            data=QueueConfig(**{}),
        )
    return QueueCreateOut(queueId=str(uid), data=data)


@Commands.register("queue.get", params=QueueGetIn)
@router.post(
    "/get",
    tags=["Get"],
    summary="查询调度队列配置信息",
    response_model=QueueGetOut,
    status_code=200,
)
async def get_queues(queue: QueueGetIn = Body(...)) -> QueueGetOut:

    try:
        index, config = await Config.get_queue(queue.queueId)
        index = [QueueIndexItem(**_) for _ in index]
        data = {uid: QueueConfig(**cfg) for uid, cfg in config.items()}
    except QueueNotFoundError as e:
        return QueueGetOut(code=404, status="error", message=str(e), index=[], data={})
    except Exception as e:
        logger.opt(exception=True).warning(f"get_queues失败: {type(e).__name__}: {e}")
        return QueueGetOut(
            code=500,
            status="error",
            message=f"{type(e).__name__}: {str(e)}",
            index=[],
            data={},
        )
    return QueueGetOut(
        index=index,
        data=data,
        uiSources=[UUID(queue.queueId) if queue.queueId else Config.QueueConfig.uid],
    )


def _timeline_queue(uid: object, queue: "_config_models.QueueConfig", now: datetime):
    """时间轴用的队列摘要；托管名称沿用宿主统一显示名。"""
    from app.models.script_access import entry_name

    items: list[QueueTimelineItem] = []
    for item_id, item in queue.QueueItem.items():
        script_id = item.Info.ScriptId
        script = (
            None if script_id == "-" else Config.ScriptConfig.get(UUID(str(script_id)))
        )
        items.append(
            QueueTimelineItem(
                queueItemId=str(item_id),
                scriptId=None if script_id == "-" else str(script_id),
                name=(entry_name(script) or "") if script is not None else "",
                days=list(item.Schedule.Days),
            )
        )
    mode = queue.Info.StartUpMode
    return QueueTimelineQueue(
        queueId=str(uid),
        name=queue.Info.Name,
        timeEnabled=queue.Info.TimeEnabled,
        cycleEnabled=queue.Info.CycleEnabled,
        cycleIntervalMinutes=queue.Cycle.IntervalMinutes,
        startupMode=mode,
        startupWillRun=mode == "Always"
        or (
            mode == "DailyFirst"
            and queue.Data.LastStartupTime.astimezone(now.tzinfo).date() != now.date()
        ),
        items=items,
        timeSetCount=sum(1 for slot in queue.TimeSet.values() if slot.Info.Enabled),
    )


def _timeline_runs(spans: "list[RunSpan]") -> list[QueueTimelineRun]:
    """把扁平区间按 任务 → 托管 → 账号 组装起来。"""
    runs: dict[str, QueueTimelineRun] = {}
    scripts: dict[str, QueueTimelineRunScript] = {}
    for span in spans:
        if span.level == "task":
            runs[span.span_id] = QueueTimelineRun(
                taskId=span.task_id,
                queueId=span.queue_id,
                trigger=span.trigger,
                plannedAt=span.planned_at,
                plannedWall=span.planned_wall,
                startedAt=span.started_at,
                endedAt=span.ended_at,
                status=span.status,
                scripts=[],
            )
    for span in spans:
        if span.level == "script" and span.task_id in runs:
            item = QueueTimelineRunScript(
                spanId=span.span_id,
                scriptId=span.script_id,
                name=span.script_name or "",
                startedAt=span.started_at,
                endedAt=span.ended_at,
                status=span.status,
                users=[],
            )
            scripts[span.span_id] = item
            runs[span.task_id].scripts.append(item)
    for span in spans:
        if span.level == "user" and span.parent_id in scripts:
            scripts[span.parent_id].users.append(
                QueueTimelineRunUser(
                    spanId=span.span_id,
                    userId=span.user_id,
                    name=span.user_name or "",
                    startedAt=span.started_at,
                    endedAt=span.ended_at,
                    status=span.status,
                )
            )
    return list(runs.values())


@dataclass
class _TimelineActuals:
    runs: list[QueueTimelineRun] = field(default_factory=list)
    estimates: dict[str, tuple[int, int]] = field(default_factory=dict)
    missed: list[QueueTimelineMissed] = field(default_factory=list)
    uptime: list[QueueTimelineSpan] = field(default_factory=list)
    since: Optional[datetime] = None
    plans: list[tuple[datetime, dict[str, list[list]]]] = field(default_factory=list)


def _scheduled_then(
    item: PlannedOccurrence,
    plans: list[tuple[datetime, dict[str, list[list]]]],
    now: datetime,
) -> Optional[bool]:
    """过去的定时当时是否排了这一班：按计划时刻之前最后存下的定时配置判断。"""
    if item.reason != "timed" or item.planned_wall is None or item.planned_at > now:
        return None
    config = None
    for taken_at, timed in plans:
        if taken_at > item.planned_at:
            break
        config = timed
    if config is None:
        return None
    return timed_config_has(config, item.queue_id, item.planned_wall)


async def _timeline_actuals(start: datetime, end: datetime) -> _TimelineActuals:
    """实际运行、估计耗时、没派发的触发与在线时段；记录不可用时时间轴仍显示计划。"""
    from app.core.run_spans import get_recorder

    try:
        recorder = get_recorder()
        spans = await recorder.query(start, end)
        estimates = await recorder.estimated_durations()
        missed = await recorder.missed(start, end)
        since, uptime = await recorder.uptime(start, end)
        plans = await recorder.plan_snapshots(start, end)
    except Exception as e:
        logger.opt(exception=True).warning(f"读取运行区间失败: {type(e).__name__}: {e}")
        return _TimelineActuals()
    return _TimelineActuals(
        runs=_timeline_runs(spans),
        estimates=estimates,
        missed=[
            QueueTimelineMissed(
                queueId=item.queue_id,
                reason=item.reason,
                plannedAt=item.planned_at,
                plannedWall=item.planned_wall,
                cause=item.cause,
            )
            for item in missed
        ],
        uptime=[QueueTimelineSpan(start=begin, end=finish) for begin, finish in uptime],
        since=since,
        plans=plans,
    )


@router.post(
    "/timeline",
    tags=["Get"],
    summary="查询调度时间轴",
    description="展开各队列在区间内的定时与循环计划时刻, 与定时器的到点判定口径一致。",
    response_model=QueueTimelineOut,
    status_code=200,
)
async def get_timeline(query: QueueTimelineIn = Body(...)) -> QueueTimelineOut:

    now = datetime.now().astimezone()
    offset = now.utcoffset()
    try:
        queues = dict(Config.QueueConfig.items())
        occurrences, truncated = plan_occurrences(queues, query.start, query.end, now)
        out_queues = [_timeline_queue(uid, queue, now) for uid, queue in queues.items()]
        actuals = await _timeline_actuals(query.start, query.end)
        # 改了时间、删掉或关掉的定时：按当时的配置和记录把过去的计划补回来，
        # 已有的没触发记录和统计不会因为改配置而消失。
        restored = past_evidence_occurrences(
            queues,
            occurrences,
            plans=actuals.plans,
            evidence=[
                (m.queueId, m.reason, m.plannedAt, m.plannedWall)
                for m in actuals.missed
            ]
            + [
                (run.queueId, run.trigger, run.plannedAt, run.plannedWall)
                for run in actuals.runs
                if run.queueId and run.plannedAt and run.trigger == "timed"
            ],
            start=query.start,
            end=query.end,
            now=now,
        )
        restored_ids = {id(item) for item in restored}
        occurrences = sorted(
            [*occurrences, *restored],
            key=lambda item: (item.planned_at, item.planned_wall or "", item.queue_id),
        )
        for item in out_queues:
            if item.queueId in actuals.estimates:
                item.estimatedSeconds, item.estimateSamples = actuals.estimates[
                    item.queueId
                ]
    except Exception as e:
        logger.opt(exception=True).warning(f"get_timeline失败: {type(e).__name__}: {e}")
        return QueueTimelineOut(
            code=500,
            status="error",
            message=f"{type(e).__name__}: {str(e)}",
            now=now,
            hostUtcOffsetMinutes=int(offset.total_seconds() // 60) if offset else 0,
            queues=[],
            occurrences=[],
        )
    return QueueTimelineOut(
        now=now,
        hostUtcOffsetMinutes=int(offset.total_seconds() // 60) if offset else 0,
        # 与定时器的开发后端判定一致：源码后端默认不自动触发队列。
        automationPaused=bool(os.getenv("AUTO_MAS_BACKEND_REPO"))
        and os.getenv("AUTO_MAS_DEVELOPER_AUTOMATION") != "1",
        truncated=truncated,
        queues=out_queues,
        runs=actuals.runs,
        missed=actuals.missed,
        uptime=actuals.uptime,
        recordingSince=actuals.since,
        hostOffsets=[
            QueueTimelineOffset(since=since, minutes=minutes)
            for since, minutes in host_offsets(
                query.start - timedelta(days=1), query.end + timedelta(days=1)
            )
        ],
        occurrences=[
            QueueTimelineOccurrence(
                queueId=item.queue_id,
                reason=item.reason,
                plannedAt=item.planned_at,
                plannedWall=item.planned_wall,
                timeSetId=item.time_set_id,
                estimated=item.estimated,
                skippedQueueItemIds=list(item.skipped_item_ids),
                scheduledThen=True
                if id(item) in restored_ids
                else _scheduled_then(item, actuals.plans, now),
            )
            for item in occurrences
        ],
    )


@router.post(
    "/update",
    tags=["Update"],
    summary="更新调度队列配置信息",
    response_model=ConfigUpdateOut,
    status_code=200,
)
async def update_queue(queue: QueueUpdateIn = Body(...)) -> ConfigUpdateOut:

    data = queue.data.model_dump(exclude_unset=True)
    after = (data.get("Info") or {}).get("AfterAccomplish")
    if after == PowerSignal.RESTART_SELF and remote_restart_unavailable():
        # 队列跑完后同样会触发重启，与即时电源设置一并拒绝
        return ConfigUpdateOut(
            code=409, status="error", message=REMOTE_RESTART_UNAVAILABLE
        )
    try:
        return await config_update_result(
            Config.QueueConfig[UUID(queue.queueId)],
            Config.update_queue(queue.queueId, data),
            ConfigUpdateOut(),
        )
    except Exception as e:
        logger.opt(exception=True).warning(f"update_queue失败: {type(e).__name__}: {e}")
        return ConfigUpdateOut(
            code=500, status="error", message=f"{type(e).__name__}: {str(e)}"
        )


@router.post(
    "/delete",
    tags=["Delete"],
    summary="删除调度队列",
    response_model=OutBase,
    status_code=200,
)
async def delete_queue(queue: QueueDeleteIn = Body(...)) -> OutBase:

    try:
        await Config.del_queue(queue.queueId)
    except Exception as e:
        logger.opt(exception=True).warning(f"delete_queue失败: {type(e).__name__}: {e}")
        return OutBase(
            code=500, status="error", message=f"{type(e).__name__}: {str(e)}"
        )
    return OutBase()


@router.post(
    "/time/get",
    tags=["Get"],
    summary="查询定时项",
    response_model=TimeSetGetOut,
    status_code=200,
)
async def get_time_set(time: TimeSetGetIn = Body(...)) -> TimeSetGetOut:

    try:
        index, data = await Config.get_time_set(time.queueId, time.timeSetId)
        index = [TimeSetIndexItem(**_) for _ in index]
        data = {uid: TimeSet(**cfg) for uid, cfg in data.items()}
    except Exception as e:
        logger.opt(exception=True).warning(f"get_time_set失败: {type(e).__name__}: {e}")
        return TimeSetGetOut(
            code=500,
            status="error",
            message=f"{type(e).__name__}: {str(e)}",
            index=[],
            data={},
        )
    return TimeSetGetOut(
        index=index,
        data=data,
        uiSources=[
            UUID(time.timeSetId)
            if time.timeSetId
            else Config.QueueConfig[UUID(time.queueId)].TimeSet.uid
        ],
    )


@router.post(
    "/time/add",
    tags=["Add"],
    summary="添加定时项",
    response_model=TimeSetCreateOut,
    status_code=200,
)
async def add_time_set(time: QueueSetInBase = Body(...)) -> TimeSetCreateOut:

    try:
        uid, config = await Config.add_time_set(time.queueId)
    except (ValueError, ConfigAggregateError) as error:
        return TimeSetCreateOut(
            code=409, status="error", message=str(error), timeSetId="", data=TimeSet()
        )
    data = TimeSet(**config.model_dump(context={"audience": "api"}))
    return TimeSetCreateOut(timeSetId=str(uid), data=data)


@router.post(
    "/time/update",
    tags=["Update"],
    summary="更新定时项",
    response_model=OutBase,
    status_code=200,
)
async def update_time_set(time: TimeSetUpdateIn = Body(...)) -> OutBase:

    try:
        await Config.update_time_set(
            time.queueId, time.timeSetId, time.data.model_dump(exclude_unset=True)
        )
    except (ValueError, ConfigAggregateError) as error:
        return OutBase(code=409, status="error", message=str(error))
    except Exception as e:
        logger.opt(exception=True).warning(
            f"update_time_set失败: {type(e).__name__}: {e}"
        )
        return OutBase(
            code=500, status="error", message=f"{type(e).__name__}: {str(e)}"
        )
    return OutBase()


@router.post(
    "/time/delete",
    tags=["Delete"],
    summary="删除定时项",
    response_model=OutBase,
    status_code=200,
)
async def delete_time_set(time: TimeSetDeleteIn = Body(...)) -> OutBase:

    try:
        await Config.del_time_set(time.queueId, time.timeSetId)
    except (ValueError, ConfigAggregateError) as error:
        return OutBase(code=409, status="error", message=str(error))
    except Exception as e:
        logger.opt(exception=True).warning(
            f"delete_time_set失败: {type(e).__name__}: {e}"
        )
        return OutBase(
            code=500, status="error", message=f"{type(e).__name__}: {str(e)}"
        )
    return OutBase()


@router.post(
    "/time/order",
    tags=["Update"],
    summary="重新排序定时项",
    response_model=OutBase,
    status_code=200,
)
async def reorder_time_set(time: TimeSetReorderIn = Body(...)) -> OutBase:

    try:
        await Config.reorder_time_set(time.queueId, time.indexList)
    except (ValueError, ConfigAggregateError) as error:
        return OutBase(code=409, status="error", message=str(error))
    except Exception as e:
        logger.opt(exception=True).warning(
            f"reorder_time_set失败: {type(e).__name__}: {e}"
        )
        return OutBase(
            code=500, status="error", message=f"{type(e).__name__}: {str(e)}"
        )
    return OutBase()


@router.post(
    "/item/get",
    tags=["Get"],
    summary="查询队列项",
    response_model=QueueItemGetOut,
    status_code=200,
)
async def get_item(item: QueueItemGetIn = Body(...)) -> QueueItemGetOut:

    try:
        index, data = await Config.get_queue_item(item.queueId, item.queueItemId)
        index = [QueueItemIndexItem(**_) for _ in index]
        data = {uid: QueueItem(**cfg) for uid, cfg in data.items()}
    except (QueueNotFoundError, QueueItemNotFoundError) as e:
        return QueueItemGetOut(
            code=404, status="error", message=str(e), index=[], data={}
        )
    except Exception as e:
        logger.opt(exception=True).warning(f"get_item失败: {type(e).__name__}: {e}")
        return QueueItemGetOut(
            code=500,
            status="error",
            message=f"{type(e).__name__}: {str(e)}",
            index=[],
            data={},
        )
    return QueueItemGetOut(
        index=index,
        data=data,
        uiSources=[
            UUID(item.queueItemId)
            if item.queueItemId
            else Config.QueueConfig[UUID(item.queueId)].QueueItem.uid
        ],
    )


@router.post(
    "/item/add",
    tags=["Add"],
    summary="添加队列项",
    response_model=QueueItemCreateOut,
    status_code=200,
)
async def add_item(item: QueueSetInBase = Body(...)) -> QueueItemCreateOut:

    try:
        uid, config = await Config.add_queue_item(item.queueId)
        data = QueueItem(**config.model_dump(context={"audience": "api"}))
    except Exception as e:
        # 循环运行中的队列会拒绝增删队列项，原因要带回给前端提示
        logger.opt(exception=True).warning(f"add_item失败: {type(e).__name__}: {e}")
        return QueueItemCreateOut(
            code=500,
            status="error",
            message=f"{type(e).__name__}: {str(e)}",
            queueItemId="",
            data=QueueItem(**{}),
        )
    return QueueItemCreateOut(queueItemId=str(uid), data=data)


@router.post(
    "/item/update",
    tags=["Update"],
    summary="更新队列项",
    response_model=OutBase,
    status_code=200,
)
async def update_item(item: QueueItemUpdateIn = Body(...)) -> OutBase:

    try:
        await Config.update_queue_item(
            item.queueId,
            item.queueItemId,
            item.data.model_dump(exclude_unset=True),
            expected_script_id=item.expectedScriptId,
        )
    except ValueError as error:
        logger.warning(f"update_item失败: {error}")
        return OutBase(code=500, status="error", message=str(error))
    except Exception as e:
        logger.opt(exception=True).warning(f"update_item失败: {type(e).__name__}: {e}")
        return OutBase(
            code=500, status="error", message=f"{type(e).__name__}: {str(e)}"
        )
    return OutBase()


@router.post(
    "/item/delete",
    tags=["Delete"],
    summary="删除队列项",
    response_model=OutBase,
    status_code=200,
)
async def delete_item(item: QueueItemDeleteIn = Body(...)) -> OutBase:

    try:
        await Config.del_queue_item(item.queueId, item.queueItemId)
    except Exception as e:
        logger.opt(exception=True).warning(f"delete_item失败: {type(e).__name__}: {e}")
        return OutBase(
            code=500, status="error", message=f"{type(e).__name__}: {str(e)}"
        )
    return OutBase()


@router.post(
    "/item/order",
    tags=["Update"],
    summary="重新排序队列项",
    response_model=OutBase,
    status_code=200,
)
async def reorder_item(item: QueueItemReorderIn = Body(...)) -> OutBase:

    try:
        await Config.reorder_queue_item(item.queueId, item.indexList)
    except Exception as e:
        logger.opt(exception=True).warning(f"reorder_item失败: {type(e).__name__}: {e}")
        return OutBase(
            code=500, status="error", message=f"{type(e).__name__}: {str(e)}"
        )
    return OutBase()
