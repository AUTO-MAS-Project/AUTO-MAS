"""原生唤醒计划的日期相位、任务分组和对账不接触真实 Windows 任务。"""

from datetime import date, timedelta
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from app.utils.windows import startup

NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}


@pytest.fixture
def task_store(monkeypatch):
    tasks: dict[str, bytes] = {}

    async def list_tasks(prefix):
        return {name for name in tasks if name.startswith(prefix)}

    async def register_task(name, definition):
        tasks[name] = ET.tostring(definition)

    async def delete_task(name):
        del tasks[name]

    monkeypatch.setattr(startup, "list_tasks", list_tasks)
    monkeypatch.setattr(startup, "register_task", register_task)
    monkeypatch.setattr(startup, "delete_task", delete_task)
    return tasks


async def _sync(*, executable=Path("install/AUTO-MAS.exe"), times=(), **kwargs):
    await startup.sync_wakeup(
        executable=executable,
        times=times,
        name_prefix="AUTO_MAS_WAKE",
        description="唤醒",
        arguments="--timer",
        **kwargs,
    )


@pytest.mark.asyncio
async def test_calendar_xml_keeps_local_anchor_and_native_interval(task_store):
    calendar_times = (
        (date(2027, 1, 1), 365, 0, 0),
        (date(2026, 12, 31), 2, 23, 55),
        (date(2026, 12, 31), 2, 23, 55),
        (date(2027, 1, 1), 1, 8, 0),
    )
    await _sync(calendar_times=calendar_times)

    assert len(task_store) == 1
    task = ET.fromstring(next(iter(task_store.values())))
    triggers = task.findall("t:Triggers/t:CalendarTrigger", NS)
    assert [
        (
            trigger.findtext("t:StartBoundary", namespaces=NS),
            trigger.findtext("t:ScheduleByDay/t:DaysInterval", namespaces=NS),
        )
        for trigger in triggers
    ] == [
        ("2026-12-31T23:55:00", "2"),
        ("2027-01-01T08:00:00", "1"),
        ("2027-01-01T00:00:00", "365"),
    ]
    assert not task.findall(".//t:ScheduleByWeek", NS)
    assert task.findtext("t:Settings/t:WakeToRun", namespaces=NS) == "true"
    assert task.findtext("t:Settings/t:StartWhenAvailable", namespaces=NS) == "false"


@pytest.mark.asyncio
async def test_weekly_call_without_calendar_times_keeps_weekday_grouping(task_store):
    await _sync(times=((6, 8, 30), (0, 8, 30), (0, 8, 30)))

    task = ET.fromstring(next(iter(task_store.values())))
    triggers = task.findall("t:Triggers/t:CalendarTrigger", NS)
    assert len(triggers) == 1
    trigger = triggers[0]
    assert trigger.findtext("t:StartBoundary", namespaces=NS) == "2000-01-03T08:30:00"
    assert trigger.findtext("t:ScheduleByWeek/t:WeeksInterval", namespaces=NS) == "1"
    days = trigger.find("t:ScheduleByWeek/t:DaysOfWeek", NS)
    assert days is not None
    assert [day.tag.rsplit("}", 1)[-1] for day in days] == ["Monday", "Sunday"]
    assert not trigger.findall("t:ScheduleByDay", NS)


@pytest.mark.asyncio
async def test_mixed_plan_groups_idempotently_and_cleans_only_this_install(task_store):
    other_install = Path("another-install/AUTO-MAS.exe")
    await _sync(executable=other_install, times=((1, 9, 0),))
    other_tasks = dict(task_store)
    calendar_times = tuple(
        (date(2026, 12, 31) + timedelta(days=index), 2, 23, 55) for index in range(49)
    )
    times = ((0, 8, 30),)
    await _sync(times=times, calendar_times=calendar_times)

    own_tasks = {
        name: xml for name, xml in task_store.items() if name not in other_tasks
    }
    assert sorted(
        len(ET.fromstring(xml).findall("t:Triggers/t:CalendarTrigger", NS))
        for xml in own_tasks.values()
    ) == [2, 48]
    snapshot = dict(task_store)
    await _sync(times=times, calendar_times=tuple(reversed(calendar_times)))
    assert task_store == snapshot

    await _sync(times=times)
    assert len(task_store) == len(other_tasks) + 1
    assert all(task_store[name] == xml for name, xml in other_tasks.items())
    remaining = next(xml for name, xml in task_store.items() if name not in other_tasks)
    assert (
        len(ET.fromstring(remaining).findall("t:Triggers/t:CalendarTrigger", NS)) == 1
    )

    await _sync()
    assert task_store == other_tasks


@pytest.mark.asyncio
@pytest.mark.parametrize("interval", [0, 366])
async def test_invalid_native_interval_preserves_existing_tasks(task_store, interval):
    await _sync(times=((0, 8, 30),))
    snapshot = dict(task_store)
    with pytest.raises(ValueError, match="365"):
        await _sync(calendar_times=((date(2026, 12, 31), interval, 8, 30),))
    assert task_store == snapshot
