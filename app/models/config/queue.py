#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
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


from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime, timedelta
from typing import Annotated, ClassVar, Literal
from uuid import UUID

from pydantic import BeforeValidator, Field, StringConstraints

from app.config import (
    ConfigCollection,
    ConfigGroup,
    Trigger,
    UiHintsMap,
    UiVisibility,
    Virtual,
    collection,
    config_manager,
    ref,
    select,
    trigger_field,
    tz,
    ui,
    virtual_field,
)
from app.config.types import (
    FilePath,
    JsonDictString,
    UrlString,
)
from app.config.wire import reject_bool_as_int
from app.execution_session import QueueSessionRef
from app.utils.contracts.power import PowerSignal

from .base import DomainEntry
from .shared import local_timezone, parse_legacy_bool

Weekday = Literal[
    "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"
]
_DEFAULT_DAYS: tuple[Weekday, ...] = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)


PausedTrigger = Literal["Time", "Cycle", "Always", "DailyFirst"]


class Webhook(DomainEntry):
    "Webhook 配置"

    class DataFields(ConfigGroup):
        Headers: JsonDictString = Field(
            default_factory=lambda: "{ }", description="请求头"
        )

        Method: Literal["POST", "GET"] = Field(
            default_factory=lambda: "POST", description="请求方法"
        )

        Template: str = Field(default_factory=lambda: "", description="消息模板")

        Url: UrlString = Field(
            default_factory=lambda: "", description="Webhook URL 地址"
        )

    Data: DataFields = Field(default_factory=DataFields)

    class InfoFields(ConfigGroup):
        Enabled: bool = Field(default_factory=lambda: True, description="是否启用")

        Name: str = Field(
            default_factory=lambda: "新自定义 Webhook 通知", description="Webhook 名称"
        )

    Info: InfoFields = Field(default_factory=InfoFields)


class QueueItem(DomainEntry):
    "队列项配置"

    related_config: ClassVar[dict[str, object]] = {}

    class InfoFields(ConfigGroup):
        ExecutionSession: Annotated[
            QueueSessionRef,
            select(endpoint="/api/execution-session/options?scope=queue_item"),
        ] = Field(default="inherit", description="执行会话")
        ScriptId: Annotated[
            UUID | str,
            ref("ScriptConfig", default="-", allow_values=("-",)),
        ] = Field(default_factory=lambda: "-", description="托管 ID")
        UserIds: Annotated[list[UUID], Field(min_length=1)] | None = Field(
            default=None, description="指定账号 ID，空值表示全部账号"
        )
        BackgroundRow: Annotated[
            str, StringConstraints(strip_whitespace=True, max_length=64)
        ] = Field(default="", description="时间轴上画在第几条后台行，空值为第一条")
        ExpectedMinutes: (
            Annotated[int, Field(ge=1, le=10080), BeforeValidator(reject_bool_as_int)]
            | None
        ) = Field(default=None, description="时间轴上预计几分钟，只影响画多长")

    Info: InfoFields = Field(default_factory=InfoFields)

    class ScheduleFields(ConfigGroup):
        Days: list[Weekday] = Field(
            default_factory=lambda: list(_DEFAULT_DAYS),
            description="该队列项允许执行的星期，由 L2 判断是否跳过",
        )

    Schedule: ScheduleFields = Field(default_factory=ScheduleFields)

    @virtual_field("ui.hints")
    def _get_ui_hints(self) -> UiHintsMap:
        """用宿主统一名称补全托管引用标签，兼容插件和存量配置。"""
        from app.models.script_access import entry_name

        hints = super()._get_ui_hints()
        scripts = config_manager.get_collection("ScriptConfig")
        for hint in hints.get("Info", ()):
            if hint["field"] == "ScriptId":
                for option in hint.get("options") or ():
                    uid = option["value"]
                    script = scripts.get(uid)
                    if script is not None:
                        option["label"] = entry_name(script) or uid
        return hints


class TimeSet(DomainEntry):
    "时间设置配置"

    class InfoFields(ConfigGroup):
        Days: list[Weekday] = Field(
            default_factory=lambda: list(_DEFAULT_DAYS),
            description="执行周期",
        )

        Enabled: bool = Field(default_factory=lambda: True, description="是否启用")

        OnceDate: date | None = Field(
            default=None,
            description="只在这一天跑一次；调度照星期触发，跑完或者过期由旁边的清理删掉",
        )

        Time: Annotated[datetime, tz(local_timezone), ui(format="hm")] = Field(
            default_factory=lambda: datetime(2000, 1, 1, tzinfo=local_timezone()),
            description="执行时间",
        )

    Info: Annotated[
        InfoFields, ui(visibility=lambda entry: entry.time_visibility())
    ] = Field(default_factory=InfoFields)

    def time_visibility(self) -> UiVisibility:
        queue = self.parent.parent if self.parent is not None else None
        return (
            UiVisibility.DISABLE
            if isinstance(queue, QueueConfig) and not queue.time_editable
            else UiVisibility.SHOW
        )


