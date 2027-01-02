"""执行会话公共契约，不依赖 Windows 登录环境。"""

import asyncio
from pathlib import Path
from shutil import copyfile
from typing import ClassVar

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.execution_session import router
from app.execution_session import ExecutionSessionManager, ExecutionSessionSpec
from app.execution_session.errors import (
    SessionCleanupUnconfirmed,
    SessionConflict,
    SessionReadyTimeout,
    SessionUnavailable,
)
from app.execution_session.types import (
    CloseResult,
    EnvironmentProbeResult,
    ReadySession,
)
from app.models.config import ScriptEntry
from app.models.config.queue import QueueItem
from app.models.task import TaskScriptItem
from tests.core.test_game_resource_waits import world as world
from tests.support.scheduler import scheduler as scheduler


class Child:
    kind: ClassVar[str] = "child_session"

    def __init__(self, *, adopted: bool = False):
        self.started = asyncio.Event()
        self.ready = asyncio.Event()
        self.stopped = asyncio.Event()
        self.calls = 0
        self.adopted = adopted

    def conflicts_with(self):
        return ("local_user",)

    def is_active(self):
        return False

    def list_targets(self):
        return []

    def probe_environment(self):
        return EnvironmentProbeResult(True)

    async def ensure_ready(
        self, target, *, timeout=None, control_mode="mas", cancel_event=None
    ):
        self.calls += 1
        self.started.set()
        if not self.ready.is_set():
            await cancel_event.wait()
            self.stopped.set()
            raise asyncio.CancelledError
        return ReadySession(target, 2, "test", self.calls, adopted=self.adopted)

    async def request_close(self, session, *, mode="logoff", force=False):
        self.stopped.set()
        return CloseResult(True)

    async def spawn_worker(self, session, *, worker_spec):
        raise AssertionError("失效租约不可启动进程")


class Local(Child):
    kind = "local_user"

    def conflicts_with(self):
        return ()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "default", "override", "expected", "requested"),
    [
        ("desktop-session", "local_user:a", "inherit", "main", "local_user:a"),
        ("local-rdp", "main", "child_session", "main", "child_session"),
        ("local-rdp", "child_session", "main", "main", None),
        ("local-rdp", "child_session", "local_user:a", "local_user:a", None),
    ],
)
async def test_queue_snapshot_falls_back_only_for_persisted_other_mode(
    scheduler, monkeypatch, tmp_path, mode, default, override, expected, requested
):
    from unittest.mock import AsyncMock

    from app.config import ConfigCollection, config_manager
    from app.core import Config
    from app.execution_session.local_user_session.settings import LocalSessionConfig
    from app.models.config import QueueConfig
    from app.models.task import TaskMode
    from app.task.script_expander import ScriptExpander
    from tests.support.session_admission import (
        mock_adapter_capability,
        mock_session_catalog,
    )

    path = tmp_path / "channels.json"
    path.write_text(
        '{"mode":"'
        + mode
        + '","channels":[{"id":"a","username":"user1","sid":"S-1-5-21-7","extra":"never export"}]}'
    )
    mock_session_catalog(monkeypatch, local_config=LocalSessionConfig(lambda: path))
    mock_adapter_capability(monkeypatch)
    monkeypatch.setattr(ScriptExpander, "_run_script", AsyncMock())
    manager, _, queues, _ = scheduler
    scripts = ConfigCollection.build([ScriptEntry])
    monkeypatch.setitem(config_manager._collections, "ScriptConfig", scripts)
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    await scripts.activate()
    sid = scripts.add(ScriptEntry, payload={"execution_session": {"target": default}})
    await scripts.commit()
    qid = queues.add(QueueConfig)
    await queues.commit()
    items = queues[qid].QueueItem
    iid = items.add(
        QueueItem,
        payload={"Info": {"ScriptId": str(sid), "ExecutionSession": override}},
    )
    await items.commit()

    app = FastAPI()
    app.include_router(router)
    result = TestClient(app).get(
        "/api/execution-session/options",
        params={"scope": "queue_item", "scriptId": str(sid)},
    )
    assert result.status_code == 200
    assert "never export" not in result.text and "S-1-5-21" not in result.text
    assert {x["value"]: (x["label"], x["disabled"]) for x in result.json()["data"]} == {
        "inherit": ("跟随托管设置", False),
        "main": ("主桌面", False),
        "child_session": ("桌面分身", mode != "desktop-session"),
        "local_user:a": ("user1 会话", mode != "local-rdp"),
    }
    assert {
        option["value"]: option["disabled_reason"] for option in result.json()["data"]
    } == {
        "inherit": None,
        "main": None,
        "child_session": "mode_mismatch" if mode != "desktop-session" else None,
        "local_user:a": "mode_mismatch" if mode != "local-rdp" else None,
    }
    selection = {0: {"uid": str(qid)}}
    uid = await manager.start(TaskMode.AUTO_PROXY, selection)
    run = manager.task_handler[uid]
    live = next(
        item.task.model_dump(mode="json")
        for item in manager.get_runtime_snapshot().tasks
        if item.taskId == str(uid)
    )
    await asyncio.wait_for(run.accomplish.wait(), 3)
    (script,) = run.task_info.script_list
    assert script.info.execution_session.ref == expected
    fallback = script.info.execution_session_fallback
    assert (fallback.requested.ref if fallback else None) == requested
    # 调度中心读取 WS 运行树。任务受理后通道改名，不得改变已创建的任务。
    path.write_text(path.read_text().replace('"user1"', '"renamed"'))
    from app.core import Publisher
    from app.core.ws import protocol
    from app.models.schema import WSTaskCompletedData
    from app.task.runtime.config_host import ConfigSession
    from app.task.runtime.mirror import snapshot

    finished = manager.get_finished_snapshot().tasks[-1].task.model_dump(mode="json")
    ws = [
        call.kwargs["data"]
        for call in Publisher.send.await_args_list
        if call.kwargs.get("type") == protocol.TASK_INFO_UPDATED
        and call.kwargs.get("id") == str(uid)
    ]
    completed = next(
        call.kwargs["data"]
        for call in Publisher.send.await_args_list
        if call.kwargs.get("type") == protocol.TASK_COMPLETED
        and call.kwargs.get("id") == str(uid)
    )
    assert isinstance(completed, WSTaskCompletedData)
    for tree in [live, *ws, completed.task.model_dump(mode="json"), finished]:
        hint = tree.get("sessionHints", {}).get(str(script.uid), {})
        assert hint.get("username") == (
            "user1" if "local_user:a" in (expected, requested) else None
        )
        assert hint.get("temporaryKind") is None
        assert "S-1-5-21" not in str(hint) and "never export" not in str(hint)
    assert ws
    assert "user1" not in str(snapshot(script, ConfigSession()))
    assert "sessionHints" not in run.task_info.model_dump()
    if requested:
        assert fallback.reason == "mode_changed"
        with pytest.raises(SessionUnavailable):
            await manager.start(
                TaskMode.AUTO_PROXY,
                selection,
                temporary_sessions={
                    iid: (sid, ExecutionSessionSpec.resolve(requested))
                },
            )
    assert scripts[sid].execution_session.target == default
    assert items[iid].Info.ExecutionSession == override


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", ["task", "manual", "adopted", "connecting_adopted"])
async def test_preview_preferences_preserve_shutdown_ownership(origin):
    from unittest.mock import AsyncMock

    manager = ExecutionSessionManager(grace=0)
    provider = Child(adopted="adopted" in origin)
    provider.request_close = AsyncMock(return_value=CloseResult(True))
    if origin == "connecting_adopted":

        async def connect(target, **kwargs):
            provider.started.set()
            await provider.ready.wait()
            return ReadySession(target, 2, "test", 1, adopted=True)

        provider.ensure_ready = connect
    else:
        provider.ready.set()
    manager.register(provider)
    acquiring = asyncio.create_task(
        manager.acquire_session_lease(child, preview=origin == "manual")
    )
    await asyncio.wait_for(provider.started.wait(), 3)
    if origin == "connecting_adopted":
        closing = asyncio.create_task(manager.shutdown())
        await asyncio.sleep(0)
        provider.ready.set()
        lease = await acquiring
    else:
        lease = await acquiring
        manager.preview(child, True)
        manager.preview(child, False)
        closing = asyncio.create_task(manager.shutdown())
        await asyncio.sleep(0)
    assert not provider.request_close.called  # still waits for the live holder
    lease.release()
    await asyncio.wait_for(closing, 3)
    provider.request_close.assert_awaited_once_with(
        lease.session, mode="logoff" if origin == "task" else "disconnect", force=True
    )
    assert not manager.active


child = ExecutionSessionSpec.resolve("child_session")


def test_inheritance_and_explicit_main():
    script = ScriptEntry.model_validate(
        {"execution_session": {"target": "child_session"}}
    )
    item = QueueItem.build()
    assert (
        ExecutionSessionSpec.resolve(
            script.execution_session.target, item.Info.ExecutionSession
        )
        == child
    )
    assert (
        ExecutionSessionSpec.resolve("child_session", "main") == ExecutionSessionSpec()
    )
    spec = ExecutionSessionSpec.resolve("main", "local_user:one")
    assert (
        TaskScriptItem(info={"execution_session": spec}).info.execution_session.ref
        == "local_user:one"
    )
    for value in ("inherit", "desktop", "local_user:", "local_user:one:two"):
        with pytest.raises(ValidationError):
            ScriptEntry.model_validate({"execution_session": {"target": value}})


@pytest.mark.asyncio
@pytest.mark.parametrize("override", ["inherit", "local_user:a"])
async def test_main_only_platform_preserves_saved_targets(
    scheduler, monkeypatch, override
):
    from app.api.execution_session import execution_session_options
    from app.models.config import QueueConfig
    from app.models.task import TaskMode
    from app.task.runtime.temporary import CHILD, launch, preview

    sessions = ExecutionSessionManager(main_only=True)
    for module in (
        "app.api.execution_session",
        "app.core.task_manager",
        "app.task.script_expander",
        "app.task.runtime.temporary",
    ):
        monkeypatch.setattr(f"{module}.sessions", sessions)
    manager, scripts, queues, sid = scheduler
    scripts[sid].execution_session.target = "child_session"
    await scripts[sid].commit()
    qid = queues.add(QueueConfig)
    await queues.commit()
    items = queues[qid].QueueItem
    iid = items.add(
        QueueItem,
        payload={"Info": {"ScriptId": str(sid), "ExecutionSession": override}},
    )
    await items.commit()

    script_options = await execution_session_options("script", scriptId=sid)
    queue_options = await execution_session_options("queue_item", scriptId=sid)
    assert [item.value for item in script_options.data] == ["main"]
    assert [item.value for item in queue_options.data] == ["inherit", "main"]
    assert all(not item.disabled for item in queue_options.data)

    (row,) = await preview(qid, CHILD)
    assert row.reason == "unsupported_config"
    assert await launch(qid, set(), session=CHILD) is None

    requested = ExecutionSessionSpec.resolve("child_session", override)
    selection = {0: {"uid": str(qid)}}
    with pytest.raises(ValueError, match="仅支持主桌面"):
        await manager.start(
            TaskMode.AUTO_PROXY, selection, temporary_sessions={iid: (sid, requested)}
        )
    uid = await manager.start(TaskMode.AUTO_PROXY, selection)
    run = manager.task_handler[uid]
    await asyncio.wait_for(run.accomplish.wait(), 3)
    (script,) = run.task_info.script_list
    assert script.info.execution_session.kind == "main"
    assert script.info.execution_session_fallback.requested == requested
    assert script.info.execution_session_fallback.reason == "platform_unsupported"
    assert script.info.status == "完成"
    assert scripts[sid].execution_session.target == "child_session"
    assert items[iid].Info.ExecutionSession == override


@pytest.mark.asyncio
async def test_options_scope(scheduler, monkeypatch):
    from unittest.mock import AsyncMock

    from app.config import ConfigCollection, config_manager
    from app.core import Config
    from app.models.task import TaskMode
    from app.task.script_expander import ScriptExpander

    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    from tests.support.session_admission import (
        mock_adapter_capability,
        mock_session_catalog,
    )

    catalog = mock_session_catalog(monkeypatch)
    capability = mock_adapter_capability(monkeypatch)

    def options(scope, *, enabled_only=False, with_reasons=False, **params):
        result = client.get(
            "/api/execution-session/options", params={"scope": scope, **params}
        )
        assert result.status_code == 200
        if with_reasons:
            return {
                option["value"]: option["disabled_reason"]
                for option in result.json()["data"]
            }
        return [
            option["value"]
            for option in result.json()["data"]
            if not enabled_only or not option["disabled"]
        ]

    assert options("script") == ["main", "child_session", "local_user:a"]
    assert options("script", enabled_only=True) == ["main"]
    assert options("script", with_reasons=True) == {
        "main": None,
        "child_session": "unavailable",
        "local_user:a": "unavailable",
    }
    assert options("queue_item") == ["inherit", "main", "child_session", "local_user:a"]
    assert options("queue_item", enabled_only=True) == ["inherit", "main"]
    assert client.get("/api/execution-session/options?scope=x").status_code == 422

    manager = scheduler[0]
    scripts = ConfigCollection.build([ScriptEntry])
    monkeypatch.setitem(config_manager._collections, "ScriptConfig", scripts)
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    await scripts.activate()
    monkeypatch.setattr(ScriptExpander, "_run_script", AsyncMock())
    for target in ("main", "child_session"):
        sid = scripts.add(
            ScriptEntry, payload={"execution_session": {"target": target}}
        )
        await scripts.commit()
        selection = {0: {"uid": "-", "children": {0: {"uid": str(sid)}}}}
        assert options(
            "script", scriptId=str(sid), mode="AutoProxy", enabled_only=True
        ) == [
            "main",
            "child_session",
            "local_user:a",
        ]
        for mode in (TaskMode.SCRIPT_CONFIG, TaskMode.SCRIPT_VIEW):
            assert options("script", scriptId=str(sid), mode=mode) == ["main"]
            with pytest.raises(ValueError, match="仅支持主桌面"):
                await manager.start(
                    mode, selection, temporary_sessions={sid: (sid, child)}
                )
        if target != "main":
            capability.supported_modes = (TaskMode.SCRIPT_VIEW,)
            assert options("queue_item", scriptId=str(sid), enabled_only=True) == [
                "main"
            ]
            assert options("queue_item", scriptId=str(sid), with_reasons=True) == {
                "inherit": "unsupported",
                "main": None,
                "child_session": "unsupported",
                "local_user:a": "unsupported",
            }
            with pytest.raises(ValueError, match="unsupported_config"):
                await manager.start(TaskMode.AUTO_PROXY, selection)
            assert not catalog.has_work(child)
            capability.supported_modes = (TaskMode.AUTO_PROXY,)
        uid = await manager.start(TaskMode.AUTO_PROXY, selection)
        run = manager.task_handler[uid]
        await asyncio.wait_for(run.accomplish.wait(), 3)
        (script,) = run.task_info.script_list
        assert script.info.execution_session == ExecutionSessionSpec.resolve(target)


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", ["created", "adopted", "manual", "other_target"])
async def test_failed_opening_only_retires_its_verified_task_session(origin):
    from unittest.mock import AsyncMock

    from app.execution_session.errors import SessionOpeningCleanupRequired

    manager = ExecutionSessionManager()
    provider = Child()
    ready = ReadySession(
        ExecutionSessionSpec.resolve("local_user:a")
        if origin == "other_target"
        else child,
        7,
        "fake",
        101,
        adopted=origin == "adopted",
    )
    provider.ensure_ready = AsyncMock(
        side_effect=SessionOpeningCleanupRequired("lost_ack", ready)
    )
    provider.request_close = AsyncMock(return_value=CloseResult(True))
    manager.register(provider)
    with pytest.raises(SessionOpeningCleanupRequired, match="lost_ack"):
        await manager.acquire_session_lease(child, preview=origin == "manual")
    result = await asyncio.wait_for(manager.request_close(child, force=False), 2)
    assert result.closed == (origin == "created")
    if origin == "created":
        provider.request_close.assert_awaited_once_with(
            ready, mode="logoff", force=True
        )
        assert not manager.active
    else:
        provider.request_close.assert_not_awaited()
        assert manager.cleanup_pending(child)
        with pytest.raises(SessionUnavailable):
            manager.check_work_admission(child)


