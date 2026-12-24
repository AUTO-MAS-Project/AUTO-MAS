"""调度时间轴页面的接口：一次读全，一次写完，还有跑过的记录和日志。"""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Body
from pydantic import AwareDatetime, BaseModel, Field, field_validator

from app.api.queue import (
    QueueConfig,
    QueueConfigInput,
    QueueItem,
    QueueItemInput,
    TimeSet,
    TimeSetInput,
)
from app.config.errors import ConfigAggregateError
from app.core import Config
from app.core.change_drain import ChangeGate
from app.core.config.manager import QueueNotFoundError
from app.core.timeline import lanes
from app.core.timeline.lanes import LaneKind
from app.core.timeline.once_slots import settle_once_days
from app.core.timeline.queue_writes import apply_queue_writes
from app.core.timeline.run_records import RunRecord, RunRecords
from app.core.timeline.run_wait import RunWait
from app.core.timeline.run_watch import RunWatch
from app.models.schema import ConfigSnapshotOut, OutBase, TaskSelectionNode
from app.models.script_access import entry_name, script_users
from app.models.task import TaskMode
from app.task.user_expander import can_run_task_user
from app.utils import get_logger
from app.utils.contracts.power import PowerSignal
from app.utils.remote_origin import (
    REMOTE_RESTART_UNAVAILABLE,
    remote_restart_unavailable,
)


class TimelineLane(BaseModel):
    id: str = Field(..., description="行标识")
    kind: LaneKind = Field(..., description="哪一类行")
    name: str = Field(
        ..., description="模拟器名、会话用户名或自己改的名字；空值由页面按哪一类叫"
    )
    custom: bool = Field(..., description="名字是不是自己改的")


class TimelineUser(BaseModel):
    id: str = Field(..., description="账号ID")
    name: str = Field(..., description="账号名称")
    enabled: bool = Field(..., description="轮到它时会不会跑")


class TimelineScript(BaseModel):
    id: str = Field(..., description="托管ID")
    name: str = Field(..., description="托管名称")
    type: str = Field(..., description="配置类型名")
    lane: str | None = Field(..., description="默认放哪一行，空值表示没选模拟器")
    lanes: list[str] = Field(..., description="能放的行")
    takesTurns: bool = Field(
        ..., description="没开「允许并行托管」，和别的同样没开的不管在哪行都一个个来"
    )
    users: list[TimelineUser] = Field(..., description="账号，按托管里的顺序")
    estimateMinutes: int | None = Field(
        ...,
        description="近几次跑成的用时中位数，折算成启用的账号全跑一遍，整分钟；没跑成过为空值",
    )


class TimelineTimeSet(BaseModel):
    uid: str = Field(..., description="定时ID")
    data: TimeSet = Field(..., description="定时配置")


class TimelineQueueItem(BaseModel):
    uid: str = Field(..., description="队列项ID")
    data: QueueItem = Field(..., description="队列项配置")
    lane: str | None = Field(..., description="占哪一行，空值表示没有地方跑")


class TimelineQueue(BaseModel):
    queueId: str = Field(..., description="队列ID")
    fromTimeline: bool = Field(
        ...,
        description="在时间轴上建的；只跑一次的跑完后，单独一块的整条删掉，其余的留成手动",
    )
    data: QueueConfig = Field(..., description="队列配置")
    timeSets: list[TimelineTimeSet] = Field(..., description="定时，按顺序排列")
    items: list[TimelineQueueItem] = Field(..., description="队列项，按执行顺序排列")


class TimelineBoardOut(ConfigSnapshotOut):
    lanes: list[TimelineLane] = Field(
        default_factory=list, description="要显示的行，按显示顺序"
    )
    addableLanes: list[TimelineLane] = Field(
        default_factory=list, description="还能加的行"
    )
    scripts: list[TimelineScript] = Field(default_factory=list, description="全部托管")
    queues: list[TimelineQueue] = Field(default_factory=list, description="全部队列")
    fileEstimates: dict[str, int] = Field(
        default_factory=dict,
        description="脚本文件近几次用时的中位数，整分钟，键是路径",
    )
    collapsed: bool = Field(default=False, description="时间轴收着")
    wakeEnabled: bool = Field(default=False, description="睡着以后定时能叫醒电脑")


