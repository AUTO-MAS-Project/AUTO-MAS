"""每个输入源独立解析事件时钟。采集时刻只用于展示，不进入配对。"""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import NamedTuple
from zoneinfo import ZoneInfo

from .contracts import TimeSpec
from .observation import Node, NodeMeta

_LATE_WINDOW = timedelta(minutes=5)


class EventTime(NamedTuple):
    value: float | None
    inline: bool = False


def elapsed_ms(start: EventTime, end: EventTime) -> int | None:
    if start.value is None or end.value is None or start.inline != end.inline:
        return None
    if end.value < start.value:
        return None
    return round((end.value - start.value) * 1000)


class EventClock:
    def __init__(self, spec: TimeSpec):
        self.spec = spec
        self.pattern = re.compile(spec.pattern)
        self.zone = ZoneInfo(spec.timezone) if spec.timezone else None
        directives = set(re.findall(r"%([A-Za-z])", spec.format.replace("%%", "")))
        self.has_year = bool(directives.intersection("yYGcx"))
        self.has_calendar = bool(directives.intersection("mbBdj"))
        self.day = spec.anchor_date
        self.last: datetime | None = None

    def parse(self, line: str) -> EventTime:
        match = self.pattern.search(line)
        if not match or not (stamp := match.group("ts")):
            return EventTime(None)
        try:
            if not self.has_year and self.day is None:
                return EventTime(None)
            if not self.has_year and self.has_calendar and self.day is not None:
                # 月日格式需要锚点年份，直接用默认的 1900 年会误拒绝闰日。
                year = self.day.year
                fmt = "%Y " + self.spec.format
                value = datetime.strptime(f"{year:04d} {stamp}", fmt)
                # 只在明显跨年时推进，普通乱序保留原年。按新年份重解年内日序。
                if self.spec.rollover and self.last is not None:
                    if self.last - value > timedelta(days=180):
                        value = datetime.strptime(f"{year + 1:04d} {stamp}", fmt)
                    elif (
                        self.spec.anchor_date is not None
                        and year > self.spec.anchor_date.year
                        and value - self.last > timedelta(days=180)
                    ):
                        # 去年不一定有同一个月日（例如闰日），此时仍采用今年的合法值。
                        try:
                            previous = datetime.strptime(f"{year - 1:04d} {stamp}", fmt)
                        except ValueError:
                            pass
                        else:
                            if timedelta(0) < self.last - previous <= _LATE_WINDOW:
                                value = previous
            else:
                value = datetime.strptime(stamp, self.spec.format)
            if not self.has_year and not self.has_calendar and self.day is not None:
                value = datetime.combine(self.day, value.timetz())
                if self.spec.rollover and self.last is not None:
                    if self.last - value > timedelta(hours=12):
                        value += timedelta(days=1)
                    elif (
                        self.spec.anchor_date is not None
                        and self.day > self.spec.anchor_date
                    ):
                        previous = value - timedelta(days=1)
                        if timedelta(0) < self.last - previous <= _LATE_WINDOW:
                            value = previous
            # 有显式 UTC 偏移时尊重行内偏移，否则采用声明时区或本机时区。
            localized = value if value.tzinfo else value.replace(tzinfo=self.zone)
            seconds = localized.timestamp()
            datetime.fromtimestamp(seconds)
        except (ValueError, OverflowError, OSError, TypeError):
            return EventTime(None)
        # 迟到的节点用自身的事件时间配对，但不回拨后续行的日期基准。
        if self.last is None or value > self.last:
            self.last = value
            self.day = value.date()
        return EventTime(seconds, True)


@dataclass(frozen=True)
class Occurrence:
    number: int = 1
    start: EventTime | None = None
    closed: bool = False
    withdrawn: bool = False
    item_key: str | None = None

    def observe(
        self, node: Node, meta: NodeMeta, event: EventTime, *, window: bool
    ) -> tuple["Occurrence", NodeMeta]:
        # 终态的后续修订仍属于同一次执行，只有重新开始才计下一次。
        reopening = not node.withdrawn and (
            self.withdrawn or (self.closed and (node.status == "running" or window))
        )
        current = Occurrence(self.number + 1) if reopening else self
        start = current.start
        closed = current.closed
        item_key = meta.item_key or current.item_key
        if current.item_key and meta.item_key and current.item_key != meta.item_key:
            # 同一次执行重绑配置项时，不能把旧项的起点算到新项。
            meta = meta.model_copy(update={"uncertain": True})
            start = None
        if node.status == "running" and start is None and not meta.forced_window:
            # 即使第一行没有时间，也不能用后续进度刷新冒充起点。
            start = event
        if node.status in ("success", "skipped", "failed", "exception"):
            if not window and start is not None and meta.duration_ms is None:
                elapsed = elapsed_ms(start, event)
                if elapsed is not None:
                    meta = meta.model_copy(
                        update={"duration_ms": elapsed, "duration_source": "event"}
                    )
            start, closed = None, True
        if node.withdrawn or meta.forced_window:
            start, closed = None, True
        return (
            Occurrence(current.number, start, closed, node.withdrawn, item_key),
            meta.model_copy(
                update={"occurrence": current.number, "item_key": item_key}
            ),
        )
