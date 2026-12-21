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

"""队列计划时刻的展开规则。

定时器的到点判定、提前唤醒和调度时间轴共用这里的展开，保证界面上显示的
计划时刻就是定时器会判定到点的时刻。本模块只读配置，不判定去重、补跑窗口
和派发结果，这些仍由定时器负责。
"""

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from app.models.config import QueueConfig

# 单个队列在一次查询里最多展开的循环次数；循环间隔最短 1 分钟，避免长区间展开过多。
CYCLE_OCCURRENCE_LIMIT = 200


def _slot_time(value: str | time | datetime) -> time | None:
    """定时设置里的时刻按墙钟的时分秒取用；格式不对时返回 None。"""
    try:
        if isinstance(value, datetime):
            return value.time()
        return value if isinstance(value, time) else time.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def wall_key(wall: datetime) -> str:
    """定时班次的标识：本地墙钟的日期与时刻，如 ``2027-03-14T02:30:00``。

    夏令时跳钟时不存在的墙钟（如 02:30）换成真实时刻会和后面的真实班次（03:30）重合，
    所以对账、去重都按这个标识，换出来的时刻只用来排位置。
    """
    return wall.replace(tzinfo=None, fold=0).isoformat(timespec="seconds")


def wall_from_key(key: str) -> datetime:
    return datetime.fromisoformat(key)


def _offset_at(moment: datetime) -> timedelta | None:
    return moment.astimezone().utcoffset()


def wall_instant(wall: datetime) -> datetime:
    """墙钟班次在时间轴上的位置（带本地偏移）。

    - 正常时刻：就是这个墙钟时刻；
    - 秋季回拨重复的一小时：取第一次出现的时刻，与定时器只派发一次的口径一致；
    - 春季跳钟不存在的时刻：取跳钟的那一刻，定时器正是在那时补跑这些班次。
    """
    wall = wall.replace(tzinfo=None, fold=0)
    first = wall.astimezone()
    if first.replace(tzinfo=None) == wall:
        return first
    # 跳钟区间：fold=0 按跳钟前的偏移换算（偏晚），fold=1 按跳钟后的偏移换算（偏早），
    # 跳钟时刻夹在两者之间，按偏移变化二分到秒。
    low = wall.replace(fold=1).astimezone().astimezone(timezone.utc)
    high = first.astimezone(timezone.utc)
    before = _offset_at(low)
    while high - low > timedelta(seconds=1):
        middle = low + (high - low) / 2
        if _offset_at(middle) == before:
            low = middle
        else:
            high = middle
    return high.replace(microsecond=0).astimezone()


def dispatched_instant(wall: datetime, now: datetime) -> datetime:
    """定时器在 ``now`` 派发墙钟班次 ``wall`` 时，它对应的真实计划时刻。

    秋季回拨时同一墙钟出现两次：第一次没赶上（如主机关着）、第二次才派发时取第二次，
    晚开始的分钟数才不会多算一小时。
    """
    instant = wall_instant(wall)
    later = wall.replace(tzinfo=None, fold=1).astimezone()
    if later != instant and later.replace(tzinfo=None) == wall.replace(
        tzinfo=None, fold=0
    ):
        if later <= now:
            return later
    return instant


def timed_slots_in_window(
    prev_wall: datetime, now_wall: datetime, time_str: str | time | datetime
) -> list[datetime]:
    """列出本地墙钟区间 ``(prev_wall, now_wall]`` 内的 ``HH:MM`` 计划时刻。

    计划时刻按本地墙钟日期逐日展开；墙钟回拨（``now_wall <= prev_wall``）时区间为空。
    """

    slot_time = _slot_time(time_str)
    if slot_time is None:
        return []

    slots: list[datetime] = []
    day: date = prev_wall.date()
    while day <= now_wall.date():
        planned = datetime.combine(day, slot_time)
        if prev_wall < planned <= now_wall:
            slots.append(planned)
        day += timedelta(days=1)
    return slots


def iter_timed_slots(
    queue: "QueueConfig", prev_wall: datetime, now_wall: datetime
) -> Iterator[tuple[str, datetime]]:
    """枚举队列已启用定时在墙钟区间 ``(prev_wall, now_wall]`` 内的 (时间槽, 计划时刻)。

    星期按计划时刻所在的本地日期判定；队列未开启定时时不产生任何时刻。
    """

    if not queue.Info.TimeEnabled:
        return
    for time_set_id, time_set in queue.TimeSet.items():
        if not time_set.Info.Enabled:
            continue
        for planned in timed_slots_in_window(prev_wall, now_wall, time_set.Info.Time):
            if planned.strftime("%A") in time_set.Info.Days:
                yield str(time_set_id), planned


def timed_config(queues: Mapping[object, "QueueConfig"]) -> dict[str, list[list]]:
    """各队列此刻生效的定时：队列 ID → [[时分秒, [星期…]], …]，口径同 iter_timed_slots。

    记录器在配置变化时存一份，时间轴据此判断过去某个时刻当时是否排了这一班，
    而不是拿现在的配置倒推。
    """

    config: dict[str, list[list]] = {}
    for uid, queue in queues.items():
        if not queue.Info.TimeEnabled:
            continue
        slots = sorted(
            [slot_time.isoformat(), sorted(time_set.Info.Days)]
            for _, time_set in queue.TimeSet.items()
            if time_set.Info.Enabled
            and (slot_time := _slot_time(time_set.Info.Time)) is not None
        )
        if slots:
            config[str(uid)] = slots
    return config