class TimelineTimeSetWrite(TimeSetInput):
    uid: UUID | None = Field(default=None, description="定时ID，空值表示新建")


class TimelineQueueItemWrite(QueueItemInput):
    uid: UUID | None = Field(default=None, description="队列项ID，空值表示新建")


class TimelineQueuePayload(QueueConfigInput):
    """``TimeSet``、``QueueItem`` 给出时按这个顺序替换整组，没列出来的删掉。"""

    TimeSet: list[TimelineTimeSetWrite] | None = Field(
        default=None, description="整组定时"
    )
    QueueItem: list[TimelineQueueItemWrite] | None = Field(
        default=None, description="整组队列项"
    )


class TimelineQueueCreate(BaseModel):
    op: Literal["create"]
    ref: str = Field(..., description="调用方给的记号，用来认领新建的 ID")
    before: UUID | None = Field(
        default=None, description="排在哪条队列前面，空值或者那条已经不在时排最后"
    )
    followRef: str | None = Field(
        default=None, description="接在同一批里新建的哪条队列后面，写它的 ref"
    )
    fromTimeline: bool = Field(
        default=True, description="撤销移除旧页面建的队列时写 false，它不算时间轴建的"
    )
    queue: TimelineQueuePayload


class TimelineQueueUpdate(BaseModel):
    op: Literal["update"]
    queueId: UUID = Field(..., description="队列ID")
    followRef: str | None = Field(
        default=None, description="接在同一批里新建的哪条队列后面，写它的 ref"
    )
    queue: TimelineQueuePayload


class TimelineQueueDelete(BaseModel):
    op: Literal["delete"]
    queueId: UUID = Field(..., description="队列ID")


type TimelineWrite = Annotated[
    TimelineQueueCreate | TimelineQueueUpdate | TimelineQueueDelete,
    Field(discriminator="op"),
]


class TimelineApplyIn(BaseModel):
    writes: list[TimelineWrite] = Field(..., description="按顺序写，全部成功才落盘")


class TimelineCreated(BaseModel):
    queueId: str = Field(..., description="新建的队列ID")


class TimelineApplyOut(OutBase):
    created: dict[str, TimelineCreated] = Field(
        default_factory=dict, description="新建的队列，键是写入里的 ref"
    )


class TimelineSpan(BaseModel):
    startedAt: AwareDatetime | None = Field(..., description="开跑时刻")
    endedAt: AwareDatetime | None = Field(..., description="结束时刻")


class TimelinePlace(BaseModel):
    lane: str = Field(..., description="在哪一行")
    queueItemId: str | None = Field(
        ..., description="队列项 ID，直接跑托管、只跑脚本文件时为空"
    )


class TimelineLiveTask(BaseModel):
    taskId: str = Field(..., description="任务 ID")
    queueId: str | None = Field(..., description="队列 ID，直接跑托管时为空")
    acceptedAt: AwareDatetime = Field(..., description="受理时刻")
    plannedAt: AwareDatetime | None = Field(
        default=None, description="原定几点，排过队的才有，比受理早"
    )
    scriptFile: str | None = Field(
        ..., description="没有任务、只有脚本文件的队列，跑的是哪个文件，运行前的优先"
    )
    places: dict[str, TimelinePlace] = Field(
        ...,
        description="每一块在哪，键是运行树里托管节点的 ID；只跑脚本文件时是任务 ID",
    )
    spans: dict[str, TimelineSpan] = Field(
        ..., description="开跑和结束时刻，键是运行树里托管、账号节点的 ID"
    )
    turns: dict[str, AwareDatetime] = Field(
        ...,
        description="轮到的时刻，键是运行树里托管节点的 ID；轮到第一个就是运行前脚本跑完了",
    )


