"""从 L1 正式受理入口验证本轮范围、临时请求原子性和普通定时队列的区别。"""

import asyncio
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from app.config import ConfigCollection, config_manager
from app.core import Config
from app.execution_session import ExecutionSessionSpec
from app.models.config import QueueConfig, ScriptEntry
from app.models.config.queue import QueueItem
from app.models.task import TaskItem, TaskMode, TaskTriggerReason
from tests.support.scheduler import scheduler as scheduler
from tests.support.session_admission import (
    mock_adapter_capability,
    mock_session_catalog,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("off_day", [True, False], ids=["off-day", "accounts-deleted"])
async def test_skipped_sealed_item_does_not_reject_normal_queue(
    scheduler, monkeypatch, off_day
):
    manager, _, queues, sid = scheduler
    catalog = mock_session_catalog(monkeypatch)
    qid = queues.add(QueueConfig)
    await queues.commit()
    items = queues[qid].QueueItem
    items.add(QueueItem, payload={"Info": {"ScriptId": str(sid)}})
    items.add(
        QueueItem,
        payload={
            "Info": {
                "ScriptId": str(sid),
                "ExecutionSession": "child_session",
                "UserIds": None if off_day else [str(uuid4())],
            },
            **({"Schedule": {"Days": []}} if off_day else {}),
        },
    )
    await items.commit()

    with catalog.seal(ExecutionSessionSpec.resolve("child_session")):
        uid = await manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(qid)}})
        run = manager.task_handler[uid]
        await asyncio.wait_for(run.accomplish.wait(), 4)
    assert [item.status for item in run.task_info.script_list] == ["完成", "跳过"]


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["none-left", "new-active-row"])
async def test_temporary_scope_changed_before_acceptance_does_not_allocate_a_task(
    scheduler, monkeypatch, scope
):
    from app.task.script_expander import ScriptExpander

    manager, _, queues, _ = scheduler
    mock_session_catalog(monkeypatch)
    mock_adapter_capability(monkeypatch)
    monkeypatch.setattr(ScriptExpander, "_run_script", AsyncMock())
    scripts = ConfigCollection.build([ScriptEntry])
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    monkeypatch.setitem(config_manager._collections, "ScriptConfig", scripts)
    await scripts.activate()
    sid = scripts.add(ScriptEntry)
    await scripts.commit()
    qid = queues.add(QueueConfig)
    await queues.commit()
    queue = queues[qid]
    items = queue.QueueItem
    selected = items.add(
        QueueItem,
        payload={
            "Info": {"ScriptId": str(sid)},
            **({"Schedule": {"Days": []}} if scope == "none-left" else {}),
        },
    )
    if scope == "new-active-row":
        items.add(QueueItem, payload={"Info": {"ScriptId": str(sid)}})
    await items.commit()
    build = Mock(wraps=TaskItem.build)
    monkeypatch.setattr(TaskItem, "build", build)
    clock_before = queue.Data.LastTimedStart
    with pytest.raises(ValueError, match="本轮队列项已变化"):
        await manager.start(
            TaskMode.AUTO_PROXY,
            {0: {"uid": str(qid), "children": {0: {"uid": str(selected)}}}},
            trigger=TaskTriggerReason.TIMED,
            temporary_sessions={
                selected: (sid, ExecutionSessionSpec.resolve("local_user:a"))
            },
        )
    assert not build.called
    assert manager.idle and not manager.task_handler and not manager.task_info
    assert queue.Data.LastTimedStart == clock_before
