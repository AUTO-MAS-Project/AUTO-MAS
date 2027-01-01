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
from datetime import date, datetime, time, timedelta, timezone
from typing import Annotated, ClassVar, Literal
from uuid import UUID

from pydantic import BeforeValidator, Field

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


def _calendar_date(value: object) -> date:
    """日历锚点只接收日期，拒绝时间戳、布尔值及带时间的输入。"""
    if type(value) is date:
        return value
    if isinstance(value, str):
        try:
            parsed = date.fromisoformat(value)
            if parsed.isoformat() == value:
                return parsed
        except ValueError:
            pass
    raise ValueError("起始日期必须为 YYYY-MM-DD 格式的有效日期")


def _local_schedule_datetime(planned: datetime) -> datetime:
    """使用目标日的本地规则；春季缺失钟点与定时器一样在跳表后补跑。"""
    local = planned.astimezone()
    # naive.astimezone() 对不存在的钟点可能向前或向后归一化，均不代表
    # 定时器跨过该钟点时的实际补跑时刻。推进到第一个存在的本地分钟。
    while local.replace(tzinfo=None) != planned:
        planned = planned.replace(second=0, microsecond=0) + timedelta(minutes=1)
        local = planned.astimezone()
    return local


def _calendar_time(value: object) -> time:
    """日历钟点不关联日期或偏移，避免完整 datetime 的 UTC 归一改变钟点。"""
    if isinstance(value, str):
        try:
            value = time.fromisoformat(value)
        except ValueError:
            pass
    if isinstance(value, time) and value.tzinfo is None:
        return value
    raise ValueError("执行钟点必须为不带时区的有效本地时间")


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
        schedule_type: Literal["weekly", "calendar_interval"] = Field(
            default="weekly", description="定时类型：每周或按日历间隔天数"
        )
        start_date: Annotated[date, BeforeValidator(_calendar_date)] = Field(
            default_factory=date.today, description="日历定时起始日期，当天为第一次执行"
        )
        interval_days: Annotated[int, Field(strict=True, ge=1, le=365)] = Field(
            default=2, description="日历定时间隔天数，按本地日期计算"
        )
        local_time: Annotated[time, BeforeValidator(_calendar_time)] | None = Field(
            default=None,
            description="日历定时的本地钟点，不带日期或时区；空值兼容旧配置的 Time",
        )
        next_run_at: Annotated[
            Virtual[datetime | None],
            tz(local_timezone),
            ui(visibility=UiVisibility.DISABLE),
        ] = Field(default=None, description="下一次定时执行的完整日期时间")

        Days: list[Weekday] = Field(
            default_factory=lambda: list(_DEFAULT_DAYS),
            description="执行周期",
        )

        Enabled: bool = Field(default_factory=lambda: True, description="是否启用")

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
            if isinstance(queue, QueueConfig) and not queue.Info.TimeEnabled
            else UiVisibility.SHOW
        )

    def matches_date(self, day: date) -> bool:
        """日历间隔以起始日为固定锚点，重启、跨月和夏令时均不移动锚点。"""
        if self.Info.schedule_type == "calendar_interval":
            elapsed = (day - self.Info.start_date).days
            return elapsed >= 0 and elapsed % self.Info.interval_days == 0
        return day.strftime("%A") in self.Info.Days

    def scheduled_time(self) -> time:
        """统一预告、实际派发与唤醒使用的钟点；每周定时保留原 Time 语义。"""
        if (
            self.Info.schedule_type == "calendar_interval"
            and self.Info.local_time is not None
        ):
            return self.Info.local_time
        return self.Info.Time.time()

    def next_run_after(self, now: datetime) -> datetime | None:
        """只计算未来排期供界面展示；受理去重仍由定时器独立处理。"""
        queue = self.parent.parent if self.parent is not None else None
        if not self.Info.Enabled or (
            isinstance(queue, QueueConfig) and not queue.Info.TimeEnabled
        ):
            return None
        now_local = now.astimezone()
        now_wall = now_local.replace(tzinfo=None)
        now_utc = now_local.astimezone(timezone.utc)
        day = now_wall.date()
        if self.Info.schedule_type == "calendar_interval":
            start = self.Info.start_date
            elapsed = max(0, (day - start).days)
            step = self.Info.interval_days
            ordinal = start.toordinal() + ((elapsed + step - 1) // step) * step
            if ordinal > date.max.toordinal():
                return None
            while ordinal <= date.max.toordinal():
                planned = _local_schedule_datetime(
                    datetime.combine(date.fromordinal(ordinal), self.scheduled_time())
                )
                # 秋季重复钟点只排一次；第二遍墙钟尚未到点时，第一遍的
                # 同名钟点也已经过去，不能作为下一次执行时间返回。
                if planned.astimezone(timezone.utc) > now_utc:
                    return planned
                ordinal += step
            return None
        for offset in range(8):
            ordinal = day.toordinal() + offset
            if ordinal > date.max.toordinal():
                return None
            candidate = date.fromordinal(ordinal)
            if self.matches_date(candidate):
                planned = _local_schedule_datetime(
                    datetime.combine(candidate, self.scheduled_time())
                )
                if planned.astimezone(timezone.utc) > now_utc:
                    return planned
        return None

    @virtual_field("Info.next_run_at")
    def next_timed_run(self) -> datetime | None:
        return self.next_run_after(datetime.now().astimezone())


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
                description="L1 上次成功受理定时触发的时间，仅用于定时去重",
            )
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

        IfScriptAfterTask: bool = Field(
            default_factory=lambda: False,
            description="队列级运行后脚本: 运行结束后执行一次, 先于「完成后操作」",
        )

        IfScriptBeforeTask: bool = Field(
            default_factory=lambda: False,
            description="队列级运行前脚本: 每次任务快照开始时执行一次",
        )

        Name: str = Field(default_factory=lambda: "新队列", description="队列名称")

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
            description="手动指定的下次循环触发时间；为空时按计时基准和间隔推算",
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

    def cycle_visibility(self) -> UiVisibility:
        return UiVisibility.SHOW if self.Info.CycleEnabled else UiVisibility.DISABLE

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
        and not queue.Info.TimeEnabled
    ):
        raise ValueError("请先启用队列定时设置")


__all__ = ["Webhook", "QueueItem", "TimeSet", "QueueConfig"]