def timed_config_has(
    config: Mapping[str, list[list]], queue_id: str, planned_wall: str
) -> bool:
    """按当时存下的定时配置，这个队列在墙钟班次 ``planned_wall`` 是否排了一班。"""

    wall = wall_from_key(planned_wall)
    weekday = wall.strftime("%A")
    return any(
        _slot_time(slot) == wall.time() and weekday in days
        for slot, days in config.get(str(queue_id), [])
    )


@dataclass(frozen=True)
class PlannedOccurrence:
    """一次计划触发；``planned_at`` 带本地偏移。"""

    queue_id: str
    reason: Literal["timed", "cycle"]
    planned_at: datetime
    # 定时班次的墙钟标识（见 wall_key）；循环没有，为 None。
    planned_wall: str | None
    time_set_id: str | None
    # 循环第二次起按间隔外推，实际以每次受理时刻为基准，只是估计值。
    estimated: bool
    # 按计划日期的星期不会执行的队列项。
    skipped_item_ids: tuple[str, ...]


def _skipped_items(queue: "QueueConfig", planned: datetime) -> tuple[str, ...]:
    """``planned`` 为墙钟或带偏移的时刻，星期按它的本地日期算。"""
    weekday = planned.strftime("%A")
    return tuple(
        str(item_id)
        for item_id, item in queue.QueueItem.items()
        if weekday not in item.Schedule.Days
    )


