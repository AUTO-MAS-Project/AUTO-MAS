"""非主桌面运行只在已通过锁内复检时派发；插件保护覆盖整个运行。"""

import asyncio
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from app.config import ConfigCollection, config_manager
from app.core import Config, Plugin
from app.execution_session import ExecutionSessionSpec
from app.models.config import ScriptEntry, UserEntry
from app.plugin.base.script import ScriptTypeDecl
from app.plugin.calls import CallGate
from app.task.runtime.admission import query_task_reason
from app.task.script_expander import ScriptExpander
from app.task.user_expander import UserExpander
from tests.support.scheduler import create_runtime_tree
from tests.support.scheduler import scheduler as scheduler


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["child_session", "local_user:a"])
async def test_host_checks_binding_without_adapter_opt_in(
    scheduler, monkeypatch, target
):
    from contextlib import nullcontext

    from app.models.task import TaskMode

    entry = ScriptEntry.build()
    session = ExecutionSessionSpec.resolve(target)
    decl = ScriptTypeDecl(ScriptEntry, UserEntry, UserExpander)
    monkeypatch.setattr(
        Plugin, "execution_adapter", lambda _: nullcontext((decl, "test"))
    )
    assert query_task_reason(entry, session) is None
    gid, did = uuid4(), uuid4()
    game = SimpleNamespace(
        uid=gid, info=SimpleNamespace(type="client"), devices={did: object()}
    )
    monkeypatch.setattr(Config, "GameConfig", {gid: game, str(gid): game})
    entry.game.game_id = gid
    assert query_task_reason(entry, session) == "invalid_device"
    assert query_task_reason(entry, ExecutionSessionSpec()) is None
    entry.game.device_id = did
    assert query_task_reason(entry, session) is None
    game.devices.clear()
    assert query_task_reason(entry, session) == "invalid_device"
    game.devices[did] = object()
    game.info.type = "emulator"
    assert query_task_reason(entry, session) == "invalid_device"
    # 不支持自动代理或声明排除会话的模拟器托管应返回可确认原因，不能被设备检查截胡成阻塞错误。
    excluded = ScriptTypeDecl(
        ScriptEntry,
        UserEntry,
        UserExpander,
        unsupported_execution_sessions=(session.kind,),
    )
    monkeypatch.setattr(
        Plugin, "execution_adapter", lambda _: nullcontext((excluded, "test"))
    )
    assert query_task_reason(entry, session) == "plugin_unsupported"
    view = ScriptTypeDecl(
        ScriptEntry, UserEntry, UserExpander, supported_modes=(TaskMode.SCRIPT_VIEW,)
    )
    monkeypatch.setattr(
        Plugin, "execution_adapter", lambda _: nullcontext((view, "test"))
    )
    assert query_task_reason(entry, session) == "unsupported_config"
    entry.game.game_id = "-"
    assert query_task_reason(entry, session) == "unsupported_config"


@pytest.mark.asyncio
@pytest.mark.parametrize("device_deleted", [False, True])
async def test_locked_remote_binding_controls_dispatch_and_holds_gate(
    scheduler, monkeypatch, device_deleted
):
    manager = scheduler[0]
    scripts = ConfigCollection.build([ScriptEntry])
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    monkeypatch.setitem(config_manager._collections, "ScriptConfig", scripts)
    await scripts.activate()
    from app.models.config.game import GameDeviceEntry, GameEntry

    games = ConfigCollection.build([GameEntry])
    await games.activate()
    gid = games.add(GameEntry, payload={"info": {"type": "client"}})
    await games.commit()
    game = games[gid]
    did = game.devices.add(GameDeviceEntry)
    await game.devices.commit()
    monkeypatch.setitem(config_manager._collections, "games", games)
    monkeypatch.setattr(Config, "GameConfig", games)
    sid = scripts.add(
        ScriptEntry, payload={"game": {"game_id": str(gid), "device_id": str(did)}}
    )
    await scripts.commit()
    entry = scripts[sid]
    from app.task.runtime.temporary import preview
    from tests.support.session_admission import (
        mock_adapter_capability,
        mock_session_catalog,
    )

    mock_session_catalog(monkeypatch)
    mock_adapter_capability(monkeypatch)
    from app.models.config import QueueConfig, QueueItem
    from app.models.task import TaskMode

    queues = scheduler[2]
    qid = queues.add(QueueConfig)
    await queues.commit()
    items = queues[qid].QueueItem
    items.add(
        QueueItem,
        payload={"Info": {"ScriptId": str(sid), "ExecutionSession": "child_session"}},
    )
    await items.commit()
    with monkeypatch.context() as invalid:
        invalid.setattr(game.devices, "data", {})
        assert (await preview(qid))[0].reason == "invalid_device"
        with pytest.raises(ValueError, match="invalid_device"):
            await manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(qid)}})
        assert manager.idle and not manager.task_handler
    root, script, user = await create_runtime_tree(script_id=str(sid))
    script.info.execution_session = ExecutionSessionSpec(kind="child_session")
    await script.commit()
    run = ScriptExpander(root, manager)
    manager.plugin_expander = Mock()
    lease = SimpleNamespace(release=Mock())
    working = asyncio.Event()
    release_worker = asyncio.Event()
    gate = CallGate()

    async def acquire(*args, **kwargs):
        assert not entry.is_locked
        if device_deleted:
            game.devices.data.pop(did)
        return lease

    monkeypatch.setattr(
        "app.task.script_expander.sessions.acquire_session_lease", acquire
    )

    async def run_worker(*args, stop):
        working.set()
        await release_worker.wait()

    declaration = ScriptTypeDecl(
        ScriptEntry,
        UserEntry,
        UserExpander,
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
        if not device_deleted:
            await asyncio.wait_for(working.wait(), 2)
            gate.accepting = False
            drain = asyncio.create_task(gate.drain())
            await asyncio.sleep(0)
            run._prefetch.prepare.assert_awaited_once()
            assert entry.is_locked and not drain.done()
            release_worker.set()
            await asyncio.wait_for(drain, 2)
        await asyncio.wait_for(dispatch, 2)
    finally:
        release_worker.set()
        await asyncio.gather(dispatch, return_exceptions=True)
        await run._prefetch.close()
    assert not entry.is_locked
    lease.release.assert_called_once()
    if device_deleted:
        assert not working.is_set()
        assert script.status == "异常" and user.status == "异常"
        assert "invalid_device" in script.current.log
        run._prefetch.prepare.assert_not_awaited()
