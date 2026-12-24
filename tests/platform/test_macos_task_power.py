import asyncio
import sys
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from app.models.task import TaskItem, TaskMode
from app.task.script_expander import ScriptExpander
from app.utils.macos import power


@pytest.mark.asyncio
async def test_mac_idle_hold_follows_each_running_task_through_finalization(
    monkeypatch,
):
    monkeypatch.setattr(sys, "platform", "darwin")
    held = set()

    @contextmanager
    def hold():
        token = object()
        held.add(token)
        try:
            yield
        finally:
            held.remove(token)

    monkeypatch.setattr(power, "prevent_idle_sleep", hold)
    gates = {}
    started = {}
    finished = []

    async def run_task(self):
        started[self].set()
        await gates[self].wait()
        if self.failing:
            raise ValueError("offline fixture")

    async def finalize(self):
        finished.append((self, len(held)))

    monkeypatch.setattr(ScriptExpander, "main_task", run_task)
    monkeypatch.setattr(ScriptExpander, "final_task", finalize)
    manager = SimpleNamespace(manager_factories={})
    tasks = []
    for mode, failing in [
        (TaskMode.AUTO_PROXY, False),
        (TaskMode.AUTO_PROXY, True),
        (TaskMode.SCRIPT_VIEW, False),
        (TaskMode.SCRIPT_CONFIG, False),
    ]:
        info = TaskItem.build(payload={"info": {"mode": mode}})
        await info.activate()
        run = ScriptExpander(info, manager)
        run.failing = failing
        started[run], gates[run] = asyncio.Event(), asyncio.Event()
        tasks.append((run, asyncio.create_task(run.run())))
    await asyncio.gather(*(event.wait() for event in started.values()))
    assert len(held) == 2
    account, failing, view, config = tasks
    for run, task in [view, config]:
        gates[run].set()
        await task
        assert len(held) == 2
    account[1].cancel()
    with pytest.raises(asyncio.CancelledError):
        await account[1]
    assert len(held) == 1
    gates[failing[0]].set()
    await failing[1]
    assert isinstance(failing[0].error, ValueError)
    assert not held
    assert finished == [
        (view[0], 2),
        (config[0], 2),
        (account[0], 2),
        (failing[0], 1),
    ]