@pytest.mark.asyncio
async def test_singleflight_timeout_cancel_and_reservation():
    manager = ExecutionSessionManager()
    provider = Child()
    manager.register(provider)
    manager.register(Local())
    cancel = asyncio.Event()
    first = asyncio.create_task(
        manager.acquire_session_lease(child, cancel_event=cancel)
    )
    await asyncio.wait_for(provider.started.wait(), 3)
    second = asyncio.create_task(manager.acquire_session_lease(child))
    with pytest.raises(SessionReadyTimeout):
        await manager.acquire_session_lease(child, timeout=0)
    cancel.set()
    with pytest.raises(asyncio.CancelledError):
        await first
    assert not provider.stopped.is_set()
    with pytest.raises(SessionConflict):
        await manager.acquire_session_lease(
            ExecutionSessionSpec.resolve("local_user:one")
        )
    second.cancel()
    with pytest.raises(asyncio.CancelledError):
        await second
    await asyncio.wait_for(provider.stopped.wait(), 3)
    assert provider.calls == 1
    assert (await manager.request_close(child)).closed


@pytest.mark.asyncio
async def test_detach_never_changes_task_created_session_ownership():
    manager = ExecutionSessionManager(grace=0)
    provider = Child()
    provider.ready.set()
    manager.register(provider)
    lease = await manager.acquire_session_lease(child)
    manager.preview(child, True)
    manager.preview(child, False)
    await manager.settle_idle()
    assert not provider.stopped.is_set()
    lease.release()
    await manager.settle_idle()
    assert provider.stopped.is_set()
    assert not manager.active
    await manager.shutdown()


@pytest.mark.asyncio
async def test_task_in_manually_opened_session_keeps_real_origin():
    manager = ExecutionSessionManager(grace=0)
    provider = Child()
    provider.ready.set()
    manager.register(provider)
    preview_lease = await manager.acquire_session_lease(child, preview=True)
    manager.preview(child, True)
    preview_lease.release()
    task = await manager.acquire_session_lease(child)

    manager.preview(child, False)
    await manager.settle_idle()
    assert manager.active
    assert not provider.stopped.is_set()

    task.release()
    await manager.settle_idle()
    assert not provider.stopped.is_set()
    assert manager.active
    await manager.shutdown()


@pytest.mark.asyncio
async def test_adopted_session_survives_preview_detach_without_keep():
    manager = ExecutionSessionManager(grace=0)
    provider = Child(adopted=True)
    provider.ready.set()
    manager.register(provider)
    preview_lease = await manager.acquire_session_lease(child, preview=True)
    manager.preview(child, True)
    preview_lease.release()
    task = await manager.acquire_session_lease(child)

    manager.preview(child, False)
    assert manager._slots[child].origin == "adopted"
    task.release()
    await manager.settle_idle()
    assert manager.active
    assert not provider.stopped.is_set()
    await manager.shutdown()


@pytest.mark.asyncio
async def test_detach_view_releases_tracking_only_after_matching_ack(monkeypatch):
    from unittest.mock import AsyncMock

    from app.api import desktop_session

    manager = ExecutionSessionManager(grace=0)
    provider = Child()
    provider.ready.set()
    provider.session = ReadySession(child, 2, "test", 1)
    provider.preview_command = AsyncMock(side_effect=SessionUnavailable("host_exited"))
    manager.register(provider)
    lease = await manager.acquire_session_lease(child)
    manager.preview(child, True)
    assert manager._slots[child].preview_attached is True

    monkeypatch.setattr(desktop_session, "provider", provider)
    monkeypatch.setattr(desktop_session, "sessions", manager)
    with pytest.raises(SessionUnavailable):
        await desktop_session.update_view(desktop_session.ViewUpdate(action="detach"))

    assert manager._slots[child].preview_attached
    owner = "b" * 32
    command = desktop_session.ViewUpdate(action="detach", attachmentId=owner)
    provider.preview_command = AsyncMock(return_value=False)
    assert await desktop_session.update_view(command) == {
        "attachmentId": owner,
        "outcome": "stale",
    }
    assert manager._slots[child].preview_attached
    provider.preview_command = AsyncMock(return_value=True)
    assert await desktop_session.update_view(command) == {
        "attachmentId": owner,
        "outcome": "applied",
    }
    assert not manager._slots[child].preview_attached
    lease.release()
    await manager.settle_idle()
    assert provider.stopped.is_set()


@pytest.mark.asyncio
async def test_close_drains_before_reopening():
    manager = ExecutionSessionManager()
    provider = Child()
    provider.ready.set()
    manager.register(provider)
    lease = await manager.acquire_session_lease(child)
    other = await manager.acquire_session_lease(child)
    assert lease.session == other.session
    closing = asyncio.create_task(manager.request_close(child))
    await asyncio.sleep(0)
    with pytest.raises(SessionConflict):
        await manager.acquire_session_lease(child)
    other.release()
    assert not provider.stopped.is_set()
    lease.release()
    assert (await closing).closed
    assert provider.stopped.is_set()
    async with await manager.acquire_session_lease(child) as renewed:
        assert renewed.generation > lease.generation
        with pytest.raises(SessionUnavailable):
            await lease.spawn_worker(None)
    await manager.request_close(child)


@pytest.mark.asyncio
async def test_session_migration_respects_adapter_capabilities(scheduler, monkeypatch):
    from dataclasses import replace
    from uuid import uuid4

    from app.core import Config, Plugin
    from app.core.config.upgrade import migrate_execution_sessions
    from app.models.config import GlobalConfig, QueueConfig

    class MainOnlyConfig(ScriptEntry):
        pass

    _, scripts, queues, sid = scheduler
    from app.models.task import TaskMode

    decl = next(iter(Plugin.script_types.values()))
    monkeypatch.setitem(
        Plugin.script_types,
        uuid4(),
        replace(
            decl, script_type=MainOnlyConfig, supported_modes=(TaskMode.SCRIPT_VIEW,)
        ),
    )
    scripts.add_type(MainOnlyConfig)
    await scripts.commit()
    general = scripts.add(MainOnlyConfig, payload={"info": {"name": "通用示例"}})
    await scripts.commit()
    missing = str(uuid4())
    setting = GlobalConfig.build(
        payload={"DesktopSession": {"Targets": [str(sid), str(general), missing]}}
    )
    await setting.activate()
    monkeypatch.setattr(Config, "setting", setting)
    monkeypatch.setattr(Config, "startup_notices", [])
    qid = queues.add(QueueConfig, payload={"Info": {"ExecutionSession": "desktop"}})
    await queues.commit()
    items = queues[qid].QueueItem
    old = items.add(QueueItem, payload={"Info": {"ScriptId": str(sid)}})
    main = items.add(QueueItem, payload={"Info": {"ScriptId": str(general)}})
    await items.commit()
    await migrate_execution_sessions(Config)
    assert items[old].Info.ExecutionSession == "child_session"
    assert items[main].Info.ExecutionSession == "main"
    assert scripts[general].execution_session.target == "main"
    assert setting.DesktopSession.Targets == [missing]
    assert Config.ScriptConfig[sid].execution_session.target == "child_session"
    new = items.add(QueueItem, payload={"Info": {"ScriptId": str(general)}})
    await items.commit()
    await migrate_execution_sessions(Config)
    assert items[new].Info.ExecutionSession == "inherit"
    assert len(Config.startup_notices) == 1
    assert Config.startup_notices[0]["lines"].count("通用示例") == 1


@pytest.mark.asyncio
async def test_migration_materializes_both_queue_defaults(monkeypatch):
    from app.config import ConfigCollection, config_manager
    from app.core import Config
    from app.core.config.upgrade import migrate_execution_sessions
    from app.models.config import GlobalConfig, QueueConfig

    scripts = ConfigCollection.build([ScriptEntry])
    queues = ConfigCollection.build([QueueConfig])
    monkeypatch.setitem(config_manager._collections, "ScriptConfig", scripts)
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    monkeypatch.setattr(Config, "QueueConfig", queues)
    await scripts.activate()
    await queues.activate()
    sid = scripts.add(ScriptEntry)
    await scripts.commit()
    setting = GlobalConfig.build(payload={"DesktopSession": {"Targets": [str(sid)]}})
    await setting.activate()
    monkeypatch.setattr(Config, "setting", setting)
    items = []
    for old in ("main", "desktop"):
        qid = queues.add(QueueConfig, payload={"Info": {"ExecutionSession": old}})
        await queues.commit()
        children = queues[qid].QueueItem
        uid = children.add(QueueItem, payload={"Info": {"ScriptId": str(sid)}})
        await children.commit()
        items.append(children[uid])
    await migrate_execution_sessions(Config)
    assert [item.Info.ExecutionSession for item in items] == ["main", "child_session"]
    assert scripts[sid].execution_session.target == "child_session"
    assert setting.DesktopSession.Targets == []


