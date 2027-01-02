import hashlib
import os
from collections import defaultdict
from datetime import date
from pathlib import Path
from xml.etree import ElementTree as ET

from .scheduled_task import (
    delete_task,
    list_tasks,
    register_task,
    task_definition,
    task_exists,
)


def _powershell_path(path: Path | str) -> str:
    """保留 PowerShell 引号及任务计划会展开的百分号。"""
    literal = str(path)
    for quote in "'\u2018\u2019\u201a\u201b":
        literal = literal.replace(quote, quote * 2)
    return "('" + literal.replace("%", "' + [char]37 + '") + "')"


supported = True


async def set_enabled(
    enabled: bool,
    *,
    executable: Path,
    name: str,
    description: str,
    arguments: str,
    delay_minutes: int = 0,
) -> None:
    if enabled:
        trigger = ET.Element("LogonTrigger")
        ET.SubElement(trigger, "Enabled").text = "true"
        if delay_minutes:
            ET.SubElement(trigger, "Delay").text = f"PT{delay_minutes}M"
        await register_task(
            name,
            task_definition(
                name=name,
                description=description,
                executable=executable,
                arguments=arguments,
                triggers=[trigger],
                wake_to_run=False,
            ),
        )
    elif await is_enabled(name=name):
        await delete_task(name)


async def is_enabled(*, name: str) -> bool:
    return await task_exists(name)


async def sync_wakeup(
    *,
    executable: Path,
    times: tuple[tuple[int, int, int], ...],
    name_prefix: str,
    description: str,
    arguments: str,
    calendar_times: tuple[tuple[date, int, int, int], ...] = (),
) -> None:
    """按本地星期或锚点日期的日历间隔对账，空计划移除本安装的任务。"""
    if any(not 1 <= interval <= 365 for _, interval, _, _ in calendar_times):
        raise ValueError("日历唤醒间隔必须在 1 到 365 天之间")
    identifier = hashlib.sha256(
        str(executable.resolve()).casefold().encode()
    ).hexdigest()[:12]
    prefix = f"{name_prefix}_{identifier}_"
    existing = await list_tasks(prefix)
    days_by_time: dict[tuple[int, int], set[int]] = defaultdict(set)
    for weekday, hour, minute in times:
        days_by_time[hour, minute].add(weekday)

    triggers = []
    weekday_names = (
        "Monday",
        "Tuesday",
        "Wednesday",
        "Thursday",
        "Friday",
        "Saturday",
        "Sunday",
    )
    for (hour, minute), days in sorted(days_by_time.items()):
        trigger = ET.Element("CalendarTrigger")
        ET.SubElement(
            trigger, "StartBoundary"
        ).text = f"2000-01-03T{hour:02}:{minute:02}:00"
        ET.SubElement(trigger, "Enabled").text = "true"
        weekly = ET.SubElement(trigger, "ScheduleByWeek")
        ET.SubElement(weekly, "WeeksInterval").text = "1"
        weekdays = ET.SubElement(weekly, "DaysOfWeek")
        for day in sorted(days):
            ET.SubElement(weekdays, weekday_names[day])
        triggers.append(trigger)

    # 锚点与时分由调用方提前换算为唤醒时间，使用无时区的当地墙钟时间。
    # 原生日历触发器保留跨月、跨年的间隔相位，无需展开成每天或星期计划。
    for anchor, interval, hour, minute in sorted(set(calendar_times)):
        trigger = ET.Element("CalendarTrigger")
        ET.SubElement(
            trigger, "StartBoundary"
        ).text = f"{anchor.isoformat()}T{hour:02}:{minute:02}:00"
        ET.SubElement(trigger, "Enabled").text = "true"
        daily = ET.SubElement(trigger, "ScheduleByDay")
        ET.SubElement(daily, "DaysInterval").text = str(interval)
        triggers.append(trigger)

    # 通过短暂启动器拉起 GUI；等待定时期间由 GUI 自己申请保活。
    script = (
        "$ErrorActionPreference = 'Stop'; "
        f"Start-Process -FilePath {_powershell_path(executable)} "
        f"-WorkingDirectory {_powershell_path(executable.parent)} "
        f"-ArgumentList {_powershell_path(arguments)} -WindowStyle Hidden"
    )
    powershell = (
        Path(os.environ.get("SystemRoot", "C:/Windows"))
        / "System32/WindowsPowerShell/v1.0/powershell.exe"
    )
    desired = set()
    # 隐藏窗口与编码命令组合可能被拒绝；保留可读命令和隐藏启动。
    # Windows 每条任务最多 48 个触发器；时间项较多时继续分组，不丢失定时。
    for index in range(0, len(triggers), 48):
        name = f"{prefix}{index // 48}"
        await register_task(
            name,
            task_definition(
                name=name,
                description=description,
                executable=powershell,
                arguments=f'-NoLogo -NoProfile -NonInteractive -WindowStyle Hidden -Command "{script}"',
                triggers=triggers[index : index + 48],
                wake_to_run=True,
            ),
        )
        desired.add(name)
    for name in existing - desired:
        await delete_task(name)