_TimeSetEntry = TimeSet
_QueueItemEntry = QueueItem


class QueueConfig(DomainEntry):
    "队列配置"

    class DataFields(ConfigGroup):
        LastStartupTime: Annotated[datetime, tz(local_timezone), ui(format="date")] = (
            Field(
                default_factory=lambda: datetime(2000, 1, 1, tzinfo=local_timezone()),
                description="上次启动时运行时间",
            )
        )

        LastTimedStart: Annotated[datetime, tz(local_timezone), ui(format="hms")] = (
            Field(
                default_factory=lambda: datetime(2000, 1, 1, tzinfo=local_timezone()),
                description="上次受理定时触发的时间，排队等着的先记成原定时刻；用于去重和重开后接着等",
            )
        )

        FromTimeline: bool = Field(
            default=False,
            description="在时间轴上建的；只跑一次的跑完后，单独一块的整条删掉，其余只去掉时间",
        )

        WaitingSeenAt: Annotated[datetime | None, tz(local_timezone)] = Field(
            default=None,
            description="定时到了点、在等前一个跑完的，最近一次还在等的时间",
        )

    Data: Annotated[DataFields, ui(visibility=UiVisibility.HIDE)] = Field(
        default_factory=DataFields
    )

    class InfoFields(ConfigGroup):
        AfterAccomplish: PowerSignal = Field(
            default=PowerSignal.NO_ACTION, description="完成后操作"
        )

        AfterAccomplishDelay: Annotated[
            int, Field(ge=1, le=1440), BeforeValidator(reject_bool_as_int)
        ] = Field(
            default=1,
            description="完成后操作倒计时，单位分钟，最少 1 分钟，不叠加其他等待",
        )

        CycleEnabled: bool = Field(
            default_factory=lambda: False,
            description="是否启用队列循环触发，可与定时和软件启动触发同时启用",
        )

        ExecutionSession: Annotated[
            Literal["main", "desktop"], ui(visibility=UiVisibility.HIDE)
        ] = Field(default="main", description="仅用于迁移旧版队列项的启动位置")

        FollowMinutes: Annotated[
            int, Field(ge=0, le=1440), BeforeValidator(reject_bool_as_int)
        ] = Field(
            default=10,
            description="接在别的队列后面时，等它跑完隔几分钟；0 是紧接着，算同一串",
        )

        FollowQueueId: UUID | None = Field(
            default=None,
            description="接在哪条队列后面；它跑完时打开这一条的循环、排到几分钟后，0 分钟的直接排队等着开",
        )

        IfScriptAfterTask: bool = Field(
            default_factory=lambda: False,
            description="队列级运行后脚本: 运行结束后执行一次, 先于「完成后操作」",
        )

        IfScriptBeforeTask: bool = Field(
            default_factory=lambda: False,
            description="队列级运行前脚本: 每次任务快照开始时执行一次",
        )

        Name: str = Field(default_factory=lambda: "新队列", description="队列名称")

        PausedTriggers: list[PausedTrigger] | None = Field(
            default=None,
            description="在时间轴上停用时记下原来开着的触发方式；定时器不看它，有值就不再接在别的队列后面跑",
        )

        ScriptAfterTask: FilePath = Field(
            default_factory=lambda: None, description="队列运行后脚本路径"
        )

        ScriptBeforeTask: FilePath = Field(
            default_factory=lambda: None, description="队列运行前脚本路径"
        )

        StartUpMode: Literal["Never", "Always", "DailyFirst"] = Field(
            default_factory=lambda: "Never", description="是否在启动时自动运行"
        )

        TimeEnabled: bool = Field(
            default_factory=lambda: False, description="是否启用定时启动"
        )

    Info: InfoFields = Field(default_factory=InfoFields)

    class CycleFields(ConfigGroup):
        IntervalAnchor: Literal["start", "finish"] = Field(
            default="start",
            description="间隔从上次循环受理算起，还是从上次跑完算起；从跑完算的，怎么开的都算",
        )
        IntervalMinutes: Annotated[int, Field(ge=1, le=10080)] = Field(
            default=480, description="队列循环触发间隔，单位分钟"
        )
        LastRunAt: Annotated[
            datetime | None,
            tz(local_timezone),
            ui(format="hms", visibility=UiVisibility.DISABLE),
        ] = Field(
            default=None,
            description="循环计时基准：上次受理触发或重置的时间，按间隔推算下次触发",
        )
        NextRunAt: Annotated[
            Virtual[datetime | None], tz(local_timezone), ui(format="hm")
        ] = Field(
            default=None,
            description="下次循环触发时间，优先取手动指定值，否则按计时基准推算",
        )
        NextRunAtOverride: Annotated[
            datetime | None,
            tz(local_timezone),
            ui(format="hms"),
        ] = Field(
            default=None,
            description="指定的下次循环触发时间，用户指定的或后端排好的；为空时按计时基准和间隔推算",
        )
        ResetTimer: Trigger = Field(
            default=None, description="重置循环计时，将计时基准设为现在并恢复按间隔推算"
        )

    Cycle: Annotated[
        CycleFields, ui(visibility=lambda entry: entry.cycle_visibility())
    ] = Field(default_factory=CycleFields)

    @virtual_field("Cycle.NextRunAt")
    def next_cycle_run(self) -> datetime | None:
        """手动指定值优先；否则按本地分钟推算，不沿用上次触发的秒和微秒。"""
        override = self.Cycle.NextRunAtOverride
        if override is not None:
            return override
        last = self.Cycle.LastRunAt
        return (
            (last + timedelta(minutes=self.Cycle.IntervalMinutes)).replace(
                second=0, microsecond=0
            )
            if last is not None
            else None
        )

    @property
    def time_editable(self) -> bool:
        return self.Info.TimeEnabled or "Time" in (self.Info.PausedTriggers or ())

    def cycle_visibility(self) -> UiVisibility:
        # 停用的只是先关着，间隔照样能改
        return (
            UiVisibility.SHOW
            if self.Info.CycleEnabled or "Cycle" in (self.Info.PausedTriggers or ())
            else UiVisibility.DISABLE
        )

    def advance_cycle_timer(self, now: datetime | None = None) -> None:
        """把计时基准推到 ``now`` 并清空手动值；调用方负责 commit。"""
        self.Cycle.LastRunAt = now or datetime.now().astimezone()
        self.Cycle.NextRunAtOverride = None

    @trigger_field("Cycle.ResetTimer")
    async def reset_cycle_timer(self) -> None:
        self.advance_cycle_timer()
        await self.commit()

    TimeSet: ConfigCollection[_TimeSetEntry] = collection(TimeSet)
    QueueItem: ConfigCollection[_QueueItemEntry] = collection(QueueItem)

    @classmethod
    def normalize_payload(cls, data):
        data = deepcopy(data)
        info_data = data.get("Info")
        if not isinstance(info_data, dict):
            return data
        if parse_legacy_bool(info_data.get("CycleEnabled", False)):
            items = data.get("QueueItem")
            if isinstance(items, dict) and isinstance(items.get("data"), dict):
                # 旧循环项的 Enabled 已移除；按确认迁移为删除禁用项，不能变成默认全跑。
                disabled = {
                    uid
                    for uid, item in items["data"].items()
                    if not parse_legacy_bool(
                        (item.get("Schedule") or {}).get("Enabled", True)
                    )
                }
                items["data"] = {
                    uid: item
                    for uid, item in items["data"].items()
                    if uid not in disabled
                }
                items["order"] = [
                    item
                    for item in items.get("order", [])
                    if item["uid"] not in disabled
                ]
        delay = info_data.get("AfterAccomplishDelay")
        if delay == 0 and not isinstance(delay, bool):
            # 旧值 0 原本进入固定一分钟倒计时；迁为 1 保留该实际等待时间。
            info_data["AfterAccomplishDelay"] = 1
        if "StartUpMode" not in info_data and "StartUpEnabled" in info_data:
            enabled = parse_legacy_bool(info_data["StartUpEnabled"])
            info_data["StartUpMode"] = "Always" if enabled else "Never"
        return data


@TimeSet.connect(group="Info")
@ConfigCollection.connect()
def reject_disabled_time_writes(
    sender: ConfigCollection[TimeSet] | TimeSet, _event: object
) -> None:
    """只拦截运行时写入；禁用队列的历史时间项仍可正常初始化。"""
    collection = sender.parent if isinstance(sender, TimeSet) else sender
    queue = collection.parent if collection is not None else None
    if (
        isinstance(queue, QueueConfig)
        and collection is queue.TimeSet
        and not queue.time_editable
    ):
        raise ValueError("请先启用队列定时设置")


__all__ = ["Webhook", "QueueItem", "TimeSet", "QueueConfig"]