def test_worker_services_before_adapter_import(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    paths = [root, root / "plugins/auto_mas_core/src"]
    code = """
from app.task.runtime.services import WorkerServices, install_worker_services
services = WorkerServices(*(object() for _ in range(7)))
install_worker_services(services)
import auto_mas_core
import app.core
from app.models.config import ScriptEntry, UserEntry
from app.plugin.base.script import ScriptAdapterPlugin, ScriptTypeDecl
from app.task.user_expander import UserExpander

class SampleUser(UserEntry):
    pass

class SampleScript(ScriptEntry):
    pass

class SampleExpander(UserExpander):
    pass

class SamplePlugin(ScriptAdapterPlugin):
    script_type_key = "Sample"
    decl = ScriptTypeDecl(
        script_type=SampleScript,
        user_type=SampleUser,
        expander_class=SampleExpander,
    )

assert issubclass(SamplePlugin.decl.script_type, ScriptEntry)
assert auto_mas_core.Config is services.config is app.core.Config
assert auto_mas_core.Publisher is services.publisher is app.core.Publisher
assert auto_mas_core.History is services.history is app.core.History
assert app.core.Notify is services.notify
assert app.core.GameManager is services.game_manager
assert app.core.Downloads is services.downloads
assert app.core.GameMaintenance is services.game_maintenance
from app.execution_session.errors import SessionUnsupported
for name in ("MainTimer", "TaskManager", "ChangeGate", "Power"):
    try:
        getattr(app.core, name)
    except SessionUnsupported:
        pass
    else:
        raise AssertionError(name)
"""
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join([*map(str, paths), env.get("PYTHONPATH", "")])
    subprocess.run(
        [sys.executable, "-c", code], cwd=tmp_path, env=env, check=True, timeout=30
    )
    assert not (tmp_path / "config").exists()
    assert not (tmp_path / "data").exists()


async def _spawn_test_worker(session, worker_spec, import_root, *, no_stderr=False):
    import os

    env = os.environ.copy()
    root = worker_spec.source_root
    env["PYTHONPATH"] = os.pathsep.join(
        [
            str(import_root),
            str(root),
            str(root / "plugins/auto_mas_core/src"),
            env.get("PYTHONPATH", ""),
        ]
    )
    # 保留本地测试的协议管道，模拟 pythonw 下插件没有控制台日志流。
    command = ["-m", "app.execution_session.worker_entry"]
    if no_stderr:
        command = [
            "-c",
            "import sys; sys.stderr = None; "
            "from app.execution_session.worker_entry import main; main()",
        ]
    process = await asyncio.create_subprocess_exec(
        worker_spec.python,
        *command,
        "--execution-worker",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        cwd=worker_spec.cwd,
        env=env,
    )
    process.session = session
    return process


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("saved", "target", "trace"),
    [
        ("main", "main", False),
        ("main", "main", True),
        ("child_session", "child_session", True),
        ("local_user:a", "local_user:a", True),
        ("child_session", "main", False),
    ],
)
async def test_ordinary_adapter_runs_on_host_selected_target(
    scheduler, tmp_path, monkeypatch, saved, target, trace
):
    """只替换桌面提供方。三条路径共用同一个 SDK 示例和宿主登记。"""
    from uuid import uuid4

    from app.config import ConfigCollection, config_manager
    from app.core import Config, Plugin, task_manager
    from app.models.config.plugin import PluginRecord
    from app.models.task import TaskMode
    from app.plugin.calls import CallGate
    from app.plugin.types import PluginState
    from app.task import script_expander

    if trace:
        from tests.support.ordinary_lifecycle import PLUGIN
    else:
        from examples.minimal_adapter import PLUGIN

    launched = []

    class TestProvider(Child):
        async def spawn_worker(self, session, *, worker_spec):
            process = await _spawn_test_worker(session, worker_spec, tmp_path)
            launched.append((session.target.ref, process))
            return process

    class LocalProvider(TestProvider, Local):
        pass

    sessions = ExecutionSessionManager()
    if saved != target:
        from app.execution_session.local_user_session.settings import (
            LocalSessionSettings,
        )

        settings = LocalSessionSettings(mode="local-rdp", channels=[])
        monkeypatch.setattr(sessions, "configured_settings", lambda: settings)
    for provider in (TestProvider(), LocalProvider()):
        provider.ready.set()
        sessions.register(provider)
    monkeypatch.setattr(script_expander, "sessions", sessions)
    monkeypatch.setattr(task_manager, "sessions", sessions)
    monkeypatch.setattr(Config, "work_path", tmp_path)
    record = PluginRecord.build(
        uid=uuid4(),
        payload={"info": {"plugin_name": "minimal", "state": PluginState.ENABLED}},
    )
    await record.activate()
    record._plugin_cls = PLUGIN
    monkeypatch.setattr(Plugin, "list_plugins", lambda: [record])
    monkeypatch.setitem(Plugin.script_types, record.uid, PLUGIN.decl)
    monkeypatch.setitem(Plugin._calls, record.uid, CallGate())
    manager = scheduler[0]
    manager.plugin_expander = Plugin.resolve_script_expander
    adapter = PLUGIN()
    scripts = ConfigCollection.build([adapter.script_type])
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    monkeypatch.setitem(config_manager._collections, "ScriptConfig", scripts)
    await scripts.activate()
    sid = scripts.add(
        adapter.script_type, payload={"execution_session": {"target": saved}}
    )
    await scripts.commit()
    entry = scripts[sid]
    initial = {
        "$mas.frame": [None, False, 0, "", {}, []],
        "users": {"token": "business"},
    }
    if trace:
        entry.data.code = 42
        entry.data.params = initial
        await entry.commit()
    account = entry.users.add(adapter.user_type, payload={"info": {"name": "示例账号"}})
    await entry.users.commit()
    selection = {0: {"uid": "-", "children": {0: {"uid": str(sid)}}}}
    uid = await manager.start(TaskMode.AUTO_PROXY, selection)
    run = manager.task_handler[uid]
    try:
        await asyncio.wait_for(run.accomplish.wait(), 30)
        assert run.error is None and run.task_info.status == "success"
        (script,) = run.task_info.script_list
        assert script.info.execution_session.ref == target
        (user,) = script.user_list
        assert script.status == user.status == "完成", script.current.log
        assert entry.users[account].info.last_result == "已处理 示例账号"
        if trace:
            assert entry.data.params == {
                **initial,
                "code": 42,
                "sessions": [target.partition(":")[0]] * 3,
                "trace": [
                    "L3.check",
                    "L3.prepare",
                    "L3.build_worker",
                    "L4.check",
                    "L4.prepare",
                    "L4.main_logic",
                    "L4.finish",
                    "L3.finish",
                ],
            }
        assert not entry.is_locked and not entry.users[account].is_locked
        assert [ref for ref, _ in launched] == ([] if target == "main" else [target])
        assert all(process.returncode == 0 for _, process in launched)
    finally:
        if target != "main":
            await sessions.request_close(ExecutionSessionSpec.resolve(target))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stage",
    [
        "script",
        "user",
        "derived",
        "host_derived",
        "parity",
        "local",
        "clients",
        "stop",
        "stop_gate",
        "disconnect",
    ],
)
async def test_real_l3_executes_configuration_operations_on_host(
    scheduler, tmp_path, monkeypatch, stage
):
    import importlib
    import sys
    from contextlib import ExitStack, nullcontext
    from unittest.mock import AsyncMock, Mock
    from uuid import uuid4

    from app.config import ConfigCollection, config_manager
    from app.core import Config, Notify, Plugin
    from app.core.task_manager import _TaskManager
    from app.models.config import GlobalConfig
    from app.models.task import TaskItem, TaskUserItem
    from app.task import script_expander
    from app.utils.common.io import read_dict_file

    module_name = f"synthetic_l3_adapter_{uuid4().hex}"
    source = Path(__file__).parents[1] / "support" / "execution_session_adapter.py"
    copyfile(source, tmp_path / f"{module_name}.py")
    monkeypatch.syspath_prepend(str(tmp_path))
    adapter_module = importlib.import_module(module_name)
    PLUGIN = adapter_module.PLUGIN

    class LocalWorker(Child):
        async def spawn_worker(self, session, *, worker_spec):
            return await _spawn_test_worker(
                session, worker_spec, tmp_path, no_stderr=stage == "user"
            )

    persistence = ExitStack()
    try:
        manager = ExecutionSessionManager()
        provider = LocalWorker()
        provider.ready.set()
        manager.register(provider)
        monkeypatch.setattr(script_expander, "sessions", manager)
        monkeypatch.setattr(Config, "work_path", tmp_path / "work")
        decl = PLUGIN.decl
        monkeypatch.setattr(
            Plugin,
            "execution_adapter",
            lambda entry: nullcontext((decl, module_name)),
        )
        monkeypatch.setattr(Plugin, "check_prefetch", decl.prefetch_check)
        monkeypatch.setattr(Plugin, "script_decl", lambda entry: decl)
        (tmp_path / "work").mkdir()
        (tmp_path / "game").mkdir()
        if stage in {"stop", "stop_gate"}:
            (tmp_path / "game" / stage).touch()
        if stage in {"parity", "local", "disconnect"}:
            (tmp_path / "game" / "parity").touch()
            (tmp_path / "game" / stage).touch()
        if stage in {"derived", "host_derived", "clients"}:
            # 存在性检查的占位文件，测试不会启动它。
            (tmp_path / "game" / "synthetic_app.exe").touch()
        payload = (
            {"Info": {"RootPath": str(tmp_path / "game")}} if stage != "script" else {}
        )
        policy_source = {
            "if_send_six_star": True,
            "to_address": "channel@example.invalid",
        }
        payload["notify"] = policy_source
        scripts = ConfigCollection.build([PLUGIN.decl.script_type])
        await scripts.activate()
        entry_uid = scripts.add(PLUGIN.decl.script_type, uid=uuid4(), payload=payload)
        await scripts.commit()
        entry = scripts[entry_uid]
        setting = GlobalConfig.build()
        await setting.activate()
        monkeypatch.setattr(Config, "setting", setting)
        monkeypatch.setattr(Config, "ScriptConfig", scripts)
        monkeypatch.setitem(config_manager._collections, "ScriptConfig", scripts)
        task = TaskItem.build()
        await task.activate()
        sid = task.scripts.add(
            TaskScriptItem,
            payload={
                "info": {
                    "script_id": str(entry.uid),
                    "script_type": PLUGIN.script_type_key,
                    "execution_session": {"kind": "main"}
                    if stage == "local"
                    else child,
                }
            },
        )
        await task.scripts.commit()
        script = task.scripts[sid]
        account_payload = {"notify": policy_source}
        if stage in {"local", "parity"}:
            from app.config.core.manager import ConfigManager
            from app.core.background_tasks import BackgroundTaskRegistry

            dispatcher = ConfigManager()
            dispatcher.initialize_triggers(BackgroundTaskRegistry(), max_running=1)
            monkeypatch.setattr(
                config_manager, "_trigger_group", dispatcher._trigger_group
            )
            account_payload["game"] = {
                "game_id": "-",
                "unavailable_reason": "legacy_device",
            }
        if stage in {"host_derived", "local", "parity", "disconnect", "clients"}:
            persisted_path = tmp_path / "managed.yaml"
            config_manager.register_root(scripts, persisted_path)
            persistence.callback(config_manager.unregister_root, scripts)
        if stage in {"local", "parity"}:
            from app.config import ConfigCollection

            plans = ConfigCollection.build([decl.plan_type])
            await plans.activate()
            monkeypatch.setattr(Config, "PlanConfig", plans)
            monkeypatch.setitem(config_manager._collections, "PlanConfig", plans)
            plan_path = tmp_path / "plans.yaml"
            config_manager.register_root(plans, plan_path)
            persistence.callback(config_manager.unregister_root, plans)
            account_payload["info"] = {"plan_id": plans.add(decl.plan_type)}
            await plans.commit()
        if stage == "host_derived":
            account_payload["result"] = {"derive_on_host": True, "host_multiplier": 3}
        account = entry.users.add(PLUGIN.decl.user_type, payload=account_payload)
        disabled = entry.users.add(
            PLUGIN.decl.user_type,
            payload={
                "info": {
                    "enabled": stage in {"local", "parity", "disconnect", "clients"}
                },
                "notify": policy_source,
            },
        )
        await entry.users.commit()
        if stage == "clients":
            from app.config import ConfigCollection
            from app.core.game_manager import _GameManager
            from app.models.config.game import GameEntry
            from tests.core.test_execution_session_account_resources import (
                ClientDevice,
                add_game,
                install_games,
                register_client,
            )

            (tmp_path / "game" / "clients").touch()
            games = ConfigCollection.build([GameEntry])
            await games.activate()
            game_manager = _GameManager()
            install_games(monkeypatch=monkeypatch, games=games, manager=game_manager)
            await register_client(monkeypatch)
            games_path = tmp_path / "games.yaml"
            config_manager.register_root(games, games_path)
            persistence.callback(config_manager.unregister_root, games)
            bindings = {}
            for key in (account, disabled):
                game, device = await add_game(games)
                extra = game.devices.add(
                    ClientDevice, payload={"info": {"index": "extra"}}
                )
                removed = game.devices.add(
                    ClientDevice, payload={"info": {"index": "old"}}
                )
                await game.devices.commit()
                game.devices.remove(removed)
                await game.devices.commit()
                row = entry.users[key]
                row.game.game_id, row.game.device_id = game.uid, device
                await row.commit()
                bindings[key] = game, device, extra, removed
            # 托管与首个账号使用同一客户端的不同设备，第二个账号另用一个客户端。
            first_game, _, parent_device, _ = bindings[account]
            entry.game.game_id, entry.game.device_id = first_game.uid, parent_device
            await entry.commit()
        if stage in {"parity", "local"}:
            for sender in (type(entry.users[disabled]), entry.users[disabled]):
                sender.connect(
                    adapter_module.reject_checkpoint, group="result", field="checkpoint"
                )
        if stage in {"parity", "local", "disconnect"}:
            changes = []
            additions = []

            @entry.users[account].records.connect(phase="runtime")
            def record_add(sender, event):
                if event.kind == "add":
                    additions.append(event.add_arguments)

            @entry.connect(phase="runtime", group="info", field="name")
            async def record_name(sender, event):
                changes.append(sender.info.name)

            @entry.users[account].connect(
                phase="runtime", group="info", field="enabled"
            )
            async def disabled_result(sender, event):
                sender.info.last_result = "disabled"
                await sender.commit()

            @entry.users[disabled].connect(
                phase="runtime", group="info", field="proxy_status"
            )
            async def reject(sender, event):
                raise ValueError("拒绝本次提交")

        if stage == "host_derived":
            await config_manager.flush()
        uid = script.users.add(
            TaskUserItem, payload={"info": {"user_id": str(account)}}
        )
        skip = script.users.add(
            TaskUserItem, payload={"info": {"user_id": str(disabled)}}
        )
        await script.users.commit()
        from app.models.notification.channel import DispatchResult

        report = AsyncMock(return_value=DispatchResult(queued=True))
        monkeypatch.setattr(Notify, "push_proxy_result", report)
        factory = (
            decl.expander_class
            if stage == "local"
            else Mock(side_effect=AssertionError)
        )
        expander = script_expander.ScriptExpander(
            task, _TaskManager(plugin_expander=factory)
        )
        if stage == "derived":
            # 让无关配置的目录被普通文件占用。专项捕获显式保存错误后，退出时不应再次提交。
            blocked = tmp_path / "game" / "unrelated"
            blocked.touch()
            unrelated = adapter_module.Counter.build()
            await unrelated.activate()
            config_manager.register_root(unrelated, blocked / "unrelated.yaml")
            persistence.callback(config_manager.unregister_root, unrelated)
        if stage in {"stop", "stop_gate"}:
            # 不让测试为唤醒持锁中的执行器等待完整的生产宽限期。
            monkeypatch.setattr(script_expander, "STOP_GRACE_SECONDS", 0)
            expander.start()
            async with asyncio.timeout(30):
                while expander.running and not (tmp_path / "game" / "ready").exists():
                    await asyncio.sleep(0.02)
                await expander.stop()
            assert (await manager.request_close(child)).closed
            assert not entry.is_locked
            assert script.status == "已取消"
            assert entry.info.name == "停止检查已保存"
            return
        await asyncio.wait_for(expander._run_script(script), 30)
        assert not entry.is_locked
        if stage != "local":
            assert (await manager.request_close(child)).closed
        if stage == "clients":
            assert script.status == "完成", script.current.log
            assert all(user.status == "完成" for user in script.users.values())
            await config_manager.flush()
            saved = ConfigCollection.build(
                [type(entry)], payload=read_dict_file(persisted_path)
            )
            await saved.activate()
            saved_entry = saved[entry.uid]
            reloaded = ConfigCollection.build(
                list(games.entry_types.values()), payload=read_dict_file(games_path)
            )
            await reloaded.activate()
            for key, (game, device, extra, removed) in bindings.items():
                binding = saved_entry.users[key].game
                assert (binding.game_id, binding.device_id) == (game.uid, device)
                assert saved_entry.users[key].result.checkpoint == 7
                assert not game.is_locked
                devices = reloaded[game.uid].devices
                assert [item.uid for item in devices.order] == [extra, device, removed]
                assert list(devices.keys()) == [extra, device]
                assert devices.data[removed].info.index == "old"
                async with asyncio.timeout(3):
                    _, ticket = await game_manager.reserve_remote_client(
                        game.uid, device, subscriber_id=uuid4(), usage="再次派发"
                    )
                    await game_manager.unsubscribe(ticket)
            return
        if stage in {"parity", "local"}:
            assert script.status == "完成", script.current.log
            assert changes == ["构造器后台写设置", "构造器暂存", "收尾已提交"], (
                script.current.log
            )
        else:
            assert entry.info.name == "构造器暂存", script.current.log
        if stage in {"user", "derived"}:
            assert script.users[skip].status == "跳过", (
                script.status,
                script.current.log,
                script.users[uid].status,
                report.await_count,
                provider.calls,
            )
        if stage != "script":
            assert not entry.users[account].is_locked
            assert not entry.users[disabled].is_locked
        if stage in {"local", "parity", "disconnect"}:
            await config_manager.flush()
            saved = read_dict_file(persisted_path)
            saved_entry = saved["data"][str(entry.uid)]
            persisted_a = saved_entry["users"]["data"][str(account)]
            persisted_b = saved_entry["users"]["data"][str(disabled)]
            assert saved_entry["info"]["name"] == entry.info.name
            assert persisted_a["info"]["enabled"] is (stage == "disconnect")
            assert not persisted_b["info"]["proxy_status"]
            if stage != "disconnect":
                plan_id = persisted_a["info"]["plan_id"]
                assert list(read_dict_file(plan_path)["data"]) == [plan_id]
                assert plans[plan_id].info.name == "新计划"
                assert (
                    additions[0].entry_type
                    is entry.users[account].records.entry_types["Counter"]
                )
                assert additions[0].uid is None
                assert additions[2].entry_type == "Counter" and isinstance(
                    additions[2].uid, str
                )
                assert persisted_a["profile"]["policy"] == {
                    "mode": "closed",
                    "tags": ["selected"],
                }
                assert persisted_a["period"] == {"start": 5, "end": 7}
                assert persisted_a["timing"] == {
                    "slot": 27,
                    "retry": {"delay_ms": 8000},
                }
                assert any(
                    row["info"]["name"] == "替换账号"
                    for row in saved_entry["users"]["data"].values()
                )
                assert persisted_b["period"] == {"start": 4, "end": 11}
                assert persisted_b["info"]["last_result"] == "kept"
                assert persisted_b["result"]["checkpoint"] == 89
                assert persisted_b["result"]["derived_result"] == 0
                assert persisted_a["info"]["last_result"] == "disabled"
                assert [
                    record["value"]["checkpoint"]
                    for record in persisted_a["records"]["data"].values()
                ] == [7]
        if stage == "disconnect":
            assert script.status == "异常"
            assert entry.users[account].info.enabled
            assert not entry.users[account].info.last_result
            report.assert_not_awaited()
            return
        if stage in {"parity", "local"}:
            a, b = entry.users[account], entry.users[disabled]
            assert not a.info.enabled and a.info.last_result == "disabled"
            assert b.info.last_result == "kept" and not b.info.proxy_status
            assert a.info.name == "更新账号"
            assert [row.value.checkpoint for row in a.records.values()] == [7]
            assert a.result.mixed == {1: 1, "1": 2} and type(a.result.number) is str
        elif stage == "derived":
            assert script.status == script.users[uid].status == "完成", (
                script.current.log
            )
            persisted = entry.users[account].result
            assert (persisted.checkpoint, persisted.derived_result) == (7, 21)
        elif stage == "host_derived":
            assert script.status == "完成", script.current.log
            result = entry.users[account].result
            assert (result.checkpoint, result.derived_result) == (7, 21)
            await config_manager.flush()
            stored = read_dict_file(persisted_path)["data"][str(entry.uid)]["users"][
                "data"
            ][str(account)]
            assert stored["result"] == {
                "choice": "open",
                "policy": None,
                "mixed": {},
                "number": "initial",
                "checkpoint": 7,
                "derived_result": 21,
                "derive_on_host": True,
                "host_multiplier": 3,
            }
        else:
            assert script.status == "异常"
            assert script.users[uid].status == "异常"
            reason = script.users[uid].iter_history_logs()[0][1].status
            assert ("安装目录" if stage == "script" else "synthetic_app.exe") in reason
        assert report.await_args.kwargs["task_info"] is task
    finally:
        persistence.close()
        sys.modules.pop(module_name, None)


@pytest.mark.asyncio
async def test_remote_commit_uses_host_ticket_and_rejects_late_write(
    config_loopback,
):
    from typing import Annotated
    from uuid import uuid4

    from pydantic import Field

    from app.config import (
        ConfigCollection,
        ConfigGroup,
        collection,
        config_manager,
        legacy,
    )
    from app.models.config import UserEntry
    from app.models.task import TaskUserItem
    from app.task.runtime.clients import Accounts
    from app.task.runtime.host import RemoteL3Runner

    class PatchUserConfig(UserEntry):
        class CurrentInfo(UserEntry.Info):
            remained_day: Annotated[int, legacy(group="Info", name="RemainedDay")] = 1

        class OldInfo(ConfigGroup):
            RemainedDay: int = 1
            Checkpoint: int = 0

        class ExtraData(ConfigGroup):
            ProxyTimes: int = 0

        info: CurrentInfo = Field(default_factory=CurrentInfo)
        Info: OldInfo = Field(default_factory=OldInfo)
        Data: ExtraData = Field(default_factory=ExtraData)
        data: ExtraData = Field(default_factory=ExtraData)

    class PatchScriptConfig(ScriptEntry):
        users: ConfigCollection[PatchUserConfig] = collection(PatchUserConfig)

    entry = PatchScriptConfig.build(uid=uuid4())
    await entry.activate()
    account = entry.users.add(PatchUserConfig)
    await entry.users.commit()
    script = TaskScriptItem.build()
    await script.activate()
    uid = script.users.add(TaskUserItem, payload={"info": {"user_id": str(account)}})
    await script.users.commit()
    runner = RemoteL3Runner(script, entry)

    from contextvars import copy_context

    host_context = copy_context()

    class Loopback:
        statistics = set()

        def close_owner(self, epoch, owner):
            pass

        async def call(self, method, **data):
            assert not config_manager.in_transaction
            return await asyncio.create_task(
                runner.dispatch(method, data), context=host_context
            )

    async with asyncio.timeout(5):
        async with Accounts(config_loopback(Loopback(), runner), PatchUserConfig).open(
            script.users[uid]
        ) as user:
            assert entry.users[account].is_locked
            user.info.remained_day = 0
            user.info.proxy_status = "完成"
            user.Info.RemainedDay = 9
            user.Info.Checkpoint = 4
            user.Data.ProxyTimes = 2
            user.data.ProxyTimes = 3
            await user.commit()
            host = entry.users[account]
            assert host.info.remained_day == 0
            assert host.info.proxy_status == "完成"
            assert host.Info.RemainedDay == 9
            assert host.Info.Checkpoint == 4
            assert host.Data.ProxyTimes == 2
            assert host.data.ProxyTimes == 3
            user.info.remained_day = -1
            await user.commit()
            assert host.info.remained_day == -1
    assert not entry.users[account].is_locked
    with pytest.raises(SessionUnavailable):
        user.info.remained_day = 1
    await runner.config.close()


