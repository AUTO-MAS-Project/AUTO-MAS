"""非主桌面运行只在已通过锁内复检时进入准备；插件保护覆盖整个运行。"""

import asyncio
from contextlib import contextmanager
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.config import ConfigCollection, config_manager
from app.core import Config, Plugin
from app.execution_session import ExecutionSessionSpec
from app.execution_session.admission import query_task_reason
from app.models.config import ScriptEntry, UserEntry
from app.plugin.base.script import ScriptTypeDecl
from app.plugin.calls import CallGate
from app.task.script_expander import ScriptExpander
from app.task.user_expander import UserExpander
from tests.support.scheduler import create_runtime_tree
from tests.support.scheduler import scheduler as scheduler


@pytest.mark.asyncio
async def test_cancelled_thread_probe_holds_adapter_until_exit(scheduler, monkeypatch):
    gate = CallGate()
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = Event()

    def probe():
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(5)

    declaration = ScriptTypeDecl(
        ScriptEntry, UserEntry, UserExpander, execution_session_check=lambda *_: probe
    )

    @contextmanager
    def active(entry):
        with gate.active_call():
            yield declaration, "test"

    monkeypatch.setattr(Plugin, "execution_adapter", active)
    check = asyncio.create_task(query_task_reason(ScriptEntry.build()))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        gate.accepting = False
        check.cancel()
        drain = asyncio.create_task(gate.drain())
        await asyncio.sleep(0)
        assert not drain.done() and not check.done()
    finally:
        release.set()
        await asyncio.gather(check, return_exceptions=True)
    assert check.cancelled()
    await asyncio.wait_for(drain, 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("probe_failure", [False, True])
async def test_locked_remote_probe_controls_prepare_and_holds_gate(
    scheduler, monkeypatch, probe_failure
):
    manager = scheduler[0]
    scripts = ConfigCollection.build([ScriptEntry])
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    monkeypatch.setitem(config_manager._collections, "ScriptConfig", scripts)
    await scripts.activate()
    sid = scripts.add(ScriptEntry)
    await scripts.commit()
    entry = scripts[sid]
    root, script, user = await create_runtime_tree(script_id=str(sid))
    script.info.execution_session = ExecutionSessionSpec(kind="child_session")
    await script.commit()
    run = ScriptExpander(root, manager)
    manager.plugin_expander = Mock()
    lease = SimpleNamespace(release=Mock())
    monkeypatch.setattr(
        "app.task.script_expander.sessions.acquire_session_lease",
        AsyncMock(return_value=lease),
    )
    prepared = asyncio.Event()
    working = asyncio.Event()
    release_worker = asyncio.Event()
    gate = CallGate()

    def probe(config, context):
        # 配置可能在等待登录期间变化：首次正常，锁内读取才失败。
        if probe_failure and config.is_locked:
            raise OSError("/private/example/source")
        return None

    async def prepare(*args):
        prepared.set()

    async def run_worker(*args, stop):
        working.set()
        await release_worker.wait()

    declaration = ScriptTypeDecl(
        ScriptEntry,
        UserEntry,
        UserExpander,
        execution_session_check=probe,
        execution_session_prepare=prepare,
    )

    @contextmanager
    def active(entry):
        with gate.active_call():
            yield declaration, "test"

    monkeypatch.setattr(Plugin, "execution_adapter", active)
    monkeypatch.setattr(run._prefetch, "prepare", AsyncMock(return_value={}))
    monkeypatch.setattr("app.task.script_expander.run_remote_script", run_worker)
    dispatch = asyncio.create_task(run._run_script(script))
    try:
        if not probe_failure:
            await asyncio.wait_for(working.wait(), 2)
            gate.accepting = False
            drain = asyncio.create_task(gate.drain())
            await asyncio.sleep(0)
            assert prepared.is_set() and entry.is_locked and not drain.done()
            release_worker.set()
            await asyncio.wait_for(drain, 2)
        await asyncio.wait_for(dispatch, 2)
    finally:
        release_worker.set()
        await asyncio.gather(dispatch, return_exceptions=True)
        await run._prefetch.close()
    assert not entry.is_locked
    lease.release.assert_called_once()
    if probe_failure:
        assert not prepared.is_set() and not working.is_set()
        assert script.status == "异常" and user.status == "异常"
        assert "plugin_unavailable" in script.current.log
        assert "/private/example/source" not in script.current.log