class TimelineStartIn(BaseModel):
    tasks: dict[int, TaskSelectionNode] = Field(
        ...,
        min_length=1,
        max_length=1,
        description="和 /api/dispatch/start 一样的单入口要求树",
    )

    @field_validator("tasks", mode="before")
    @classmethod
    def validate_indices(cls, value: object) -> object:
        return TaskSelectionNode.validate_indices(value)


class TimelineStartOut(OutBase):
    taskId: str | None = Field(
        default=None, description="新任务的 ID；桌面上有人在跑、先排着时为空"
    )


class TimelineCancelIn(BaseModel):
    waitingId: str = Field(..., description="/live 里 waiting 的 ID")


class TimelinePick(BaseModel):
    id: str = Field(..., description="队列项 ID；不走队列时是托管 ID")
    users: list[str] = Field(
        ..., description="只跑哪几个账号，空的照队列项选的；没选过、不走队列的是全部"
    )


class TimelineWaiting(BaseModel):
    waitingId: str = Field(..., description="取消时用的 ID")
    kind: Literal["timed", "cycle", "follow", "manual"] = Field(
        ..., description="定时、循环、紧接在别的后面、手动点的"
    )
    queueId: str | None = Field(..., description="队列 ID，直接跑托管时为空")
    picks: list[TimelinePick] = Field(..., description="只跑哪几项，空的是整条")
    plannedAt: AwareDatetime = Field(..., description="按几点排的先后")


class TimelineLiveOut(OutBase):
    tasks: list[TimelineLiveTask] = Field(
        default_factory=list, description="正在跑的任务，按受理先后"
    )
    waiting: list[TimelineWaiting] = Field(
        default_factory=list,
        description="到了点、在等同一个桌面上前一个跑完的队列，按先后",
    )


class TimelineRunsIn(BaseModel):
    start: AwareDatetime = Field(..., description="从什么时候")
    end: AwareDatetime = Field(..., description="到什么时候")


class TimelineRunsOut(OutBase):
    runs: list[RunRecord] = Field(
        default_factory=list,
        description="和这段时间有重叠的，按先后排列；任务还在跑的不算",
    )


class TimelineLogIn(BaseModel):
    recordId: str = Field(..., description="记录 ID")
    userId: str | None = Field(default=None, description="账号 ID，空值为整块的日志")


class TimelineLogOut(OutBase):
    content: str = Field(default="", description="日志正文，没有时为空")


router = APIRouter(prefix="/api/timeline", tags=["调度时间轴"])
logger = get_logger("调度时间轴 API")


async def _board_scripts(estimates: dict[str, int]) -> list[TimelineScript]:
    return [
        TimelineScript(
            id=str(uid),
            name=entry_name(entry),
            type=type(entry).__name__,
            lane=lanes.script_lane(entry),
            lanes=await lanes.lanes_for(entry),
            takesTurns=lanes.takes_turns(entry),
            users=[
                TimelineUser(
                    id=str(user_uid),
                    name=entry_name(user),
                    enabled=can_run_task_user(user, TaskMode.AUTO_PROXY),
                )
                for user_uid, user in script_users(entry).items()
            ],
            estimateMinutes=estimates.get(str(uid)),
        )
        for uid, entry in list(Config.ScriptConfig.items())
    ]