@pytest.mark.asyncio
async def test_group_lock_rolls_back_busy_prefix_and_releases_after_failure():
    from uuid import uuid4

    from app.config import ConfigCollection, collection
    from app.models.config import UserEntry
    from app.models.task import TaskUserItem
    from app.task.runtime.clients import Accounts
    from app.task.runtime.host import RemoteL3Runner

    class GroupUserConfig(UserEntry):
        pass

    class GroupScriptConfig(ScriptEntry):
        users: ConfigCollection[GroupUserConfig] = collection(GroupUserConfig)

    entry = GroupScriptConfig.build(uid=uuid4())
    await entry.activate()
    accounts = [entry.users.add(GroupUserConfig) for _ in range(2)]
    await entry.users.commit()
    script = TaskScriptItem.build()
    await script.activate()
    users = [
        script.users.add(TaskUserItem, payload={"info": {"user_id": str(key)}})
        for key in accounts
    ]
    await script.users.commit()
    runner = RemoteL3Runner(script, entry)
    held = entry.users[accounts[1]]
    ticket = await held.lock_x()
    try:
        assert (
            await runner.dispatch("try_group", {"uids": list(map(str, users))})
            == "busy"
        )
        assert not entry.users[accounts[0]].is_locked
    finally:
        await held.unlock(ticket)

    class Local:
        statistics = set()

        async def call(self, method, **data):
            return await runner.dispatch(method, data)

    with pytest.raises(RuntimeError, match="stop"):
        async with Accounts(Local(), GroupUserConfig).group(
            tuple(script.users.values())
        ) as group:
            assert set(group) == set(map(str, accounts))
            assert all(item.is_locked for item in entry.users.values())
            with pytest.raises(SessionUnavailable, match="未授权的宿主调用"):
                await runner.dispatch("used_slots", {"users": list(group)})
            raise RuntimeError("stop")
    assert all(not item.is_locked for item in entry.users.values())


@pytest.mark.asyncio
async def test_worker_download_keeps_one_reference_until_l3_exit(monkeypatch):
    from unittest.mock import AsyncMock, Mock

    from app.core import Downloads
    from app.models.schema import DownloadRequest, DownloadSnapshot
    from app.task.runtime.clients import WorkerDownloads
    from app.task.runtime.host import RemoteL3Runner

    script = TaskScriptItem.build()
    await script.activate()
    entry = ScriptEntry.build()
    await entry.activate()
    runner = RemoteL3Runner(script, entry)
    request = DownloadRequest(url="https://example.invalid/test", key="file")
    monkeypatch.setattr(Downloads, "request", Mock(return_value=True))
    monkeypatch.setattr(Downloads, "release", AsyncMock(return_value=True))
    monkeypatch.setattr(
        Downloads,
        "query",
        Mock(
            return_value=DownloadSnapshot(
                url=request.url,
                key=request.key,
                identity_type="null",
                identity=None,
                state="succeeded",
                path="ready",
            )
        ),
    )

    class Local:
        async def call(self, method, **data):
            return await runner.dispatch(method, data)

    async with runner._cleanup:
        assert (await WorkerDownloads(Local()).wait(request)).path == "ready"
        Downloads.release.assert_not_awaited()
    Downloads.release.assert_awaited_once_with(
        "file", owner=runner._download_owner, scoped=True
    )


def test_fatal_download_cancellation_keeps_its_type():
    from io import BytesIO

    from app.execution_session.protocol import (
        encode,
        read_frame,
    )
    from app.task.runtime.outcome import check_terminal, terminal
    from app.utils.common.fluxdown_cli import FluxdownCancelUnconfirmed

    stream = BytesIO(encode(terminal(FluxdownCancelUnconfirmed("未停写"), True)))
    with pytest.raises(FluxdownCancelUnconfirmed, match="未停写"):
        check_terminal(read_frame(stream))


@pytest.mark.asyncio
async def test_disconnect_during_account_cleanup_does_not_wait_for_reply(monkeypatch):
    from io import BytesIO

    from app.task.runtime import worker
    from app.task.runtime.clients import Bridge

    bridge = Bridge(BytesIO(), BytesIO())
    running = asyncio.Event()
    cleaned = asyncio.Event()

    async def eof():
        await running.wait()
        raise EOFError

    async def execute(request, connection, *, log=None):
        running.set()
        try:
            await connection.call("acquire")
        finally:
            with pytest.raises(SessionUnavailable):
                await connection.call("release")
            cleaned.set()

    monkeypatch.setattr(worker, "execute", execute)
    monkeypatch.setattr(bridge, "read", eof)
    await asyncio.wait_for(worker.serve({}, bridge), 3)
    assert cleaned.is_set()


@pytest.mark.asyncio
async def test_worker_diagnostics_does_not_wait_for_a_stalled_disk_sink():
    from threading import Event

    from app.execution_session.child_session.worker_diagnostics import (
        WorkerDiagnosticWriter,
    )

    writing = Event()
    release = Event()

    def disk(event, **fields):
        writing.set()
        release.wait(10)

    observer = WorkerDiagnosticWriter(capacity=2)
    observer.start()
    try:
        assert observer.enqueue(disk, "blocked", {})
        assert await asyncio.to_thread(writing.wait, 2)
        accepted = await asyncio.wait_for(
            asyncio.to_thread(
                lambda: [observer.enqueue(disk, "next", {}) for _ in range(3)]
            ),
            2,
        )
        assert accepted == [True, True, False]
    finally:
        release.set()


@pytest.mark.asyncio
async def test_worker_diagnostics_distinguish_ready_run_and_business_failure(
    monkeypatch,
):
    from io import BytesIO

    from app.execution_session import worker_entry
    from app.execution_session.protocol import VERSION, encode, read_frame
    from app.task.runtime import worker

    marker = "synthetic value must not enter local diagnostics"
    reader = asyncio.StreamReader()
    reader.feed_data(encode({"type": "hello", "version": VERSION, "token": marker}))
    reader.feed_data(encode({"type": "run", "private": marker}))

    class Writer(BytesIO):
        async def drain(self):
            pass

    async def fail(request, bridge, *, log):
        assert request["private"] == marker
        raise ModuleNotFoundError(marker)

    observed = []

    def record(event, **fields):
        observed.append((event, fields))

    monkeypatch.setattr(worker, "execute", fail)
    wire = Writer()
    await asyncio.wait_for(worker_entry.start(reader, wire, log=record), 3)
    wire.seek(0)
    assert read_frame(wire)["type"] == "ready"
    assert read_frame(wire)["code"] == "error"
    assert observed == [
        ("worker_waiting_for_hello", {}),
        ("worker_ready_sent", {}),
        ("worker_run_received", {}),
        ("worker_business_started", {}),
        (
            "worker_business_finished",
            {
                "code": "error",
                "errorType": "ModuleNotFoundError",
                "parentDisconnected": False,
            },
        ),
    ]
    assert marker not in repr(observed)


@pytest.mark.asyncio
async def test_temporary_child_is_per_item_and_never_changes_defaults(
    scheduler, monkeypatch
):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from uuid import UUID

    from app.api.desktop_session import TemporaryStart, temporary_start
    from app.config import ConfigCollection, config_manager
    from app.core import Config, Plugin
    from app.models.config import QueueConfig
    from app.models.task import TaskMode
    from app.task.runtime import temporary
    from app.task.runtime.temporary import launch, preview
    from app.task.script_expander import ScriptExpander
    from tests.support.script_adapter import SampleConfig
    from tests.support.session_admission import mock_session_catalog

    mock_session_catalog(monkeypatch)
    manager, _, queues, _ = scheduler
    monkeypatch.setattr("app.core.TaskManager", manager)
    scripts = ConfigCollection.build([ScriptEntry, SampleConfig])
    monkeypatch.setitem(config_manager._collections, "ScriptConfig", scripts)
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    await scripts.activate()
    supported = scripts.add(ScriptEntry)
    general = scripts.add(SampleConfig)
    await scripts.commit()
    qid = queues.add(QueueConfig)
    await queues.commit()
    items = queues[qid].QueueItem
    for sid in [supported, general, supported]:
        items.add(
            QueueItem,
            payload={"Info": {"ScriptId": str(sid), "ExecutionSession": "main"}},
        )
    await items.commit()
    decl = SimpleNamespace(
        supported_modes=(TaskMode.AUTO_PROXY,), unsupported_execution_sessions=None
    )
    main_only = SimpleNamespace(supported_modes=(TaskMode.SCRIPT_VIEW,))
    monkeypatch.setattr(
        Plugin,
        "execution_adapter",
        lambda entry: (
            nullcontext((main_only, "test"))
            if isinstance(entry, SampleConfig)
            else nullcontext((decl, "test"))
        ),
    )
    monkeypatch.setattr(ScriptExpander, "_run_script", AsyncMock())
    rows = await preview(qid)
    assert [row.reason for row in rows] == [None, "unsupported_config", None]

    async def sessions_for(uid, *, temporary=True):
        run = manager.task_handler[uid]
        await asyncio.wait_for(run.accomplish.wait(), 4)
        snapshot = manager.get_finished_snapshot().tasks[-1].task
        tree = snapshot.model_dump(mode="json")["scripts"]
        infos = []
        for row in tree["order"]:
            key = str(row["uid"])
            info = tree["data"][key]["info"]
            hint = snapshot.sessionHints.get(key)
            assert (hint is not None and hint.temporaryKind is not None) == temporary
            if temporary and info["execution_session"]["kind"] == "main":
                assert hint.temporaryKind == "child_session"
                assert info["execution_session_fallback"] is None
            infos.append(info["execution_session"]["kind"])
        return infos

    assert await launch(general, set()) is None
    assert await sessions_for(await launch(qid, set())) == [
        "child_session",
        "child_session",
    ]
    allowed = {(rows[1].item_id, general)}
    assert await sessions_for(await launch(qid, allowed)) == [
        "child_session",
        "main",
        "child_session",
    ]
    assert await sessions_for(await launch(supported, set())) == ["child_session"]
    local = ExecutionSessionSpec.resolve("local_user:a")
    assert await sessions_for(await launch(supported, set(), session=local)) == [
        "local_user"
    ]
    result = await temporary_start(
        TemporaryStart(targets=[qid], channelId="not-listed")
    )
    assert result == {"code": "local_channel_unavailable"}

    # 主桌面专用派发只运行确认过的项目，不会附带当前可在分身执行的项目。
    planned = await temporary_start(TemporaryStart(targets=[qid], preview=True))
    batch = await temporary_start(
        TemporaryStart(
            targets=[qid],
            confirmedMain=allowed,
            mainOnly=True,
            expectedRevisions={qid: planned["results"][0]["planRevision"]},
        )
    )
    result = batch["results"][0]
    assert result["executionSession"] == "main"
    assert await sessions_for(UUID(result["taskId"])) == ["main"]
    with monkeypatch.context() as changed:
        changed.setattr(temporary, "query_task_reason", lambda *_: None)
        assert await launch(qid, allowed, main_only=True) is None
    normal = await manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(qid)}})
    assert await sessions_for(normal, temporary=False) == ["main"] * 3
    assert scripts[supported].execution_session.target == "main"
    assert all(item.Info.ExecutionSession == "main" for item in items.values())


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_child_prompt_has_one_owner_and_rejects_late_answers(monkeypatch, cancel):
    from unittest.mock import AsyncMock

    from app.core import Publisher
    from app.execution_session.child_session.provider import ChildSessionProvider

    provider = ChildSessionProvider()
    prompt = asyncio.Event()

    async def report(**message):
        if message["data"]["state"] == "waiting_takeover":
            prompt.set()

    monkeypatch.setattr(Publisher, "send", report)
    monkeypatch.setattr(provider, "_shutdown", AsyncMock())

    async def connect(target, deadline, mode):
        await provider._ask("waiting_takeover", deadline, "existing_child_session")
        return ReadySession(target, 2, "test", 1)

    monkeypatch.setattr(provider, "_connect", connect)
    stop = asyncio.Event()
    task = asyncio.create_task(provider.ensure_ready(child, cancel_event=stop))
    await asyncio.wait_for(prompt.wait(), 2)
    uid = provider.prompt["id"]
    if cancel:
        stop.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        provider._shutdown.assert_awaited_once()
    else:
        provider.respond(uid, "")
        assert (await task).session_id == 2
    assert provider.prompt is None
    with pytest.raises(SessionUnavailable):
        provider.respond(uid, "")


def test_notification_content_roundtrip_without_channel_configuration():
    import json

    from app.models.notification import (
        NotificationImage,
        NotificationSummary,
        NotifyPayload,
    )
    from app.task.runtime.clients import pack_payload, unpack_payload

    payload = NotifyPayload(
        title="任务",
        text="统计",
        summary=NotificationSummary("摘要"),
        images=(NotificationImage("test", data=b"test"),),
    )
    assert unpack_payload(json.loads(json.dumps(pack_payload(payload)))) == payload


