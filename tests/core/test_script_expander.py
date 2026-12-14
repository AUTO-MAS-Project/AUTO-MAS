"""队列附加脚本的主桌面显示保护。"""

import asyncio
from unittest.mock import AsyncMock

import pytest

from app.config import ConfigCollection, config_manager
from app.core import Config, desktop_guard
from app.models.config import QueueConfig, QueueItem, ScriptEntry
from app.models.task import TaskMode
from app.task.script_expander import ScriptExpander
from tests.support.scheduler import scheduler as scheduler


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [None, "before", "after"])
async def test_child_queue_prepares_and_protects_main_desktop(
    scheduler, monkeypatch, tmp_path, extra
):
    manager, _, queues, _ = scheduler
    monkeypatch.setattr("app.core.TaskManager", manager)
    scripts = ConfigCollection.build([ScriptEntry])
    monkeypatch.setitem(config_manager._collections, "ScriptConfig", scripts)
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    await scripts.activate()
    sid = scripts.add(
        ScriptEntry, payload={"execution_session": {"target": "child_session"}}
    )
    await scripts.commit()
    execution = {}
    path = tmp_path / "extra.py"
    if extra:
        path.touch()
        field = "Before" if extra == "before" else "After"
        execution = {f"IfScript{field}Task": True, f"Script{field}Task": path}
    qid = queues.add(QueueConfig, payload={"Info": execution})
    await queues.commit()
    items = queues[qid].QueueItem
    items.add(QueueItem, payload={"Info": {"ScriptId": str(sid)}})
    await items.commit()
    ensure = AsyncMock()
    monkeypatch.setattr(desktop_guard, "ensure_desktop_available", ensure)
    stages = []

    async def run_extra(actual_path, label):
        assert actual_path == path
        assert desktop_guard._task_running() is True
        stages.append(extra)

    async def run_child(self, script):
        assert script.info.execution_session.kind == "child_session"
        assert desktop_guard._task_running() is False
        stages.append("child")

    monkeypatch.setattr("app.task.script_expander.execute_script_task", run_extra)
    monkeypatch.setattr(ScriptExpander, "_run_script", run_child)
    uid = await manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(qid)}})
    run = manager.task_handler[uid]
    await asyncio.wait_for(run.accomplish.wait(), 3)
    assert run.task_info.status == "success"
    assert stages == (
        ["before", "child"]
        if extra == "before"
        else ["child", "after"]
        if extra == "after"
        else ["child"]
    )
    assert desktop_guard._task_running() is False
    assert ensure.await_count == int(extra is not None)


@pytest.mark.asyncio
@pytest.mark.parametrize("cancelled", [False, True])
async def test_extra_script_clears_desktop_protection_on_failure(
    scheduler, monkeypatch, tmp_path, cancelled
):
    from app.models.task import TaskItem

    manager = scheduler[0]
    monkeypatch.setattr("app.core.TaskManager", manager)
    info = TaskItem.build()
    await info.activate()
    run = ScriptExpander(info, manager)
    manager._running[info.task_id] = run

    async def fail(*args):
        assert desktop_guard._task_running() is True
        raise asyncio.CancelledError if cancelled else RuntimeError("脚本失败")

    monkeypatch.setattr("app.task.script_expander.execute_script_task", fail)
    try:
        with pytest.raises(asyncio.CancelledError if cancelled else RuntimeError):
            await run._run_extra_script(tmp_path / "extra.py", "队列运行前脚本")
        assert desktop_guard._task_running() is False
    finally:
        manager._running.pop(info.task_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["success", "error", "cancel", "stopping"])
async def test_child_prepare_runs_on_host_under_script_lock_and_process_scope(
    scheduler, monkeypatch, outcome
):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from unittest.mock import Mock

    from app.core import Plugin
    from app.execution_session import ExecutionSessionSpec
    from app.models.config import UserEntry
    from app.plugin.base.script import ScriptTypeDecl
    from app.task.user_expander import UserExpander
    from app.utils.common.process.scope import current_process_scope
    from tests.support.scheduler import create_runtime_tree

    manager = scheduler[0]
    scripts = ConfigCollection.build([ScriptEntry])
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    monkeypatch.setitem(config_manager._collections, "ScriptConfig", scripts)
    await scripts.activate()
    sid = scripts.add(ScriptEntry)
    await scripts.commit()
    entry = scripts[sid]
    info, script, _ = await create_runtime_tree(script_id=str(sid))
    script.info.execution_session = ExecutionSessionSpec.resolve("child_session")
    await script.commit()
    run = ScriptExpander(info, manager)
    manager.plugin_expander = Mock()
    lease = SimpleNamespace(release=Mock())
    monkeypatch.setattr(
        "app.task.script_expander.sessions.acquire_session_lease",
        AsyncMock(return_value=lease),
    )
    monkeypatch.setattr(run._prefetch, "prepare", AsyncMock(return_value={}))
    stages, scopes = [], []

    async def prepare(actual_script, actual_entry):
        assert actual_script is script and actual_entry is entry
        assert entry.is_locked
        scope = current_process_scope.get()
        assert scope is run._plugin_process_scope
        assert not scope.finished.is_set()
        scopes.append(scope)
        stages.append("prepare")
        if outcome == "error":
            raise RuntimeError("prepare failed")
        if outcome == "cancel":
            raise asyncio.CancelledError
        if outcome == "stopping":
            # stop() marks cancelled before waiting for stop checks; the hook
            # can finish during that wait without allowing another dispatch.
            run.cancelled = True
            await scope.run_checks()

    async def remote(*args):
        assert entry.is_locked
        assert current_process_scope.get() is scopes[0]
        stages.append("remote")

    decl = ScriptTypeDecl(
        ScriptEntry,
        UserEntry,
        UserExpander,
        execution_session_check=lambda *_: None,
        execution_session_prepare=prepare,
    )
    monkeypatch.setattr(
        Plugin, "execution_adapter", lambda _: nullcontext((decl, "test"))
    )
    monkeypatch.setattr("app.task.script_expander.run_remote_script", remote)
    if outcome in ("cancel", "stopping"):
        with pytest.raises(asyncio.CancelledError):
            await run._run_script(script)
    else:
        await run._run_script(script)
    assert stages == (["prepare", "remote"] if outcome == "success" else ["prepare"])
    assert scopes[0].closed and scopes[0].finished.is_set()
    assert run._plugin_process_scope is None
    assert current_process_scope.get() is None
    assert not entry.is_locked
    lease.release.assert_called_once()
    if outcome == 'error':
        assert script.status == '异常'