def _board_queues() -> list[TimelineQueue]:
    # 页面不看 ui 提示，每个队列项都带一份全部托管的选项，托管一多就很大
    api = {"context": {"audience": "api"}}

    return [
        TimelineQueue(
            queueId=str(uid),
            fromTimeline=queue.Data.FromTimeline,
            data=QueueConfig(
                **queue.model_dump(exclude={"ui", "TimeSet", "QueueItem"}, **api)
            ),
            timeSets=[
                TimelineTimeSet(
                    uid=str(key), data=TimeSet(**slot.model_dump(exclude={"ui"}, **api))
                )
                for key, slot in queue.TimeSet.items()
            ],
            items=[
                TimelineQueueItem(
                    uid=str(key),
                    data=QueueItem(**item.model_dump(exclude={"ui"}, **api)),
                    lane=lanes.item_lane(
                        item, Config.ScriptConfig.get(item.Info.ScriptId)
                    ),
                )
                for key, item in queue.QueueItem.items()
            ],
        )
        for uid, queue in Config.QueueConfig.items()
    ]


@router.post(
    "/board",
    tags=["Get"],
    summary="查询时间轴上的行、托管和队列",
    response_model=TimelineBoardOut,
    status_code=200,
)
async def get_timeline_board() -> TimelineBoardOut:

    try:
        names = lanes.lane_names()
        custom = {row.Id for row in Config.setting.Timeline.Rows if row.Name}
        estimates = await RunRecords.estimated_minutes()

        def describe(ids: list[str]) -> list[TimelineLane]:
            return [
                TimelineLane(
                    id=lane,
                    kind=lanes.lane_kind(lane),
                    name=names.get(lane, ""),
                    custom=lane in custom,
                )
                for lane in ids
            ]

        scripts = await _board_scripts(estimates)
        shown = lanes.shown_lanes()
        script_ids = {script.id for script in scripts}
        return TimelineBoardOut(
            uiSources=[
                Config.QueueConfig.uid,
                Config.ScriptConfig.uid,
                Config.GameConfig.uid,
                Config.plugin_registry.uid,
                Config.setting.uid,
            ],
            lanes=describe(shown),
            addableLanes=describe(lanes.addable_lanes(shown)),
            scripts=scripts,
            queues=_board_queues(),
            fileEstimates={
                path: minutes
                for path, minutes in estimates.items()
                if path not in script_ids
            },
            collapsed=Config.setting.Timeline.Collapsed,
            wakeEnabled=Config.setting.Start.IfScheduledWakeUp,
        )
    except Exception as e:
        logger.opt(exception=True).warning(
            f"get_timeline_board失败: {type(e).__name__}: {e}"
        )
        return TimelineBoardOut(
            code=500, status="error", message=f"{type(e).__name__}: {str(e)}"
        )


@router.post(
    "/apply",
    tags=["Update"],
    summary="一次写完时间轴上的改动",
    response_model=TimelineApplyOut,
    status_code=200,
)
async def apply_timeline(body: TimelineApplyIn = Body(...)) -> TimelineApplyOut:

    writes = body.model_dump(exclude_unset=True)["writes"]
    if remote_restart_unavailable() and any(
        ((write.get("queue") or {}).get("Info") or {}).get("AfterAccomplish")
        == PowerSignal.RESTART_SELF
        for write in writes
    ):
        # 队列跑完后同样会触发重启，与即时电源设置一并拒绝
        return TimelineApplyOut(
            code=409, status="error", message=REMOTE_RESTART_UNAVAILABLE
        )
    try:
        created = await apply_queue_writes(writes)
        await settle_once_days()
    except QueueNotFoundError as error:
        return TimelineApplyOut(code=404, status="error", message=str(error))
    except (ValueError, ConfigAggregateError) as error:
        return TimelineApplyOut(code=409, status="error", message=str(error))
    except Exception as e:
        logger.opt(exception=True).warning(
            f"apply_timeline失败: {type(e).__name__}: {e}"
        )
        return TimelineApplyOut(
            code=500, status="error", message=f"{type(e).__name__}: {str(e)}"
        )
    return TimelineApplyOut(
        created={
            ref: TimelineCreated(queueId=queue_id) for ref, queue_id in created.items()
        }
    )