@pytest.mark.asyncio
async def test_pending_connection_times_out_and_dismisses_prompt(monkeypatch):
    from unittest.mock import AsyncMock

    from app.core import Publisher
    from app.execution_session.child_session.provider import ChildSessionProvider

    provider = ChildSessionProvider()
    # 发布登录请求后显式推进超时，确保慢机器上也能先进入弹窗等待。
    deadline = asyncio.timeout(None)

    async def expire_when_prompted(**kwargs):
        if kwargs["data"]["state"] == "waiting_auth":
            deadline.reschedule(asyncio.get_running_loop().time())

    send = AsyncMock(side_effect=expire_when_prompted)
    monkeypatch.setattr(Publisher, "send", send)
    monkeypatch.setattr(asyncio, "timeout", lambda seconds: deadline)

    async def connect(target, deadline, mode):
        await provider._ask("waiting_auth", deadline, "password_required")

    monkeypatch.setattr(provider, "_connect", connect)
    with pytest.raises(TimeoutError):
        await provider.ensure_ready(child)
    assert provider.prompt is None
    assert [c.kwargs["data"]["state"] for c in send.await_args_list] == [
        "waiting_auth",
        "idle",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("at_ppid", [False, True])
@pytest.mark.parametrize("denied", [False, True])
async def test_worker_identity_psutil_error_cleans_up(
    monkeypatch, tmp_path, at_ppid, denied
):
    import os
    from io import BytesIO
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    import psutil

    from app.execution_session import WorkerLaunchSpec, transport
    from app.execution_session.protocol import encode, read_frame
    from app.models.task import TaskItem
    from app.task.runtime import host as remote_runner

    root = TaskItem.build()
    await root.activate()
    sid = root.scripts.add(
        TaskScriptItem, payload={"info": {"execution_session": child}}
    )
    await root.scripts.commit()
    script = root.scripts[sid]
    entry = ScriptEntry.build()
    await entry.activate()
    runner = remote_runner.RemoteL3Runner(script, entry)
    reader = asyncio.StreamReader()

    def reply(data):
        hello = read_frame(BytesIO(data))
        assert hello["type"] == "hello"
        reader.feed_data(encode({**hello, "type": "ready", "pid": 42}))

    writer = SimpleNamespace(write=reply, drain=AsyncMock(), close=Mock())
    session = ReadySession(child, 7, "test", 1)
    process = SimpleNamespace(
        pid=41,
        session=session,
        stdout=reader,
        stdin=writer,
        wait=AsyncMock(return_value=0),
        terminate=AsyncMock(),
    )
    lease = SimpleNamespace(
        session=session, spawn_worker=AsyncMock(return_value=process)
    )
    monkeypatch.setattr(runner.games, "reserve", AsyncMock(return_value=None))
    release = AsyncMock()
    monkeypatch.setattr(runner.games, "release", release)
    monkeypatch.setattr(transport, "os", SimpleNamespace(name="nt", path=os.path))
    error = psutil.AccessDenied(42) if denied else psutil.NoSuchProcess(42)
    probe = (
        Mock(side_effect=error)
        if not at_ppid
        else Mock(return_value=SimpleNamespace(ppid=Mock(side_effect=error)))
    )
    monkeypatch.setattr(transport.psutil, "Process", probe)
    spec = WorkerLaunchSpec(tmp_path / "python", tmp_path, tmp_path, tmp_path, tmp_path)

    with pytest.raises(SessionUnavailable, match="子进程身份或协议版本不符"):
        await runner.run(lease, "test_worker", spec)
    writer.close.assert_called_once()
    process.wait.assert_awaited_once()
    release.assert_awaited_once_with("script")


@pytest.mark.asyncio
async def test_remote_environment_reader_survives_unconfirmed_exit(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from app.execution_session import WorkerLaunchSpec
    from app.models.task import TaskItem
    from app.task.runtime import host as remote_runner
    from app.utils.common.log_flow.session import LogFlowSession

    root = TaskItem.build()
    await root.activate()
    sid = root.scripts.add(
        TaskScriptItem, payload={"info": {"execution_session": child}}
    )
    await root.scripts.commit()
    entry = ScriptEntry.build()
    await entry.activate()
    runner = remote_runner.RemoteL3Runner(root.scripts[sid], entry)
    session = ReadySession(child, 7, "test", 1)
    process = SimpleNamespace(
        session=session,
        stdin=Mock(),
        terminate=AsyncMock(),
        wait=AsyncMock(side_effect=[TimeoutError(), TimeoutError(), TimeoutError(), 0]),
    )
    lease = SimpleNamespace(
        session=session,
        spawn_worker=AsyncMock(return_value=process),
        worker_cleanup_failed=Mock(),
    )
    spec = WorkerLaunchSpec(tmp_path / "python", tmp_path, tmp_path, tmp_path, tmp_path)

    async def drive(*args):
        assert LogFlowSession.has_shared_environment_readers()

    monkeypatch.setattr(runner, "drive", drive)
    with LogFlowSession.block_new_shared_environment_readers():
        with pytest.raises(SessionUnavailable, match="插件环境正在变更"):
            await runner._run_worker(lease, "test_worker", spec, None)
        lease.spawn_worker.assert_not_awaited()
    with pytest.raises(SessionCleanupUnconfirmed):
        await runner.run(lease, "test_worker", spec)
    assert LogFlowSession.has_unconfirmed_workers()
    await LogFlowSession.retry_unconfirmed_workers()
    assert LogFlowSession.has_shared_environment_readers()
    await LogFlowSession.retry_unconfirmed_workers()
    assert not LogFlowSession.has_unconfirmed_workers()
    assert not LogFlowSession.has_shared_environment_readers()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome",
    [
        "normal",
        "spawn_error",
        "recover",
        "timeout",
        "serial",
        "serial_timeout",
        "queued",
        "queued_timeout",
        "cancel",
        "unsubscribe_error",
    ],
)
async def test_remote_devices_follow_confirmed_worker_exit(
    world, tmp_path, monkeypatch, outcome
):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock
    from uuid import uuid4

    from app import core
    from app.config import config_manager
    from app.execution_session import WorkerLaunchSpec
    from app.models.config import UserEntry
    from app.models.task import TaskItem, TaskUserItem
    from app.plugin.base.game import DeviceSubscribeError
    from app.task.runtime import host as remote_runner
    from app.utils.common.log_flow.session import LogFlowSession

    serial = outcome.startswith("serial")
    failed_retry = outcome.endswith("timeout")
    retry_started = asyncio.Event()
    resume = asyncio.Event()
    waiting = []
    monkeypatch.setattr(core, "GameManager", world.manager)
    monkeypatch.setitem(config_manager._collections, "games", world.games)
    game = tuple(world.games.values())[1 if serial else 0]
    game.info.type = "client"
    await game.commit()
    devices = list(game.devices.values())

    def binding(index):
        return {
            "game": {"game_id": str(game.uid), "device_id": str(devices[index].uid)}
        }

    entry = ScriptEntry.build(payload=binding(0))
    await entry.activate()
    account = entry.users.add(UserEntry, payload=binding(1))
    await entry.users.commit()

    root = TaskItem.build()
    await root.activate()
    sid = root.scripts.add(
        TaskScriptItem, payload={"info": {"execution_session": child}}
    )
    await root.scripts.commit()
    script = root.scripts[sid]
    uid = script.users.add(TaskUserItem, payload={"info": {"user_id": str(account)}})
    await script.users.commit()
    runner = remote_runner.RemoteL3Runner(script, entry)
    session = ReadySession(child, 7, "test", 1)

    async def wait():
        if outcome == "normal":
            return 0
        if process.wait.await_count <= 2:
            raise TimeoutError
        retry_started.set()
        await resume.wait()
        if failed_retry and process.wait.await_count == 3:
            raise TimeoutError
        return 0

    process = SimpleNamespace(
        session=session,
        stdin=Mock(),
        terminate=AsyncMock(),
        wait=AsyncMock(side_effect=wait),
    )
    lease = SimpleNamespace(
        session=session,
        spawn_worker=AsyncMock(return_value=process),
        worker_cleanup_failed=Mock(),
    )
    spec = WorkerLaunchSpec(tmp_path / "python", tmp_path, tmp_path, tmp_path, tmp_path)
    released = []
    unsubscribe = world.manager.unsubscribe

    async def release(ticket):
        released.append(ticket)
        await unsubscribe(ticket)
        if outcome == "unsubscribe_error" and len(released) == 1:
            raise OSError("设备已解锁，后续修复失败")

    async def enqueue():
        if serial:
            # 另一款串行游戏与旧订阅只共享全局串行闸门。
            return [await world.enqueue(uuid4(), game_index=2)]
        return [await world.enqueue(uuid4(), device_index=i) for i in range(2)]

    async def drive(*args):
        if not serial:
            assert await runner.dispatch("try_user", {"uid": str(uid)})
            assert (
                await runner.dispatch(
                    "acquire_user_game",
                    {"uid": str(uid), "lease": runner._user_views[str(uid)]},
                )
            )["game"]
        if outcome.startswith("queued"):
            waiting.extend(await enqueue())
            assert all(not task.done() for task in waiting)

    monkeypatch.setattr(world.manager, "unsubscribe", release)
    monkeypatch.setattr(runner, "drive", drive)
    if outcome == "spawn_error":
        lease.spawn_worker.side_effect = SessionUnavailable("启动失败")
        with pytest.raises(SessionUnavailable, match="启动失败"):
            await runner.run(lease, "test_worker", spec)
        assert len(released) == 1
    elif outcome == "normal":
        await runner.run(lease, "test_worker", spec)
        assert len(released) == len(set(released)) == 2
    else:
        with pytest.raises(SessionCleanupUnconfirmed):
            await runner.run(lease, "test_worker", spec)
        assert not entry.users[account].is_locked
        if not waiting:
            waiting = await enqueue()
        await asyncio.wait_for(retry_started.wait(), 2)
        assert not released
        assert all(not task.done() for task in waiting)
        assert LogFlowSession.has_unconfirmed_workers()
        if outcome == "cancel":
            waiting[0].cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiting[0]
            waiting[0] = await world.enqueue(uuid4())
        follower = await world.enqueue(uuid4()) if outcome == "recover" else None
        resume.set()
        if failed_retry:
            for task in waiting:
                with pytest.raises(DeviceSubscribeError) as failed:
                    await asyncio.wait_for(task, 2)
                assert failed.value.reason == "unconfirmed_worker"
            assert not released
            assert LogFlowSession.has_unconfirmed_workers()
            waiting = await enqueue()
        await asyncio.wait_for(asyncio.gather(*waiting), 2)
        assert len(released) == len(set(released)) == (1 if serial else 2)
        if follower is not None:
            # 队首接手后，后续请求应继续按原顺序等待正常设备释放。
            assert not follower.done()
            _, handle = waiting[0].result()
            await handle.release()
            await asyncio.wait_for(follower, 2)
        assert process.terminate.await_count == (3 if failed_retry else 2)
    assert not LogFlowSession.has_unconfirmed_workers()
    assert not LogFlowSession.has_shared_environment_readers()


@pytest.mark.asyncio
async def test_worker_accounts_mount_and_unmount_on_script_users(
    config_loopback, monkeypatch
):
    from uuid import uuid4

    from pydantic import Field

    from app.config import ConfigCollection, ConfigGroup, collection, config_manager
    from app.core import Config
    from app.models.config import UserEntry
    from app.models.config.game import GameDeviceEntry, GameEntry
    from app.models.task import TaskUserItem
    from app.task.game import game_device_id, game_target_id
    from app.task.runtime.clients import Accounts
    from app.task.runtime.host import RemoteL3Runner

    games = ConfigCollection.build([GameEntry])
    await games.activate()
    game_uid = games.add(GameEntry)
    await games.commit()
    device_uid = games[game_uid].devices.add(GameDeviceEntry)
    await games[game_uid].devices.commit()
    monkeypatch.setitem(config_manager._collections, "games", games)
    monkeypatch.setattr(Config, "GameConfig", games)

    class MountedUser(UserEntry):
        pass

    class MountedScript(ScriptEntry):
        class GameFields(ConfigGroup):
            Enabled: bool = Field(default=True)

        Game: GameFields = Field(default_factory=GameFields)
        users: ConfigCollection[MountedUser] = collection(MountedUser)

    host_script = MountedScript.build(uid=uuid4())
    await host_script.activate()
    host_script.game.game_id = game_uid
    host_script.game.device_id = device_uid
    await host_script.commit()
    first = host_script.users.add(MountedUser)
    second = host_script.users.add(MountedUser)
    await host_script.users.commit()

    worker_script = MountedScript.build(
        uid=host_script.uid,
        payload={
            "game": {"game_id": str(game_uid), "device_id": str(device_uid)},
            "Game": {"Enabled": True},
        },
    )
    await worker_script.activate()

    collection_events = []

    @worker_script.users.connect(phase="runtime")
    def record_event(sender, event):
        collection_events.append(event.kind)

    script = TaskScriptItem.build()
    await script.activate()
    u1 = script.users.add(TaskUserItem, payload={"info": {"user_id": str(first)}})
    script.users.add(TaskUserItem, payload={"info": {"user_id": str(second)}})
    await script.users.commit()
    runner = RemoteL3Runner(script, host_script)

    class Loopback:
        statistics = set()

        def close_owner(self, epoch, owner):
            pass

        async def call(self, method, **data):
            return await runner.dispatch(method, data)

    accounts = Accounts(
        config_loopback(Loopback(), runner), MountedUser, script_entry=worker_script
    )
    async with accounts.open(script.users[u1]) as mounted:
        assert mounted is not None
        assert mounted.parent is worker_script.users
        assert mounted.parent.parent is worker_script
        assert worker_script.users[first] is mounted
        assert mounted.parent.parent.Game.Enabled is True
        mounted.game.game_id = "@parent"
        await mounted.commit()
        assert game_target_id(mounted) == str(game_uid)
        assert game_device_id(mounted) == str(device_uid)
    assert first not in worker_script.users
    assert mounted.parent is None

    with pytest.raises(RuntimeError, match="batch-fail"):
        async with accounts.group(tuple(script.users.values())) as group:
            assert set(group) == {str(first), str(second)}
            for uid_key, entry in group.items():
                assert entry.parent is worker_script.users
                assert entry.parent.parent is worker_script
                assert worker_script.users[uid_key] is entry
            raise RuntimeError("batch-fail")

    assert len(worker_script.users) == 0
    assert all(not item.is_locked for item in host_script.users.values())
    assert collection_events == []


@pytest.fixture
def worker_test_secret_provider(monkeypatch):
    """只替换系统加解密；仍执行加密字段、序列化及脱敏逻辑。"""
    from app.utils.common import security

    monkeypatch.setattr(security, "dpapi_encrypt", lambda value: value.encode().hex())
    monkeypatch.setattr(
        security, "dpapi_decrypt", lambda value: bytes.fromhex(value).decode()
    )


@pytest.mark.asyncio
async def test_worker_config_exposes_readonly_globals_and_strips_secrets(
    tmp_path, worker_test_secret_provider, config_loopback
):
    import json

    from app.core.config.manager import sanitize_proxy_address
    from app.models.config import GlobalConfig
    from app.models.config.queue import Webhook
    from app.task.runtime.config_client import ConfigClient
    from app.task.runtime.config_host import ConfigSession

    setting = GlobalConfig.build(
        payload={
            "Function": {"IfSilence": True},
            "Update": {
                "GitHubMirror": "Off",
                "MirrorChyanCDK": "cdk-top-secret-value",
                "ProxyAddress": "http://alice:hunter2@127.0.0.1:7890",
            },
            "Notify": {
                "IfSendStatistic": True,
                "AuthorizationCode": "mail-auth-secret",
                "CMCCNewMsgApiKey": "cmcc-api-secret",
                "KoishiToken": "koishi-token-secret",
                "ServerChanKey": "serverchan-secret-key",
                "OpenClawQQClientSecret": "qq-client-secret",
                "FromAddress": "from-secret@example.invalid",
                "ToAddress": "to-secret@example.invalid",
            },
            "WindowsCredentials": {"DesktopSession": {"user": "win-cred-secret"}},
            "Data": {
                "ShareAppearanceUploads": '{"u": {"a": {"fileKey": "share-secret"}}}'
            },
        }
    )
    await setting.activate()
    setting.Notify_CustomWebhooks.add(
        Webhook,
        payload={
            "Data": {
                "Url": "https://hooks.example.invalid/webhook-secret-token",
                "Headers": '{"Authorization": "Bearer webhook-secret"}',
            }
        },
    )
    await setting.Notify_CustomWebhooks.commit()

    assert sanitize_proxy_address("http://alice:hunter2@127.0.0.1:7890") is None
    assert sanitize_proxy_address("127.0.0.1:7890") == "http://127.0.0.1:7890"
    assert (
        sanitize_proxy_address("socks5://127.0.0.1:1080") == "socks5://127.0.0.1:1080"
    )

    session = ConfigSession()
    view = session.attach(
        setting,
        current=lambda: True,
        inputs={
            "Update": {
                "ProxyAddress": (
                    sanitize_proxy_address(setting.Update.ProxyAddress) or ""
                )
            }
        },
        shared=True,
    )

    class _SessionHost:
        def __init__(self, cfg: ConfigSession) -> None:
            self.config = cfg

        async def dispatch(self, method: str, data: dict):
            return await self.config.dispatch(method, data)

    from tests.core.test_execution_session_account_resources import Loopback

    host_stub = _SessionHost(session)
    bridge = config_loopback(Loopback(host_stub), host_stub)
    client = ConfigClient(bridge)
    remote = client.mount(cls=GlobalConfig, view=view)
    try:
        assert remote.Function.IfSilence is True
        assert remote.Update.GitHubMirror == "Off"
        assert remote.Update.ProxyAddress == ""
        setting.Update.ProxyAddress = "127.0.0.1:7890"
        await setting.commit()
        # 已启动的执行器继续使用创建时过滤后的代理值。
        assert remote.Update.ProxyAddress == ""
        setting.Update.ProxyAddress = "http://alice:hunter2@127.0.0.1:7890"
        await setting.commit()
        assert remote.Update.ProxyAddress == ""
        assert remote.Update.MirrorChyanCDK == ""
        assert remote.Notify.IfSendStatistic is True
        assert remote.Notify.ServerChanKey == ""
        assert remote.Notify.AuthorizationCode == ""
        assert remote.Notify.ToAddress == ""
        assert not remote.WindowsCredentials.DesktopSession
        assert not remote.Data.ShareAppearanceUploads
        assert len(remote.Notify_CustomWebhooks) == 0

        dumped = json.dumps(remote.model_dump(mode="json"), ensure_ascii=False)
        dumped_json = remote.model_dump_json()
        for text in (json.dumps(view), dumped, dumped_json):
            for secret in (
                "cdk-top-secret-value",
                "alice",
                "hunter2",
                "mail-auth-secret",
                "cmcc-api-secret",
                "koishi-token-secret",
                "serverchan-secret-key",
                "qq-client-secret",
                "from-secret@example.invalid",
                "to-secret@example.invalid",
                "win-cred-secret",
                "share-secret",
                "webhook-secret-token",
                "webhook-secret",
            ):
                assert secret not in text
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_worker_plugin_services_assembly_and_host_guard(
    tmp_path, monkeypatch, worker_test_secret_provider
):
    import importlib
    import os
    import sys
    from pathlib import Path
    from uuid import uuid4

    from app.config import ConfigCollection, config_manager
    from app.core import Config, Plugin
    from app.models.config import PluginRecord
    from app.models.config.game import GameEntry
    from app.models.config.plan import PlanEntry
    from app.models.config.setting import GlobalConfig
    from app.models.task import TaskItem
    from app.plugin.types import PluginState
    from app.task.runtime import mirror
    from app.task.runtime.host import (
        RemoteL3Runner,
    )
    from app.task.runtime.plugins import collect_service_plugins

    plugin_mod = tmp_path / "demo_service_plugins.py"
    plugin_mod.write_text(
        """
from typing import Annotated
from pydantic import Field
from auto_mas_core import (
    ConfigCollection,
    ConfigGroup,
    ExtensionPlugin, ToolDecl, ToolEntry, ToolPlugin,
    Plugin,
    PluginConfig,
    ScriptAdapterPlugin,
    ScriptEntry,
    ScriptTypeDecl,
    TaskMode,
    UserEntry,
    UserExpander,
    collection,
    encrypted,
)
from auto_mas_core.plugin import services as plugin_services
from app.execution_session.errors import SessionUnsupported

SLOT = {"resolver": None}
TEARDOWN_LOG = []


class UpstreamCfg(PluginConfig):
    class InfoFields(ConfigGroup):
        endpoint: str = Field(default="https://example.invalid")
        api_token: Annotated[str, encrypted()] = Field(default="")

    info: InfoFields = Field(default_factory=InfoFields)


class UpstreamPlugin(ExtensionPlugin):
    config_class = UpstreamCfg
    provides_services = {"demo.upstream.v1.ping": "ping"}

    def ping(self):
        return (self.config.info.endpoint, self.config.info.api_token)

    async def on_teardown(self):
        TEARDOWN_LOG.append("upstream")


class OptionalTool(ToolPlugin):
    tool_type_key = "demo_optional"
    decl = ToolDecl(tool_class=ToolEntry)
    provides_services = {"demo.tool.capture": "capture"}

    async def capture(self):
        return None


class DownstreamEnginePlugin(ExtensionPlugin):
    requires = ("demo.script.v1.contract",)
    provides_services = {"demo.engine.v1.run": "run_engine"}

    async def on_enable(self):
        self.run_engine = lambda value: f"engine:{value}"

    async def on_teardown(self):
        TEARDOWN_LOG.append("engine")


class DemoUser(UserEntry):
    pass


class DemoScript(ScriptEntry):
    users: ConfigCollection[DemoUser] = collection(DemoUser)


class DemoExpander(UserExpander):
    async def main_task(self):
        assert SLOT["resolver"] is not None
        assert Plugin.services.get("demo.missing") is None
        assert await Plugin.services.get("demo.tool.capture")() is None
        assert SLOT["resolver"].require("demo.upstream.v1.ping")() == (
            "https://service.example",
            "",
        )
        assert Plugin.services.get("demo.engine.v1.run")("ok") == "engine:ok"
        assert "demo.script.v1.contract" in plugin_services.list_services()
        assert Plugin.script_decl(self.script_config) is DemoScriptPlugin.decl
        for forbidden in (
            "game_types",
            "install",
            "enable",
            "disable",
            "uninstall",
            "reload",
            "load",
            "unload",
            "http",
        ):
            try:
                getattr(Plugin, forbidden)
            except SessionUnsupported:
                pass
            else:
                raise AssertionError(f"Plugin.{forbidden} should be blocked")
        for forbidden in ("register", "unregister", "unregister_owner", "seal"):
            try:
                getattr(Plugin.services, forbidden)
            except SessionUnsupported:
                pass
            else:
                raise AssertionError(f"Plugin.services.{forbidden} should be blocked")

    def build_worker(self, user, config, *, device):
        raise NotImplementedError


class DemoScriptPlugin(ScriptAdapterPlugin):
    config_class = UpstreamCfg
    script_type_key = "DemoServiceScript"
    requires = ("demo.upstream.v1.ping",)
    wants = ("demo.tool.capture","demo.missing")
    provides_services = {"demo.script.v1.contract": "contract"}
    decl = ScriptTypeDecl(
        script_type=DemoScript,
        user_type=DemoUser,
        expander_class=DemoExpander,
        supported_modes=(TaskMode.AUTO_PROXY,),
    )

    @staticmethod
    def contract():
        return 1

    async def on_enable(self):
        assert self.config.info.endpoint == "https://root.example"
        assert self.config.info.api_token == ""
        SLOT["resolver"] = self.services

    async def on_teardown(self):
        SLOT["resolver"] = None
        TEARDOWN_LOG.append("script")
""",
        encoding="utf-8",
    )

    monkeypatch.syspath_prepend(str(tmp_path))
    demo = importlib.import_module("demo_service_plugins")
    try:
        upstream_cfg = demo.UpstreamCfg.build(
            payload={
                "info": {
                    "endpoint": "https://service.example",
                    "api_token": "plugin-secret-token",
                }
            }
        )
        await upstream_cfg.activate()

        upstream_rec = PluginRecord.build(
            uid=uuid4(),
            payload={
                "info": {
                    "plugin_name": "demo_upstream",
                    "state": PluginState.ENABLED,
                }
            },
        )
        await upstream_rec.activate()
        upstream_rec._plugin_cls = demo.UpstreamPlugin
        upstream_rec._config = upstream_cfg

        script_rec = PluginRecord.build(
            uid=uuid4(),
            payload={
                "info": {
                    "plugin_name": "demo_script",
                    "state": PluginState.ENABLED,
                    "requires": ["demo.upstream.v1.ping"],
                    "wants": ["demo.tool.capture", "demo.missing"],
                }
            },
        )
        await script_rec.activate()
        script_rec._plugin_cls = demo.DemoScriptPlugin
        script_rec._config = demo.UpstreamCfg.build(
            payload={
                "info": {"endpoint": "https://root.example", "api_token": "root-secret"}
            }
        )
        await script_rec._config.activate()

        tool_rec = PluginRecord.build(
            uid=uuid4(),
            payload={
                "info": {"plugin_name": "demo_optional", "state": PluginState.ENABLED}
            },
        )
        await tool_rec.activate()
        tool_rec._plugin_cls = demo.OptionalTool

        engine_rec = PluginRecord.build(
            uid=uuid4(),
            payload={
                "info": {
                    "plugin_name": "demo_engine",
                    "state": PluginState.ENABLED,
                    "requires": ["demo.script.v1.contract"],
                }
            },
        )
        await engine_rec.activate()
        engine_rec._plugin_cls = demo.DownstreamEnginePlugin

        monkeypatch.setattr(
            Plugin,
            "list_plugins",
            lambda: [upstream_rec, script_rec, tool_rec, engine_rec],
        )
        monkeypatch.setattr(
            Plugin,
            "registered_script",
            lambda rec: (
                (demo.DemoScriptPlugin.script_type_key, demo.DemoScriptPlugin.decl)
                if rec is script_rec
                else None
            ),
        )

        scripts = ConfigCollection.build([demo.DemoScript])
        await scripts.activate()
        entry_uid = scripts.add(demo.DemoScript, uid=uuid4())
        await scripts.commit()
        entry = scripts[entry_uid]
        games = ConfigCollection.build([GameEntry])
        plans = ConfigCollection.build([PlanEntry])
        await games.activate()
        await plans.activate()
        setting = GlobalConfig.build()
        await setting.activate()
        monkeypatch.setattr(Config, "ScriptConfig", scripts)
        monkeypatch.setattr(Config, "GameConfig", games)
        monkeypatch.setattr(Config, "PlanConfig", plans)
        monkeypatch.setattr(Config, "setting", setting)
        monkeypatch.setitem(config_manager._collections, "ScriptConfig", scripts)
        monkeypatch.setitem(config_manager._collections, "games", games)
        monkeypatch.setitem(config_manager._collections, "PlanConfig", plans)
        plugin_name, specs = collect_service_plugins(entry)
        assert plugin_name == "demo_script"
        assert [(item["name"], item["phase"]) for item in specs] == [
            ("demo_upstream", "before"),
            ("demo_optional", "before"),
            ("demo_engine", "after"),
        ]
        assert all("config" not in spec for spec in specs)

        task = TaskItem.build()
        await task.activate()
        sid = task.scripts.add(
            TaskScriptItem,
            payload={
                "info": {
                    "script_id": str(entry.uid),
                    "script_type": demo.DemoScriptPlugin.script_type_key,
                    "name": "Demo",
                    "execution_session": child,
                }
            },
        )
        await task.scripts.commit()
        runner = RemoteL3Runner(task.scripts[sid], entry)
        tree_snapshot = mirror.snapshot(task.scripts[sid], runner.config)
        script_view = runner.config.attach(entry, current=lambda: True)
        views = {
            rec.info.plugin_name: runner.config.attach(
                rec._config, current=lambda: True, shared=True
            )
            for rec in (upstream_rec, script_rec)
        }
    finally:
        sys.modules.pop("demo_service_plugins", None)

    root = Path(__file__).resolve().parents[2]
    import_roots = [
        str(tmp_path),
        str(root),
        str(root / "plugins/auto_mas_core/src"),
        *[os.path.abspath(p) for p in sys.path if p],
    ]
    request = {
        "type": "run",
        "game": None,
        "plugin_configs": views,
        "module": "demo_service_plugins:DemoScriptPlugin",
        "plugin_name": "demo_script",
        "service_plugins": specs,
        "version": "v5.10.0-test",
        "proxy": None,
        "import_roots": import_roots,
        "paths": {
            "source_root": str(root),
            "work_path": str(tmp_path),
            "data_path": str(tmp_path / "data"),
            "cwd": str(tmp_path),
        },
        "tree": tree_snapshot,
        "config_session": runner.config.epoch,
        "script_view": script_view,
        "setting_view": runner.config.attach(
            setting, current=lambda: Config.setting is setting, shared=True
        ),
        "collections": runner._collection_views(set()),
    }
    code = """
from app.execution_session.worker_entry import main
main()
import demo_service_plugins
assert demo_service_plugins.TEARDOWN_LOG == ["engine", "script", "upstream"]
"""
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join([*import_roots, env.get("PYTHONPATH", "")])
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        code,
        "--execution-worker",
        cwd=tmp_path,
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        await asyncio.wait_for(runner.drive(process, request), timeout=30)
    finally:
        process.stdin.close()
        await asyncio.wait_for(process.wait(), timeout=10)
    assert process.returncode == 0


@pytest.mark.asyncio
async def test_slot_idx_commit_uses_host_field_range_and_recovers_after_rejection(
    config_loopback,
):
    from typing import Annotated
    from uuid import uuid4

    from pydantic import Field

    from app.config import ConfigCollection, collection, config_manager
    from app.models.config import UserEntry
    from app.models.task import TaskUserItem
    from app.task.runtime.clients import Accounts
    from app.task.runtime.host import RemoteL3Runner

    class SlotUser(UserEntry):
        class InfoFields(UserEntry.Info):
            name: str = Field(default="原名")
            slot_idx: Annotated[int, Field(ge=-1, le=9999)] = Field(default=-1)

        info: InfoFields = Field(default_factory=InfoFields)

    class SlotScript(ScriptEntry):
        users: ConfigCollection[SlotUser] = collection(SlotUser)

    host_script = SlotScript.build(uid=uuid4())
    await host_script.activate()
    account = host_script.users.add(SlotUser)
    await host_script.users.commit()

    worker_script = SlotScript.build(uid=host_script.uid)
    await worker_script.activate()

    script = TaskScriptItem.build()
    await script.activate()
    uid = script.users.add(TaskUserItem, payload={"info": {"user_id": str(account)}})
    await script.users.commit()
    runner = RemoteL3Runner(script, host_script)

    from contextvars import copy_context

    host_context = copy_context()

    class Loopback:
        statistics = set()

        def close_owner(self, epoch, owner):
            pass

        async def call(self, method, **data):
            assert not config_manager.in_transaction
            return await asyncio.create_task(
                runner.dispatch(method, data), context=host_context
            )

    loopback = config_loopback(Loopback(), runner)
    async with Accounts(loopback, SlotUser, script_entry=worker_script).open(
        script.users[uid]
    ) as user:
        assert user is not None
        from app.config import ConfigAggregateError

        user.info.slot_idx = 1001
        await user.commit()
        assert host_script.users[account].info.slot_idx == 1001
        for bad_value in (-5, 1.5, None, 10000):
            with pytest.raises(ConfigAggregateError):
                user.info.slot_idx = bad_value
                await user.commit()
        user.info.name = "更新账号"
        await user.commit()
        assert host_script.users[account].info.name == "更新账号"
        assert host_script.users[account].info.slot_idx == 1001
        # 模型允许回到「未分配」，分身和主桌面对同一操作使用同一约束。
        user.info.slot_idx = -1
        await user.commit()
        assert host_script.users[account].info.slot_idx == -1
    await runner.config.close()


@pytest.mark.asyncio
async def test_record_resource_failure_uses_user_history_rpc_in_worker(monkeypatch):
    from unittest.mock import AsyncMock
    from uuid import uuid4

    from app.core import History
    from app.models.config import UserEntry
    from app.models.task import TaskUserItem
    from app.task import history_core
    from app.task.runtime.clients import Accounts, HistorySession
    from app.task.runtime.host import RemoteL3Runner

    host_script = ScriptEntry.build(uid=uuid4())
    await host_script.activate()
    account = host_script.users.add(UserEntry)
    await host_script.users.commit()

    script = TaskScriptItem.build(payload={"info": {"name": "测试托管"}})
    await script.activate()
    uid = script.users.add(
        TaskUserItem,
        payload={"info": {"user_id": str(account), "name": "测试账号"}},
    )
    await script.users.commit()
    user = script.users[uid]
    runner = RemoteL3Runner(script, host_script)

    recorded = []

    async def fake_record(item):
        recorded.append(item)

    monkeypatch.setattr(History, "record", AsyncMock(side_effect=fake_record))

    class Loopback:
        statistics = set()

        def close_owner(self, epoch, owner):
            pass

        async def call(self, method, **data):
            return await runner.dispatch(method, data)

    loopback = Loopback()
    session = HistorySession(loopback)

    async with Accounts(loopback, UserEntry).open(user):
        await history_core.record_resource_failure(
            script,
            user,
            stage="账号",
            error=RuntimeError("设备启动失败"),
            history=session,
        )
        assert len(recorded) == 1
        assert recorded[0].status == "error"
        assert recorded[0].username == "测试账号"
        assert recorded[0].script_name == "测试托管"
        assert "账号游戏资源准备失败" in recorded[0].message
        assert "设备启动失败" in recorded[0].message
        assert recorded[0].attachments == []

        # 子执行器内即使未显式传 history 参数，也走子执行器 HistorySession RPC。
        monkeypatch.setattr("app.task.runtime.services.is_worker", lambda: True)
        monkeypatch.setattr(history_core, "History", session)
        await history_core.record_resource_failure(
            script,
            user,
            stage="账号",
            error=RuntimeError("隐式会话失败"),
        )
        assert len(recorded) == 2
        assert "隐式会话失败" in recorded[1].message

    # 账号租约释放后，历史写入会被宿主拒绝且 record_resource_failure 不抛未捕获异常。
    await history_core.record_resource_failure(
        script,
        user,
        stage="账号",
        error=RuntimeError("租约外失败"),
        history=session,
    )
    assert len(recorded) == 2


def test_collect_worker_local_plugins_scopes_to_used_plugins_and_blocks_needs_reload(
    monkeypatch, tmp_path
):
    import sys
    from types import SimpleNamespace

    from app.core import Plugin
    from app.plugin.types import PluginCodeDrift, PluginState
    from app.task.runtime.plugins import (
        collect_worker_import_roots,
        collect_worker_local_plugins,
    )

    script_src = tmp_path / "script" / "src"
    svc_src = tmp_path / "svc" / "src"
    unrelated_src = tmp_path / "unrelated" / "src"
    wheel_src = tmp_path / "wheel" / "src"
    core_src = tmp_path / "core" / "src"
    missing_src = tmp_path / "missing" / "src"
    for directory in (script_src, svc_src, unrelated_src, wheel_src, core_src):
        directory.mkdir(parents=True)

    def make_record(
        name,
        import_name,
        *,
        state=PluginState.ENABLED,
        source="local",
        is_core=False,
        code_drift=PluginCodeDrift.NORMAL,
        project_dir=None,
    ):
        return SimpleNamespace(
            info=SimpleNamespace(
                plugin_name=name,
                import_name=import_name,
                state=state,
                source=source,
                is_core=is_core,
                code_drift=code_drift,
            ),
            _project_dir=project_dir,
        )

    records = [
        make_record("script-plugin", "script_pkg", project_dir=script_src),
        make_record("svc-plugin", "svc_pkg", project_dir=svc_src),
        make_record("script-plugin", "script_pkg", project_dir=script_src),
        make_record(
            "unrelated-dirty",
            "dirty_pkg",
            code_drift=PluginCodeDrift.NEEDS_RELOAD,
            project_dir=unrelated_src,
        ),
        make_record("wheel-plugin", "wheel_pkg", source="pypi", project_dir=wheel_src),
        make_record("core-plugin", "core_pkg", is_core=True, project_dir=core_src),
        make_record("missing-plugin", "missing_pkg", project_dir=missing_src),
    ]
    monkeypatch.setattr(Plugin, "list_plugins", lambda: records)
    monkeypatch.setattr(
        sys,
        "path",
        [str(tmp_path / "host_lib"), str(script_src), ""],
    )

    # 无关插件即使处于待重载也不拦截，且不进入 local_plugins 或 import_roots。
    local_plugins = collect_worker_local_plugins(
        ["script-plugin", "svc-plugin", "wheel-plugin", "core-plugin"]
    )
    assert local_plugins == [
        {"name": "script_pkg", "import_root": str(script_src.resolve())},
        {"name": "svc_pkg", "import_root": str(svc_src.resolve())},
    ]
    assert collect_worker_import_roots(local_plugins) == [
        str(script_src.resolve()),
        str(svc_src.resolve()),
        str((tmp_path / "host_lib").resolve()),
    ]

    # 本次实际用到的本地插件已编辑未重载时，必须拒绝启动分身并提示重载。
    records[1].info.code_drift = PluginCodeDrift.NEEDS_RELOAD
    with pytest.raises(SessionUnavailable, match="svc-plugin.*重载"):
        collect_worker_local_plugins(["script-plugin", "svc-plugin"])

    # 移走本地覆盖目录后，发现阶段会把 source 切回安装包并标为 NEEDS_RELOAD；
    # 分身必须先检查待重载状态，不能抢先切回安装版。
    records[1].info.code_drift = PluginCodeDrift.NORMAL
    records[4].info.code_drift = PluginCodeDrift.NEEDS_RELOAD
    with pytest.raises(SessionUnavailable, match="wheel-plugin.*重载"):
        collect_worker_local_plugins(["script-plugin", "wheel-plugin"])
    # 无关的已安装待重载插件仍不拦截。
    assert collect_worker_local_plugins(["script-plugin"]) == [
        {"name": "script_pkg", "import_root": str(script_src.resolve())}
    ]


def test_collect_worker_game_modules_includes_script_and_account_bindings(
    monkeypatch, tmp_path
):
    from types import SimpleNamespace
    from uuid import uuid4

    from app.config import UiVisibility
    from app.core import Config, Plugin
    from app.plugin.types import PluginCodeDrift, PluginState
    from app.task.runtime.plugins import (
        collect_worker_game_modules,
        collect_worker_local_plugins,
    )

    game_src = tmp_path / "game_adapter" / "src"
    game_src.mkdir(parents=True)
    user_id = uuid4()
    game_id = uuid4()

    class AccountGameConfig:
        __module__ = "acct_game_pkg.config"

    class AccountGameControl:
        __module__ = "acct_game_pkg.control"

    acct_game = AccountGameConfig()
    acct_game.info = SimpleNamespace(type="client")
    acct_game._control = AccountGameControl()

    owner = SimpleNamespace(
        game=SimpleNamespace(game_id=game_id),
        _ui_visibility=lambda group, field: UiVisibility.SHOW,
    )
    entry = SimpleNamespace(users={user_id: owner})
    script = SimpleNamespace(
        users={"u1": SimpleNamespace(info=SimpleNamespace(user_id=user_id))}
    )
    reserved_game = {
        "config": ["script_game_pkg.config", "ScriptGame"],
        "control": ["script_game_pkg.control", "ScriptGameControl"],
    }
    monkeypatch.setattr(Config, "GameConfig", {game_id: acct_game}, raising=False)

    modules = collect_worker_game_modules(entry, script, reserved_game)
    assert modules == {"script_game_pkg", "acct_game_pkg"}

    record = SimpleNamespace(
        info=SimpleNamespace(
            plugin_name="acct-game",
            import_name="acct_game_pkg",
            state=PluginState.ENABLED,
            source="local",
            is_core=False,
            code_drift=PluginCodeDrift.NORMAL,
        ),
        _project_dir=game_src,
    )
    monkeypatch.setattr(Plugin, "list_plugins", lambda: [record])
    assert collect_worker_local_plugins([], modules) == [
        {"name": "acct_game_pkg", "import_root": str(game_src.resolve())}
    ]
    record.info.code_drift = PluginCodeDrift.NEEDS_RELOAD
    with pytest.raises(SessionUnavailable, match="acct-game.*重载"):
        collect_worker_local_plugins([], modules)


def test_local_plugin_source_import_bypasses_stale_bytecode_after_reload(
    monkeypatch, tmp_path
):
    import importlib
    import os
    import py_compile
    import sys
    import time

    from app.utils.common.source_import import prefer_package_source

    pkg_name = "mas_test_reload_sync_pkg"
    import_root = tmp_path / "src"
    pkg_dir = import_root / pkg_name
    pkg_dir.mkdir(parents=True)
    init_file = pkg_dir / "__init__.py"
    init_file.write_text('VERSION = "v1"\n', encoding="utf-8")
    py_compile.compile(str(init_file), doraise=True)

    # 覆盖源码为 v2，但把源码 mtime 拨早以保留陈旧的 v1 .pyc。
    pyc_file = next((pkg_dir / "__pycache__").glob("__init__.*.pyc"))
    init_file.write_text('VERSION = "v2"\n', encoding="utf-8")
    older = time.time() - 60
    os.utime(init_file, (older, older))
    os.utime(pyc_file, (older + 30, older + 30))

    monkeypatch.setattr(sys, "meta_path", list(sys.meta_path))
    monkeypatch.setattr(sys, "path", [str(import_root), *sys.path])
    sys.modules.pop(pkg_name, None)
    try:
        prefer_package_source(pkg_name, import_root)
        module = importlib.import_module(pkg_name)
        assert module.VERSION == "v2"
    finally:
        sys.modules.pop(pkg_name, None)


@pytest.mark.asyncio
async def test_unconfirmed_logoff_background_recheck_clears_slot_once_login_ends():
    from unittest.mock import AsyncMock

    from app.execution_session.errors import SessionCleanupUnconfirmed

    manager = ExecutionSessionManager(
        grace=0, recheck_interval=0.01, recheck_timeout=1.0
    )
    provider = Child()
    provider.ready.set()
    provider.request_close = AsyncMock(
        return_value=CloseResult(False, "logoff_unconfirmed")
    )
    checks = iter([False, True])
    verify_calls = 0

    async def verify_closed(_session):
        nonlocal verify_calls
        verify_calls += 1
        return next(checks, True)

    provider.verify_closed = verify_closed
    manager.register(provider)

    lease = await manager.acquire_session_lease(child)
    lease.release()
    with pytest.raises(SessionCleanupUnconfirmed, match="logoff_unconfirmed"):
        await manager.settle_idle()
    assert manager.cleanup_pending(child)

    for _ in range(50):
        if not manager.active:
            break
        await asyncio.sleep(0.01)
    assert not manager.active
    assert not manager.cleanup_pending(child)
    assert verify_calls == 2
    provider.request_close.assert_awaited_once()


@pytest.mark.asyncio
async def test_worker_spawn_retries_when_task_exits_before_pipe(monkeypatch, tmp_path):
    import sys

    if sys.platform != "win32":
        pytest.skip("需要 pywintypes / Windows 执行器模块")

    import pywintypes

    from app.execution_session import windows_session
    from app.execution_session.child_session import worker as worker_mod
    from app.execution_session.types import WorkerLaunchSpec

    class FakePipe:
        def __init__(self) -> None:
            self.closed = False

        def Close(self) -> None:
            self.closed = True

    class FakeRunningTask:
        def __init__(self, state: int) -> None:
            self.State = state
            self.stopped = False

        def Refresh(self) -> None:
            pass

        def Stop(self) -> None:
            self.stopped = True

    class FakeFolder:
        def __init__(self, delete_error: Exception | None = None) -> None:
            self.delete_error = delete_error
            self.deleted: list[str] = []

        def DeleteTask(self, name: str, flags: int) -> None:
            self.deleted.append(name)
            if self.delete_error is not None:
                raise self.delete_error

    pipes: list[FakePipe] = []
    attempts = 0
    gone_com_error = pywintypes.com_error(
        -2147352567,
        "发生意外。",
        (0, None, None, None, 0, -2147024894),
        None,
    )

    def fake_create_pipe(_sid=None):
        p = FakePipe()
        pipes.append(p)
        return rf"\\.\pipe\test-{len(pipes)}", p

    def fake_run_executor(*args, record_running=None, **kwargs):
        nonlocal attempts
        attempts += 1
        task = FakeRunningTask(state=3 if attempts == 1 else 4)
        if record_running is not None:
            record_running(task)
        return (
            FakeFolder(delete_error=gone_com_error if attempts == 1 else None),
            f"t{attempts}",
        )

    def fake_connect_pipe(_pipe, _overlapped):
        if attempts == 1:
            raise pywintypes.error(536, "ConnectNamedPipe", "pipe listening")
        return 0

    class FakeWorker:
        def __init__(self, session, pid, pipe, log=None) -> None:
            self.session = session
            self.pid = pid
            self.pipe = pipe

    monkeypatch.setattr(worker_mod, "_COLD_RETRY_DELAY_SECONDS", 0.01)
    monkeypatch.setattr(worker_mod, "_PIPE_WAIT_SECONDS", 5.0)
    monkeypatch.setattr(worker_mod, "create_executor_pipe", fake_create_pipe)
    monkeypatch.setattr(worker_mod, "run_executor", fake_run_executor)
    monkeypatch.setattr(worker_mod.win32pipe, "ConnectNamedPipe", fake_connect_pipe)
    monkeypatch.setattr(worker_mod, "client_pid", lambda *_args: 43210)
    monkeypatch.setattr(worker_mod, "Worker", FakeWorker)
    monkeypatch.setattr(windows_session, "verify_local_login", lambda *_args: None)

    ready = ReadySession(
        ExecutionSessionSpec.resolve("local_user:user3"),
        9,
        "S-1-5-21-1-2-3-1010",
        9001,
    )
    spec = WorkerLaunchSpec(
        python=tmp_path / "python.exe",
        source_root=tmp_path,
        work_path=tmp_path,
        data_path=tmp_path,
        cwd=tmp_path,
    )
    result = await worker_mod.spawn(ready, spec, local_worker_sid="S-1-5-21-1-2-3-1010")
    assert isinstance(result, FakeWorker)
    assert result.pid == 43210
    assert attempts == 2
    assert pipes[0].closed is True
    assert pipes[1].closed is False


@pytest.mark.asyncio
async def test_chunked_call_requires_complete_ordered_message(monkeypatch):
    from app.execution_session import protocol
    from app.execution_session.errors import SessionUnavailable

    monkeypatch.setattr(protocol, "_MAX_FRAME", 1024)
    request = {"type": "call", "method": "cfg.commit", "value": "测试🙂" * 600}
    chunks = protocol.packets(request)
    assert len(chunks) > 2

    async def read(parts):
        reader = asyncio.StreamReader()
        reader.feed_data(b"".join(parts))
        reader.feed_eof()
        return await protocol.receive(reader)

    assert await read(chunks) == request
    with pytest.raises(asyncio.IncompleteReadError):
        await read(chunks[:-1])
    with pytest.raises(SessionUnavailable):
        await read(chunks[1:])


class _ConfigReadChannel:
    """保留真实配置请求和回执，暂不派送异步变更通知。"""

    def __init__(self, session):
        self.session = session
        self.loop = asyncio.get_running_loop()
        self.requests = []

    def close_owner(self, epoch, owner):
        pass

    async def call(self, method, **data):
        self.requests.append(method)
        return await asyncio.wrap_future(
            asyncio.run_coroutine_threadsafe(
                self.session.dispatch(method, data), self.loop
            )
        )

    def call_sync(self, method, data):
        self.requests.append(method)
        return asyncio.run_coroutine_threadsafe(
            self.session.dispatch(method, data), self.loop
        ).result(5)


@pytest.mark.asyncio
async def test_config_owner_follows_worker_thread_lifetime():
    from concurrent.futures import ThreadPoolExecutor
    from threading import current_thread

    from app.models.config import UserEntry
    from app.task.runtime.config_client import ConfigClient
    from app.task.runtime.config_host import ConfigSession

    closing = []

    class Channel(_ConfigReadChannel):
        def close_owner(self, epoch, owner):
            request = self.session.dispatch(
                "cfg.close_owner", {"epoch": epoch, "owner": owner}
            )
            closing.append(asyncio.run_coroutine_threadsafe(request, self.loop))

    host = UserEntry.build()
    await host.activate()
    session = ConfigSession()
    channel = Channel(session)
    client = ConfigClient(channel)
    view = session.attach(host, current=lambda: True, shared=True)
    local = client.mount(cls=UserEntry, view=view)

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            # 保留 Thread 引用，确保清理跟随线程退出，不依赖对象回收。
            thread = await channel.loop.run_in_executor(pool, current_thread)
            for _ in range(2):
                name = await channel.loop.run_in_executor(pool, lambda: local.info.name)
                assert name == host.info.name
            assert not closing
            assert len(session.owners) == 1
        assert not thread.is_alive()
        await asyncio.gather(*(asyncio.wrap_future(future) for future in closing))
        assert not session.owners
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_worker_thread_uses_host_transaction_and_original_workspace():
    from app.config import config_manager
    from app.config.core.remote import worker_bridge
    from app.models.config import UserEntry
    from app.task.runtime.config_client import ConfigClient
    from app.task.runtime.config_host import ConfigSession

    host = UserEntry.build()
    await host.activate()
    session = ConfigSession()
    client = ConfigClient(_ConfigReadChannel(session))
    view = session.attach(host, current=lambda: True, shared=True)
    local = client.mount(cls=UserEntry, view=view)
    initial = host.info.name

    async def change():
        with pytest.raises(RuntimeError):
            async with config_manager.transaction():
                local.info.name = "outer"
                await local.commit()
                parent = local.effective.info
                async with config_manager.transaction(new_boundary=True):
                    local.info.name = "inner"
                    await local.commit()
                    # 父分组已不是当前工作区。此处只能暂存，离开事务时须报漏提交。
                    parent.name = "uncommitted"
                    assert local.info.name == "inner"
        assert local.info.name == initial

    try:
        with worker_bridge(lambda: client):
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: asyncio.run(change())
            )
        assert host.info.name == initial
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_worker_collects_and_cancels_the_host_trigger(monkeypatch, tmp_path):
    from pydantic import Field

    from app.config import (
        ConfigEntry,
        ConfigGroup,
        Trigger,
        config_manager,
        trigger_field,
    )
    from app.config.core.manager import ConfigManager
    from app.config.core.remote import transaction_bridge
    from app.core.background_tasks import BackgroundTaskRegistry
    from app.task.runtime.config_client import ConfigClient
    from app.task.runtime.config_host import ConfigSession

    class Commands(ConfigGroup):
        run: Trigger = None

    class Job(ConfigEntry):
        commands: Commands = Field(default_factory=Commands)

        @trigger_field("commands.run")
        async def execute(self):
            await asyncio.Event().wait()

    dispatcher = ConfigManager()
    dispatcher.initialize_triggers(BackgroundTaskRegistry(), max_running=1)
    monkeypatch.setattr(config_manager, "_trigger_group", dispatcher._trigger_group)
    host = Job.build()
    await host.activate()
    config_manager.register_root(host, tmp_path / "job.yaml")
    session = ConfigSession()
    client = ConfigClient(_ConfigReadChannel(session))
    local = client.mount(cls=Job, view=session.attach(host, current=lambda: True))

    async def run():
        token = transaction_bridge.set(client)
        try:
            with config_manager.collect_trigger_tasks(local) as tasks:
                async with config_manager.transaction():
                    local.commands.run = True
                    assert not tasks
                uid = local.commands.run
                assert uid is not None and tasks == {"commands.run": uid}
            assert config_manager.active_trigger_count == 1
            assert (
                config_manager.write_trigger(
                    local.uid, group="commands", field="run", value=False
                )
                == uid
            )
        finally:
            transaction_bridge.reset(token)

    try:
        await asyncio.to_thread(asyncio.run, run())
    finally:
        await session.close()
        config_manager.unregister_root(host)
        await dispatcher.shutdown_triggers()