def _cycle_times(
    queue: "QueueConfig", start: datetime, end: datetime, now: datetime
) -> tuple[list[tuple[datetime, bool]], bool]:
    """区间 ``[start, end]`` 内的循环时刻与是否被截断。

    上次受理时刻按实际记录列出；下次到期按 ``NextRunAt``，为空或已过期时按现在
    （定时器下一次检查就会触发）；此后按间隔外推。
    """

    if not queue.Info.CycleEnabled:
        return [], False
    times: list[tuple[datetime, bool]] = []
    last = queue.Cycle.LastRunAt
    if last is not None and start <= last.astimezone() <= end:
        times.append((last.astimezone(), False))
    next_run = queue.Cycle.NextRunAt
    upcoming = now if next_run is None or next_run <= now else next_run.astimezone()
    interval = timedelta(minutes=queue.Cycle.IntervalMinutes)
    estimated = False
    if interval <= timedelta(0):
        return times, False
    # 区间在下次到期之后很远时直接跳到区间内的第一次，不逐次外推。
    if upcoming < start:
        upcoming += -((upcoming - start) // interval) * interval
        estimated = True
    while upcoming <= end:
        if upcoming >= start:
            if len(times) >= CYCLE_OCCURRENCE_LIMIT:
                return times, True
            times.append((upcoming, estimated))
        upcoming += interval
        estimated = True
    return times, False


def plan_occurrences(
    queues: Mapping[object, "QueueConfig"],
    start: datetime,
    end: datetime,
    now: datetime,
) -> tuple[list[PlannedOccurrence], bool]:
    """展开各队列在 ``[start, end]`` 内的定时与循环计划，按时间排序。

    参数均为带偏移的时刻；定时按本地墙钟展开，再换回本地偏移。返回值第二项表示
    是否有循环因次数上限被截断。启动时运行没有固定时刻，不在这里展开。
    """

    start_wall = start.astimezone().replace(tzinfo=None)
    end_wall = end.astimezone().replace(tzinfo=None)
    occurrences: list[PlannedOccurrence] = []
    truncated = False
    for uid, queue in queues.items():
        queue_id = str(uid)
        # 区间左端闭合：timed_slots_in_window 是左开区间，往前让出一微秒。
        for time_set_id, planned in iter_timed_slots(
            queue, start_wall - timedelta(microseconds=1), end_wall
        ):
            occurrences.append(
                PlannedOccurrence(
                    queue_id=queue_id,
                    reason="timed",
                    planned_at=wall_instant(planned),
                    planned_wall=wall_key(planned),
                    time_set_id=time_set_id,
                    estimated=False,
                    skipped_item_ids=_skipped_items(queue, planned),
                )
            )
        cycle_times, cut = _cycle_times(queue, start, end, now)
        truncated = truncated or cut
        for planned_at, estimated in cycle_times:
            occurrences.append(
                PlannedOccurrence(
                    queue_id=queue_id,
                    reason="cycle",
                    planned_at=planned_at,
                    planned_wall=None,
                    time_set_id=None,
                    estimated=estimated,
                    skipped_item_ids=_skipped_items(queue, planned_at),
                )
            )
    occurrences.sort(
        key=lambda item: (item.planned_at, item.planned_wall or "", item.queue_id)
    )
    return occurrences, truncated


def past_evidence_occurrences(
    queues: Mapping[object, "QueueConfig"],
    known: Iterable[PlannedOccurrence],
    *,
    plans: Sequence[tuple[datetime, Mapping[str, list[list]]]],
    evidence: Iterable[tuple[str, str, datetime, str | None]],
    start: datetime,
    end: datetime,
    now: datetime,
) -> list[PlannedOccurrence]:
    """过去区间里当时排过、现在的配置却不再展开的定时。

    plan_occurrences 按现在的配置展开；改了定时时间、删掉定时或关掉定时开关之后，
    旧时刻不再出现，库里那几次的没触发记录也就从时间轴和统计里消失。这里补回两类
    有证据的定时时刻，只补到 now 为止，未来仍只按现在的配置：

    - ``plans``：记录器存下的定时配置（按时间排序），在各自生效期间展开的定时；
    - ``evidence``：(队列, 原因, 计划时刻, 墙钟标识)，来自没触发记录和实际运行带着的计划时刻；
      旧记录没有墙钟标识时按计划时刻的本地墙钟算。

    只补定时：循环被挡住或派发出错后计划时刻不变、恢复后照样跑，那条记录只说明
    推迟了，补成计划会被误算成没运行；过去的循环本来也不按配置展开，改配置不会让
    它消失。与 ``known`` 及彼此之间按同一队列、同一时刻去重；已删除的队列不补。

    补回的只有计划时刻：当时各队列项的星期设置没有记录，跳过名单留空，不拿现在的
    设置去套过去的班次（对上的实际运行以运行记录为准）。按墙钟标识去重，跳钟时不存在的
    班次不会和后面换算到同一时刻的真实班次合成一条。
    """

    by_id = {str(uid): queue for uid, queue in queues.items()}
    stop = min(end, now)
    seen = {
        (item.queue_id, item.planned_wall)
        for item in known
        if item.reason == "timed" and item.planned_wall
    }
    added: list[PlannedOccurrence] = []

    def add(queue_id: str, reason: str, planned_at: datetime, wall: str) -> None:
        queue = by_id.get(queue_id)
        if reason != "timed" or queue is None or not start <= planned_at <= stop:
            return
        if (queue_id, wall) in seen:
            return
        seen.add((queue_id, wall))
        added.append(
            PlannedOccurrence(
                queue_id=queue_id,
                reason="timed",
                planned_at=planned_at.astimezone(),
                planned_wall=wall,
                time_set_id=None,
                estimated=False,
                skipped_item_ids=(),
            )
        )

    # 每份配置管到下一份存下之前：[taken_at, 下一份 taken_at)，与按计划时刻找配置的口径一致。
    for index, (taken_at, config) in enumerate(plans):
        low = max(start, taken_at)
        high = (
            min(stop, plans[index + 1][0] - timedelta(microseconds=1))
            if index + 1 < len(plans)
            else stop
        )
        if low > high:
            continue
        low_wall = low.astimezone().replace(tzinfo=None) - timedelta(microseconds=1)
        high_wall = high.astimezone().replace(tzinfo=None)
        for queue_id, slots in config.items():
            for slot, days in slots:
                for planned in timed_slots_in_window(low_wall, high_wall, slot):
                    if planned.strftime("%A") in days:
                        add(
                            str(queue_id),
                            "timed",
                            wall_instant(planned),
                            wall_key(planned),
                        )

    for queue_id, reason, planned_at, wall in evidence:
        add(
            str(queue_id),
            reason,
            planned_at,
            wall or wall_key(planned_at.astimezone()),
        )

    added.sort(
        key=lambda item: (item.planned_at, item.planned_wall or "", item.queue_id)
    )
    return added


def _offset_minutes(moment: datetime) -> int:
    offset = moment.astimezone().utcoffset()
    return int(offset.total_seconds() // 60) if offset else 0


def host_offsets(
    start: datetime,
    end: datetime,
    offset_of: Callable[[datetime], int] = _offset_minutes,
) -> list[tuple[datetime, int]]:
    """区间内主机本地时区相对 UTC 的偏移（分钟）及其生效时刻，第一项从 start 起。

    逐小时取样，偏移变了（夏令时切换）就二分到秒，界面据此按每个时刻当时的偏移排位置。
    """

    cursor = start.astimezone(timezone.utc)
    stop = end.astimezone(timezone.utc)
    result = [(cursor, offset_of(cursor))]
    while cursor < stop:
        step = min(cursor + timedelta(hours=1), stop)
        if offset_of(step) != result[-1][1]:
            low, high = cursor, step
            while high - low > timedelta(seconds=1):
                middle = low + (high - low) / 2
                if offset_of(middle) == result[-1][1]:
                    low = middle
                else:
                    high = middle
            moment = high.replace(microsecond=0)
            if offset_of(moment) != result[-1][1]:
                moment = high
            result.append((moment, offset_of(moment)))
        cursor = step
    return result


__all__ = [
    "CYCLE_OCCURRENCE_LIMIT",
    "PlannedOccurrence",
    "dispatched_instant",
    "host_offsets",
    "iter_timed_slots",
    "plan_occurrences",
    "timed_slots_in_window",
    "wall_instant",
    "wall_key",
]