@router.post(
    "/start",
    tags=["Action"],
    summary="马上开始；同一个桌面上有人在跑就排在后面",
    response_model=TimelineStartOut,
    status_code=200,
)
async def start_timeline(body: TimelineStartIn = Body(...)) -> TimelineStartOut:

    try:
        ChangeGate.check_accepting()
        task_id = await RunWait.request(body.tasks)
    except (RuntimeError, ValueError) as error:
        return TimelineStartOut(code=409, status="error", message=str(error))
    except Exception as e:
        logger.opt(exception=True).warning(
            f"start_timeline失败: {type(e).__name__}: {e}"
        )
        return TimelineStartOut(
            code=500, status="error", message=f"{type(e).__name__}: {str(e)}"
        )
    return TimelineStartOut(taskId=str(task_id) if task_id else None)


@router.post(
    "/cancel",
    tags=["Action"],
    summary="在等的这一次不跑了；按星期的定时不变，循环从现在重新数",
    response_model=OutBase,
    status_code=200,
)
async def cancel_waiting(body: TimelineCancelIn = Body(...)) -> OutBase:

    if not await RunWait.cancel(body.waitingId):
        return OutBase(code=404, status="error", message="它已经不在等了")
    return OutBase()


@router.post(
    "/live",
    tags=["Get"],
    summary="查询正在跑的任务各块在哪、几点开跑",
    response_model=TimelineLiveOut,
    status_code=200,
)
async def get_timeline_live() -> TimelineLiveOut:

    return TimelineLiveOut(
        tasks=[
            TimelineLiveTask(
                taskId=str(uid),
                queueId=watched.queue_id,
                acceptedAt=watched.accepted_at,
                plannedAt=watched.planned_at,
                scriptFile=str(watched.script_file) if watched.script_file else None,
                places={
                    str(node): TimelinePlace(
                        lane=place.lane, queueItemId=place.queue_item_id
                    )
                    for node, place in watched.places.items()
                },
                spans={
                    str(node): TimelineSpan(
                        startedAt=span.started_at, endedAt=span.ended_at
                    )
                    for node, span in watched.spans.items()
                },
                turns={str(node): at for node, at in watched.turns.items()},
            )
            for uid, watched in RunWatch.tasks.items()
        ],
        waiting=[
            TimelineWaiting(
                waitingId=uid,
                kind=waiting.kind,
                queueId=root.uid if root.uid != "-" else None,
                picks=[
                    TimelinePick(
                        id=pick.uid,
                        users=[user.uid for user in pick.children.values()],
                    )
                    for pick in root.children.values()
                ],
                plannedAt=waiting.planned,
            )
            for uid, waiting in RunWait.waiting.items()
            for root in waiting.tasks.values()
        ],
    )


@router.post(
    "/runs",
    tags=["Get"],
    summary="查询时间轴上跑过的",
    response_model=TimelineRunsOut,
    status_code=200,
)
async def get_timeline_runs(query: TimelineRunsIn = Body(...)) -> TimelineRunsOut:

    try:
        return TimelineRunsOut(
            runs=await RunRecords.query(start=query.start, end=query.end)
        )
    except Exception as e:
        logger.opt(exception=True).warning(
            f"get_timeline_runs失败: {type(e).__name__}: {e}"
        )
        return TimelineRunsOut(
            code=500, status="error", message=f"{type(e).__name__}: {str(e)}"
        )


@router.post(
    "/log",
    tags=["Get"],
    summary="查询时间轴上某一次的日志",
    response_model=TimelineLogOut,
    status_code=200,
)
async def get_timeline_log(query: TimelineLogIn = Body(...)) -> TimelineLogOut:

    try:
        return TimelineLogOut(
            content=await RunRecords.log(query.recordId, query.userId)
        )
    except Exception as e:
        logger.opt(exception=True).warning(
            f"get_timeline_log失败: {type(e).__name__}: {e}"
        )
        return TimelineLogOut(
            code=500, status="error", message=f"{type(e).__name__}: {str(e)}"
        )