@pytest.mark.asyncio
async def test_worker_gate_defers_publication_callbacks_until_host_release():
    from app.config import config_manager
    from app.config.core.remote import transaction_bridge
    from app.models.config import UserEntry
    from app.task.runtime.config_client import ConfigClient
    from app.task.runtime.config_host import ConfigSession

    host = UserEntry.build()
    await host.activate()
    session = ConfigSession()
    client = ConfigClient(_ConfigReadChannel(session))
    local = client.mount(cls=UserEntry, view=session.attach(host, current=lambda: True))

    async def change():
        token = transaction_bridge.set(client)
        notifications = []
        try:
            async with config_manager.execution_gate():
                assert (
                    config_manager.owns_execution and not config_manager.in_transaction
                )
                async with config_manager.transaction():
                    local.info.name = "published"
                    await local.commit()
                    config_manager.on_commit(
                        lambda: notifications.append(local.info.name)
                    )
                assert local.info.name == "published"
                assert not notifications
            assert not config_manager.owns_execution
            assert notifications == ["published"]
        finally:
            transaction_bridge.reset(token)

    try:
        await asyncio.to_thread(asyncio.run, change())
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_worker_flush_is_decided_and_executed_only_by_host(tmp_path):
    from unittest.mock import AsyncMock

    from app.config import config_manager
    from app.config.core.manager import ConfigManager
    from app.config.core.remote import transaction_bridge
    from app.models.config.game import GameEntry
    from app.task.runtime.config_client import ConfigClient
    from app.task.runtime.config_host import ConfigSession

    session = ConfigSession()
    channel = _ConfigReadChannel(session)
    local = ConfigManager()
    local._debounced_save_impl = AsyncMock(return_value=[])

    visible = GameEntry.build()
    hidden = GameEntry.build()
    await visible.activate()
    await hidden.activate()
    path = tmp_path / "game.yaml"
    config_manager.register_root(visible, path)
    config_manager.register_root(hidden, tmp_path / "other.yaml")
    view = session.attach(visible, current=lambda: True, shared=True)

    async def save():
        client = ConfigClient(channel)
        game = client.mount(cls=GameEntry, view=view)
        token = transaction_bridge.set(client)
        try:
            async with local.transaction():
                with pytest.raises(RuntimeError):
                    await local.flush()
            written = {tmp_path / "previous.yaml"}
            await local.flush(written=written)
            assert written == {tmp_path / "previous.yaml", path}
            assert game.persist_path == path
            assert list(local.iter_persist_roots()) == [game]
            with pytest.raises(PermissionError):
                await local.export(tmp_path / "backup")
            with pytest.raises(PermissionError):
                local.register_root(game, tmp_path / "partial.yaml")
            with pytest.raises(PermissionError):
                local.unregister_root(game)
            assert game.persist_path == path
        finally:
            transaction_bridge.reset(token)

    try:
        await asyncio.to_thread(asyncio.run, save())
        assert channel.requests.count("cfg.flush") == 2
        assert channel.requests.count("cfg.export") == 1
        assert path.exists() and (tmp_path / "other.yaml").exists()
        assert not (tmp_path / "backup").exists()
        local._debounced_save_impl.assert_not_awaited()
    finally:
        await session.close()
        config_manager.unregister_root(visible)
        config_manager.unregister_root(hidden)


