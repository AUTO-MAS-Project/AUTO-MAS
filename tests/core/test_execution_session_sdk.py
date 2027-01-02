"""插件公开的会话契约及宿主各入口的一致性。"""

import asyncio
from contextlib import nullcontext
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from auto_mas_core import current_execution_session

from app.api.execution_session import execution_session_options
from app.config import ConfigCollection, config_manager
from app.core import Config, Plugin
from app.execution_session import ExecutionSessionSpec
from app.execution_session.services import bind_execution_session
from app.models.config import ScriptEntry
from app.models.task import TaskMode
from app.task.runtime.admission import query_task_reason
from app.task.runtime.temporary import launch, preview
from examples.minimal_adapter import PLUGIN
from tests.support.scheduler import scheduler as scheduler
from tests.support.session_admission import mock_session_catalog


def test_only_read_only_session_query_is_exported():
    import auto_mas_core
    from auto_mas_core import execution_session
    from auto_mas_core.adapters import script
    from auto_mas_core.host import models_task

    assert execution_session.current_execution_session is current_execution_session
    for module in (auto_mas_core, execution_session, script, models_task):
        for name in (
            "is_worker",
            "ExecutionSessionSpec",
            "ExecutionSessionCheckContext",
            "ExecutionSessionCheckReason",
            "ExecutionSessionProbe",
            "ExecutionSessionReason",
            "bind_execution_session",
        ):
            assert not hasattr(module, name)
    assert not hasattr(PLUGIN.decl, "execution_session_reason")
    for removed in (
        "execution_session_check",
        "execution_session_prepare",
        "execution_session_used_slots",
        "used_slots",
    ):
        with pytest.raises(TypeError, match=removed):
            replace(PLUGIN.decl, **{removed: lambda: None})
    assert PLUGIN.decl.unsupported_execution_sessions is None
    for invalid in (("main",), ("inherit",), ("local_user:a",), "child_session", []):
        with pytest.raises(ValueError, match="unsupported_execution_sessions"):
            replace(PLUGIN.decl, unsupported_execution_sessions=invalid)


@pytest.mark.asyncio
async def test_session_query_expires_in_inherited_context():
    async def read_later():
        await asyncio.sleep(0)
        return current_execution_session()

    with bind_execution_session("main"):
        main = asyncio.create_task(read_later())
        with bind_execution_session("local_user"):
            assert await main == "main"
            stale = asyncio.create_task(read_later())
        with pytest.raises(RuntimeError):
            await stale
        assert current_execution_session() == "main"
    with pytest.raises(RuntimeError):
        current_execution_session()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["local_user", "child_session"])
async def test_plugin_exclusion_controls_options_admission_and_temporary_dispatch(
    scheduler, monkeypatch, kind
):
    manager = scheduler[0]
    mock_session_catalog(monkeypatch)
    scripts = ConfigCollection.build([ScriptEntry])
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    monkeypatch.setitem(config_manager._collections, "ScriptConfig", scripts)
    await scripts.activate()
    target = "local_user:a" if kind == "local_user" else kind
    other = "child_session" if kind == "local_user" else "local_user:a"
    sid = scripts.add(ScriptEntry, payload={"execution_session": {"target": target}})
    await scripts.commit()
    decl = replace(PLUGIN.decl, unsupported_execution_sessions=(kind,))
    monkeypatch.setattr(
        Plugin, "execution_adapter", lambda _: nullcontext((decl, "test"))
    )
    options = await execution_session_options("queue_item", scriptId=sid)
    by_ref = {option.value: option for option in options.data}
    for ref in (target, "inherit"):
        assert (
            by_ref[ref].disabled and by_ref[ref].disabled_reason == "plugin_unsupported"
        )
    for ref in (other, "main"):
        assert not by_ref[ref].disabled
    if kind == "local_user":
        assert (
            query_task_reason(
                scripts[sid], ExecutionSessionSpec.resolve("local_user:b")
            )
            == "plugin_unsupported"
        )
    selection = {0: {"uid": "-", "children": {0: {"uid": str(sid)}}}}
    with pytest.raises(ValueError, match="plugin_unsupported"):
        await manager.start(TaskMode.AUTO_PROXY, selection)
    assert manager.idle and not manager.task_handler
    session = ExecutionSessionSpec.resolve(target)
    (row,) = await preview(sid, session)
    assert row.reason == "plugin_unsupported"
    start = AsyncMock(return_value=sid)
    monkeypatch.setattr("app.core.TaskManager.start", start)
    assert await launch(sid, set(), session=session) is None
    start.assert_not_awaited()
    result = await launch(sid, {(row.item_id, sid)}, session=session)
    if kind == "local_user":
        assert result is None
        start.assert_not_awaited()
    else:
        assert result == sid
        assert (
            start.await_args.kwargs["temporary_sessions"][row.item_id][1].kind == "main"
        )
    decl = replace(decl, supported_modes=(TaskMode.SCRIPT_VIEW,))
    assert query_task_reason(scripts[sid], session) == "unsupported_config"


@pytest.mark.asyncio
async def test_child_session_exclusion_updates_plugin_capability_and_migration(
    scheduler, monkeypatch
):
    from uuid import uuid4

    from app.api.plugin import _provided_script
    from app.core.config.upgrade import migrate_execution_sessions
    from app.models.config import GlobalConfig, QueueConfig, QueueItem
    from app.models.config.plugin import PluginRecord
    from app.plugin.types import PluginState

    class NoChildScript(ScriptEntry):
        pass

    _, scripts, queues, _ = scheduler
    decl = replace(
        PLUGIN.decl,
        script_type=NoChildScript,
        unsupported_execution_sessions=("child_session",),
    )
    record = PluginRecord.build(
        uid=uuid4(),
        payload={"info": {"plugin_name": "no-child", "state": PluginState.ENABLED}},
    )
    await record.activate()
    monkeypatch.setattr(Plugin, "registered_script", lambda r: ("NoChild", decl))
    provided = _provided_script(record)
    assert provided is not None and provided.supportsDesktopSession is False

    monkeypatch.setitem(Plugin.script_types, record.uid, decl)
    scripts.add_type(NoChildScript)
    await scripts.commit()
    sid = scripts.add(NoChildScript, payload={"info": {"name": "禁分身托管"}})
    await scripts.commit()
    setting = GlobalConfig.build(payload={"DesktopSession": {"Targets": [str(sid)]}})
    await setting.activate()
    monkeypatch.setattr(Config, "setting", setting)
    monkeypatch.setattr(Config, "startup_notices", [])
    qid = queues.add(QueueConfig, payload={"Info": {"ExecutionSession": "desktop"}})
    await queues.commit()
    item_uid = queues[qid].QueueItem.add(
        QueueItem, payload={"Info": {"ScriptId": str(sid)}}
    )
    await queues[qid].QueueItem.commit()

    await migrate_execution_sessions(Config)
    assert scripts[sid].execution_session.target == "main"
    assert queues[qid].QueueItem[item_uid].Info.ExecutionSession == "main"