@pytest.mark.asyncio
async def test_shared_devices_read_one_current_view_per_query():
    from app.config.errors import DeletedNodeError
    from app.models.config.game import GameDeviceEntry, GameEntry
    from app.task.runtime.config_client import ConfigClient
    from app.task.runtime.config_host import ConfigSession

    host = GameEntry.build()
    await host.activate()
    first = host.devices.add(GameDeviceEntry, payload={"info": {"index": "first"}})
    await host.devices.commit()
    session = ConfigSession()
    channel = _ConfigReadChannel(session)
    current = True
    try:
        view = session.attach(host, current=lambda: current, shared=True)
        local = ConfigClient(channel).mount(cls=GameEntry, view=view)
        devices = local.devices
        second = host.devices.add(GameDeviceEntry, payload={"info": {"index": "next"}})
        await host.devices.commit()

        member = await asyncio.to_thread(devices.get, second)
        assert member is not None and member.uid == second
        assert channel.requests == ["cfg.read"]
        assert await asyncio.to_thread(lambda: devices.data[second]) is member
        host.devices.set_order([second, first])
        await host.devices.commit()
        channel.requests.clear()

        async def read_all():
            return list(devices.items())

        rows = await asyncio.to_thread(asyncio.run, read_all())
        assert [uid for uid, _ in rows] == [second, first]
        assert rows[0][1] is member
        assert channel.requests == ["cfg.read"]

        async def start_read():
            iterator = devices.values()
            assert next(iterator).uid == first
            await asyncio.sleep(0)
            return iterator

        # 宿主在迭代器暂停时删除尚未读取的成员。没有来自子端的写请求。
        host.devices.set_order([first, second])
        await host.devices.commit()
        pending = await asyncio.to_thread(asyncio.run, start_read())
        threaded = devices.values()
        assert (await asyncio.to_thread(next, threaded)).uid == first
        host.devices.remove(second)
        await host.devices.commit()
        assert await asyncio.to_thread(list, pending) == []
        assert await asyncio.to_thread(list, threaded) == []
        assert await asyncio.to_thread(len, devices) == 1
        assert not await asyncio.to_thread(lambda: "next" in devices)
        restored = host.devices.add(
            GameDeviceEntry, payload={"info": {"index": "next"}}
        )
        await host.devices.commit()
        replacement = await asyncio.to_thread(lambda: devices["next"])
        assert replacement.uid == second == restored and replacement is not member
        assert await asyncio.to_thread(lambda: member.deleted)

        # 撤销后，手里保留的成员也不能变成可单独提交的本地配置。
        current = False
        with pytest.raises(SessionUnavailable):
            await asyncio.to_thread(len, devices)
        assert devices.deleted and replacement.deleted
        with pytest.raises(DeletedNodeError):
            replacement.info.name = "已失效"
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_new_member_reads_host_commit_before_change_notification():
    from app.config import ConfigCollection, ConfigEntry, collection
    from app.models.config import UserEntry
    from app.task.runtime.config_client import ConfigClient
    from app.task.runtime.config_host import ConfigSession

    class Root(ConfigEntry):
        records: ConfigCollection[UserEntry] = collection(UserEntry)

    host = Root.build()
    await host.activate()
    ticket = await host.lock_x()
    session = ConfigSession()
    channel = _ConfigReadChannel(session)
    try:
        # 取锁时尚不存在的成员允许宿主单独修改。暂不派送异步通知。
        uid = host.records.add(UserEntry, payload={"info": {"name": "原值"}})
        await host.records.commit()
        view = session.attach(host, current=lambda: True, token=ticket.token)
        local = ConfigClient(channel).mount(cls=Root, view=view)
        member = await asyncio.to_thread(lambda: local.records[uid])
        assert channel.requests == ["cfg.read"]
        assert not await asyncio.to_thread(lambda: member.is_locked)
        ticket_s = await host.records[uid].lock_s()
        assert await asyncio.to_thread(lambda: member.is_locked)
        await host.records[uid].unlock(ticket_s)
        host.records[uid].info.name = "新值"
        await host.records[uid].commit()
        assert await asyncio.to_thread(lambda: member.info.name) == "新值"
        assert (await asyncio.to_thread(member.model_dump))["info"]["name"] == "新值"
    finally:
        await session.close()
        await host.unlock(ticket)


@pytest.mark.asyncio
async def test_cancelled_lock_receipt_keeps_next_remote_write_usable():
    from app.models.config import UserEntry
    from app.task.runtime.config_client import ConfigClient
    from app.task.runtime.config_host import ConfigSession

    host = UserEntry.build()
    await host.activate()
    session = ConfigSession()
    caller = asyncio.current_task()

    class DelayedReceipt:
        disconnected = False
        cancel_at = "cfg.lock"

        async def call(self, method, **data):
            receipt = await session.dispatch(method, data)
            if method == self.cancel_at or method == "cfg.cancel":
                self.cancel_at = None
                # 宿主已执行，请求方仍在等待回执；停止请求也可能在收尾期间再次到达。
                caller.cancel()
                await asyncio.sleep(0)
            return receipt

        def close_owner(self, epoch, owner):
            pass

    bridge = DelayedReceipt()
    client = ConfigClient(bridge)
    view = session.attach(host, current=lambda: True, shared=True)
    local = client.mount(cls=UserEntry, view=view)
    try:
        with pytest.raises(asyncio.CancelledError):
            await local.lock_x()
        assert not host.is_locked
        ticket = await local.lock_x()
        assert await local.try_lock_x() is None
        bridge.cancel_at = "cfg.unlock"
        with pytest.raises(asyncio.CancelledError):
            await local.unlock(ticket)
        assert not host.is_locked
        released = ticket
        ticket = await local.lock_x()
        with pytest.raises(ValueError):
            await local.unlock(released)
        assert host.is_locked
        await asyncio.create_task(local.unlock(ticket))
        await local.update(UserEntry.model_validate({"info": {"enabled": False}}))
        assert not host.is_locked and not host.info.enabled
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_scheduler_ticket_allows_writes_but_not_another_x_lock():
    from app.models.config import UserEntry
    from app.task.runtime.config_client import ConfigClient
    from app.task.runtime.config_host import ConfigSession

    host = UserEntry.build()
    await host.activate()
    outer = await host.lock_x(cascade=True)
    session = ConfigSession()
    client = ConfigClient(_ConfigReadChannel(session))
    view = session.attach(host, current=lambda: True, token=outer.token)
    local = client.mount(cls=UserEntry, view=view)
    try:
        # 调度票据允许写入，不能用它重复申请同一节点的独占锁。
        for entry in (host, local):
            assert await entry.try_lock_x() is None
            with pytest.raises(ValueError):
                await entry.lock_x()
        await local.update(UserEntry.model_validate({"info": {"enabled": False}}))
        assert not host.info.enabled
    finally:
        await session.close()
        assert host.is_locked
        await host.unlock(outer)
    assert not host.is_locked


@pytest.mark.asyncio
async def test_disconnect_while_first_config_request_is_queued():
    from app.task.runtime.config_host import ConfigSession

    session = ConfigSession()
    first = dict(epoch=session.epoch, owner="new", seq=1, leases=[], sync=False)
    async with asyncio.timeout(3):
        # 两者在同一轮排队，关闭连接时首个请求刚入队，执行者还未开始运行。
        reply, _ = await asyncio.gather(
            session.dispatch("cfg.begin", first), session.close()
        )
    assert reply["cancelled"]


@pytest.mark.asyncio
async def test_sync_transaction_heartbeat_follows_only_the_next_owner_request():
    from app.models.config import UserEntry
    from app.task.runtime.config_host import ConfigSession

    host = UserEntry.build()
    await host.activate()
    session = ConfigSession()
    try:
        view = session.attach(host, current=lambda: True, shared=True)
        target = dict(epoch=session.epoch, leases=[view["lease"]])
        writer = dict(target, owner="writer")
        start = dict(writer, seq=1, sync=True, thread=True)
        outer = await session.dispatch("cfg.begin", start)
        progress = asyncio.Event()
        assert session.watch_progress(progress) == "writer"

        # 查回执、重发旧请求、其他执行者读取配置都不能代替持有者推进事务。
        assert await session.dispatch("cfg.status", start) == outer
        assert await session.dispatch("cfg.begin", start) == outer
        read = await session.dispatch(
            "cfg.read",
            dict(
                target,
                owner="reader",
                seq=1,
                lease=view["lease"],
                node=view["tree"]["node"],
                field=["info", "name"],
            ),
        )
        assert read["value"] == host.info.name
        assert not progress.is_set()

        # 工作线程没有事件循环，嵌套事务和正常退出都应结束对应的探测。
        nested = dict(start, seq=2, tx=outer["tx"])
        inner = await session.dispatch("cfg.begin", nested)
        assert inner["tx"] != outer["tx"] and progress.is_set()
        restored = await session.dispatch(
            "cfg.end", dict(writer, seq=3, tx=inner["tx"], commit=True)
        )
        assert restored["tx"] == outer["tx"]
        progress.clear()
        assert session.watch_progress(progress) == "writer"
        done = await session.dispatch(
            "cfg.end", dict(writer, seq=4, tx=outer["tx"], commit=True)
        )
        assert done["tx"] is None and progress.is_set()
    finally:
        await session.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("worker_callback", [False, True], ids=["host", "worker"])
async def test_disconnect_during_commit_callback_releases_host_lock(worker_callback):
    from app.config import config_manager
    from app.models.config import UserEntry
    from app.task.runtime.config_host import ConfigSession

    host = UserEntry.build()
    await host.activate()
    started = asyncio.Event()
    finished = asyncio.Event()

    @host.connect(phase="runtime", group="info", field="enabled")
    def on_change(sender, event):
        @config_manager.on_commit
        async def wait_for_disconnect():
            started.set()
            await asyncio.Event().wait()

        config_manager.on_commit(finished.set)

    session = ConfigSession()
    view = session.attach(host, current=lambda: True, shared=True)
    target = {
        "epoch": session.epoch,
        "owner": "writer",
        "leases": [view["lease"]],
        "lease": view["lease"],
        "node": view["tree"]["node"],
    }
    try:
        lock = await session.dispatch(
            "cfg.lock", dict(target, seq=1, exclusive=True, cascade=False)
        )
        assert host.is_locked
        if worker_callback:
            await session.dispatch(
                "cfg.subscribe",
                dict(
                    target,
                    seq=2,
                    ref="watch",
                    guard=False,
                    disconnect=False,
                    options={"phase": "runtime", "group": "info", "field": "enabled"},
                ),
            )
        seq = 3 if worker_callback else 2
        target["locks"] = [lock["value"]]
        staged = await session.dispatch(
            "cfg.write", dict(target, seq=seq, field=["info", "enabled"], value=False)
        )
        assert not staged["errors"]
        pending = asyncio.create_task(
            session.dispatch("cfg.commit", dict(target, seq=seq + 1))
        )
        async with asyncio.timeout(3):
            progress = asyncio.Event()
            if worker_callback:
                # 没有显式事务。执行器收到了信号但业务线程未续传，I/O 存活也不足以保留写入口。
                assert "signal" in await pending
                assert session.watch_progress(progress) == target["owner"]
                assert not progress.is_set()
            else:
                await started.wait()
                assert session.watch_progress(progress) is None
            await session.close()
            assert progress.is_set() is worker_callback
            await pending
            assert not host.is_locked
            if worker_callback:
                assert host.info.enabled and not finished.is_set()
            else:
                assert finished.is_set() and not host.info.enabled
            await host.unlock(await host.lock_x())
            host.info.name = "下一轮"
            await host.commit()
            assert host.info.name == "下一轮"
    finally:
        await session.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("before_dispatch", [True, False])
async def test_cancelled_remote_commit_returns_unsent_work_to_same_owner(
    before_dispatch,
):
    from app.config import config_manager
    from app.execution_session.errors import SessionUnavailable
    from app.models.config import UserEntry
    from app.task.runtime.config_host import ConfigSession

    host = UserEntry.build()
    await host.activate()
    session = ConfigSession()
    view = session.attach(host, current=lambda: True)
    data = {
        "epoch": session.epoch,
        "owner": "task",
        "seq": 1,
        "leases": [view["lease"]],
        "lease": view["lease"],
        "node": view["tree"]["node"],
    }
    try:
        staged = await session.dispatch(
            "cfg.write", dict(data, field=["info", "enabled"], value=False)
        )
        assert not staged["errors"]
        data["seq"] = 2
        async with config_manager.transaction():
            if before_dispatch:
                # 两个请求先后入队，执行者拿到第一条请求时已经收到取消。
                result, cancelled = await asyncio.gather(
                    session.dispatch("cfg.commit", data),
                    session.dispatch("cfg.cancel", data),
                )
            else:
                pending = asyncio.create_task(session.dispatch("cfg.commit", data))
                async with asyncio.timeout(2):
                    while not config_manager._execution_waiters:
                        await asyncio.sleep(0)
                cancelled = await session.dispatch("cfg.cancel", data)
                result = await pending
            assert cancelled == result
            assert cancelled["cancelled"]
        assert host.info.enabled
        receipt = await session.dispatch("cfg.commit", {**data, "seq": 3})
        assert not host.info.enabled and receipt["effect"] == "published"
        await session.detach(view["lease"])
        with pytest.raises(SessionUnavailable):
            await session.dispatch("cfg.status", {**data, "seq": 3})
    finally:
        await session.close()
