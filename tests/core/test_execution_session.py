"""执行会话公共契约，不依赖 Windows 登录环境。"""

import asyncio
from typing import ClassVar

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.execution_session import router
from app.execution_session import ExecutionSessionManager, ExecutionSessionSpec
from app.execution_session.errors import (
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
from tests.support.retry_notifications import notification as notification
from tests.support.retry_notifications import set_enabled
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
    from app.execution_session.mirror import snapshot
    from app.models.schema import WSTaskCompletedData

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
    assert "user1" not in str(snapshot(script))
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
            capability.return_value = "unsupported_config"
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
            capability.return_value = None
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
async def test_general_migration_preserves_child_session_once(scheduler, monkeypatch):
    from uuid import uuid4

    from app.core import Config
    from app.core.config.upgrade import migrate_execution_sessions
    from app.models.config import GlobalConfig, QueueConfig

    _, _, queues, sid = scheduler
    missing = str(uuid4())
    setting = GlobalConfig.build(
        payload={"DesktopSession": {"Targets": [str(sid), missing]}}
    )
    await setting.activate()
    monkeypatch.setattr(Config, "setting", setting)
    monkeypatch.setattr(Config, "startup_notices", [])
    qid = queues.add(QueueConfig, payload={"Info": {"ExecutionSession": "desktop"}})
    await queues.commit()
    items = queues[qid].QueueItem
    old = items.add(QueueItem, payload={"Info": {"ScriptId": str(sid)}})
    await items.commit()
    await migrate_execution_sessions(Config)
    assert items[old].Info.ExecutionSession == "child_session"
    assert setting.DesktopSession.Targets == [missing]
    assert Config.ScriptConfig[sid].execution_session.target == "child_session"
    new = items.add(QueueItem, payload={"Info": {"ScriptId": str(sid)}})
    await items.commit()
    await migrate_execution_sessions(Config)
    assert items[new].Info.ExecutionSession == "inherit"
    assert Config.startup_notices == []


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


def test_worker_services_before_real_adapter_import(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    paths = [root, root / "plugins/auto_mas_core/src"]
    code = """
from app.execution_session.services import WorkerServices, install_worker_services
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

from app.task.general.adapter import GeneralAdapter
from app.task.general import AutoProxy
assert GeneralAdapter().script_type_key == "General"
assert AutoProxy.History is services.history
assert AutoProxy.Config is services.config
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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stage",
    [
        "script",
        "user",
        "derived",
        "derived_notify_failure",
        "host_derived",
        "logflow",
        "retry_enabled_after_snapshot",
        "retry_disabled_after_snapshot",
    ],
)
async def test_real_l3_replays_validation_and_derived_result(
    scheduler, tmp_path, monkeypatch, stage, notification
):
    import importlib
    import os
    import sys
    from contextlib import ExitStack, nullcontext
    from dataclasses import replace
    from unittest.mock import AsyncMock, Mock
    from uuid import uuid4

    from app.config import config_manager
    from app.core import Config, Notify, Plugin
    from app.core.task_manager import _TaskManager
    from app.models.task import TaskItem, TaskUserItem
    from app.task import script_expander
    from app.utils.common.io import read_dict_file

    module_name = f"synthetic_l3_adapter_{uuid4().hex}"
    (tmp_path / f"{module_name}.py").write_text(
        """import asyncio
from pathlib import Path
from typing import Annotated
from pydantic import Field, model_validator
from app.config import ConfigAggregateError, ConfigCollection, ConfigGroup, collection
from app.config.task_fields import _TaskField
from app.execution_session.services import is_worker
from app.models.config import ScriptEntry, UserEntry
from app.plugin.base.script import ScriptAdapterPlugin, ScriptTypeDecl
from app.task.mode_worker import AutoProxyWorker
from app.task.run_flow import begin_attempt
from app.task.user_expander import UserExpander


class Reports(UserEntry.Notify):
    if_send_six_star: bool = False


class Runtime(ConfigGroup):
    checkpoint: int = 0
    derived_result: int = 0
    derive_on_host: Annotated[bool, _TaskField.INPUT] = False
    host_multiplier: Annotated[int, _TaskField.HOST] = 0

    @model_validator(mode="after")
    def derive_result(self, info):
        if (info.context or {}).get("entry") is None:
            return self
        if self.__dict__["derive_on_host"]:
            # 这项宿主配置不下发，分身无结果差量，宿主却会另行算出一个值。
            multiplier = self.__dict__["host_multiplier"]
        elif is_worker():
            # 模拟只存在于分身的本轮读数，宿主不能靠重跑校验补回漏传。
            multiplier = 3
        else:
            return self
        object.__setattr__(
            self, "derived_result", self.__dict__["checkpoint"] * multiplier
        )
        return self


class SyntheticUserConfig(UserEntry):
    notify: Reports = Field(default_factory=Reports)
    result: Runtime = Field(default_factory=Runtime)


class SyntheticScriptConfig(ScriptEntry):
    class ExtraInfo(ConfigGroup):
        RootPath: str = ""

    Info: ExtraInfo = Field(default_factory=ExtraInfo)
    notify: Reports = Field(default_factory=Reports)
    users: ConfigCollection[SyntheticUserConfig] = collection(SyntheticUserConfig)


class SyntheticWorker(AutoProxyWorker):
    async def check(self) -> str | None:
        assert self.user_config.notify.if_send_six_star
        assert self.user_config.notify.to_address == ""
        exe = Path(self.expander.script_config.Info.RootPath) / "synthetic_app.exe"
        if not exe.exists():
            return f"缺少可执行文件：{exe.name}"
        return None

    async def main_logic(self) -> None:
        if (Path(self.expander.script_config.Info.RootPath) / "logflow").exists():
            from tests.support.log_flow_functions import exercise_remote_analysis
            await exercise_remote_analysis(self)
        else:
            begin_attempt(self, 1, phase="work", limit=3)
            begin_attempt(self, 2, phase="work", limit=3)
            begin_attempt(self, 3, phase="work", limit=3)
        result = self.user_config.result
        assert result.host_multiplier == 0
        result.checkpoint = 7
        await self.user_config.commit()
        assert result.derived_result == (0 if result.derive_on_host else 21)
        await self.user_info.set_state(status="完成")


class SyntheticExpander(UserExpander):
    def __init__(self, script, config, *, device=None):
        super().__init__(script, config, device=device)
        self.constructor_check = asyncio.create_task(self._probe_constructor_scope())

    async def _probe_constructor_scope(self):
        self.script_config.info.name = "构造器后台写设置"
        try:
            await self.script_config.commit()
        except ConfigAggregateError as error:
            assert "不是自动任务结果" in str(error)
        else:
            raise AssertionError("构造器子任务不能绕过任务配置规则")

    async def check(self) -> str | None:
        await self.constructor_check
        assert self.script_config.notify.if_send_six_star
        assert self.script_config.notify.to_address == ""
        if not self.script_config.Info.RootPath:
            return "未配置安装目录"
        return None

    def build_worker(self, user, config, *, device):
        return SyntheticWorker(self, user, config, device=device)

    async def finish(self) -> None:
        from app.core import Notify
        from app.models.notification.report import TaskResultReport

        await Notify.push_proxy_result(
            title="SyntheticL3",
            report=TaskResultReport(
                start_time="2026-01-01 00:00:00",
                end_time="2026-01-01 00:00:01",
                completed_count=0,
                uncompleted_count=1,
                result="异常",
            ),
            task_info=self.task_info,
        )


class PLUGIN(ScriptAdapterPlugin):
    script_type_key = "SyntheticL3"
    decl = ScriptTypeDecl(
        script_type=SyntheticScriptConfig,
        user_type=SyntheticUserConfig,
        expander_class=SyntheticExpander,
        execution_session_check=lambda config, ctx: None,
    )
""",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    adapter_module = importlib.import_module(module_name)
    PLUGIN = adapter_module.PLUGIN

    from app.utils.common.log_flow.session import LogFlowSession

    class LocalWorker(Child):
        async def spawn_worker(self, session, *, worker_spec):
            assert LogFlowSession.has_shared_environment_readers()
            # The host built the worker configuration snapshot before spawn.
            if switch_retry:
                await set_enabled(client, stage == "retry_enabled_after_snapshot")
            env = os.environ.copy()
            root = worker_spec.source_root
            env["PYTHONPATH"] = os.pathsep.join(
                [
                    str(tmp_path),
                    str(root),
                    str(root / "plugins/auto_mas_core/src"),
                    env.get("PYTHONPATH", ""),
                ]
            )
            # 保留本地测试的协议管道，模拟 pythonw 下插件没有控制台日志流。
            command = ["-m", "app.execution_session.worker_entry"]
            if stage == "user":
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

    persistence = ExitStack()
    try:
        manager = ExecutionSessionManager()
        provider = LocalWorker()
        provider.ready.set()
        manager.register(provider)
        monkeypatch.setattr(script_expander, "sessions", manager)
        monkeypatch.setattr(Config, "work_path", tmp_path / "work")
        decl = replace(PLUGIN.decl, execution_session_check=lambda config, ctx: None)
        monkeypatch.setattr(
            Plugin,
            "execution_adapter",
            lambda entry: nullcontext((decl, module_name)),
        )
        monkeypatch.setattr(Plugin, "check_prefetch", decl.prefetch_check)
        (tmp_path / "work").mkdir()
        (tmp_path / "game").mkdir()
        if stage == "logflow":
            from app.execution_session import remote_runner

            (tmp_path / "game" / "logflow").touch()
            roots = []
            for name in ("remote_flow_a", "remote_flow_b"):
                root = tmp_path / name / "src"
                package = root / name
                package.mkdir(parents=True)
                (package / "__init__.py").write_text(
                    "from tests.support.log_flow_functions import *\n"
                    "def extract(text, args): return 'remote:' + text\n",
                    encoding="utf-8",
                )
                roots.append({"name": name, "import_root": str(root)})
            monkeypatch.setattr(
                remote_runner,
                "collect_worker_local_plugins",
                lambda *args, **kwargs: roots,
            )
        switch_retry = stage in {
            "retry_enabled_after_snapshot",
            "retry_disabled_after_snapshot",
        }
        if switch_retry or stage in {
            "derived",
            "derived_notify_failure",
            "host_derived",
            "logflow",
        }:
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
        entry = PLUGIN.decl.script_type.build(uid=uuid4(), payload=payload)
        await entry.activate()
        monkeypatch.setattr(Config, "ScriptConfig", {str(entry.uid): entry})
        task = TaskItem.build()
        await task.activate()
        sid = task.scripts.add(
            TaskScriptItem,
            payload={
                "info": {
                    "script_id": str(entry.uid),
                    "script_type": PLUGIN.script_type_key,
                    "execution_session": child,
                }
            },
        )
        await task.scripts.commit()
        script = task.scripts[sid]
        account_payload = {"notify": policy_source}
        if stage == "host_derived":
            persisted_path = tmp_path / "managed.yaml"
            config_manager.register_root(entry, persisted_path)
            persistence.callback(config_manager.unregister_root, entry)
            account_payload["result"] = {"derive_on_host": True, "host_multiplier": 3}
        account = entry.users.add(PLUGIN.decl.user_type, payload=account_payload)
        disabled = entry.users.add(
            PLUGIN.decl.user_type, payload={"info": {"enabled": False}}
        )
        await entry.users.commit()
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
        client, relay = notification
        initial_retry = stage in {
            "derived",
            "derived_notify_failure",
            "retry_disabled_after_snapshot",
        }
        send_retry = not initial_retry if switch_retry else initial_retry
        await set_enabled(client, initial_retry)
        if stage == "derived_notify_failure":
            relay.status_code = 503
            relay.gate = asyncio.Event()
        expander = script_expander.ScriptExpander(
            task, _TaskManager(plugin_expander=Mock(side_effect=AssertionError))
        )
        try:
            with Notify.task_notification_batch(task_id=task.task_id):
                await asyncio.wait_for(expander._run_script(script), 30)
            if relay.gate is not None:
                await asyncio.wait_for(relay.started.wait(), 2)
                assert script.status == script.users[uid].status == "完成"
        finally:
            if relay.gate is not None:
                relay.gate.set()
        assert await Notify.tasks.drain_notifications(2)
        if send_retry:
            assert len(relay.sent) == 2
            assert sorted(
                item["message"].split("第 ")[1].split()[0] for item in relay.sent
            ) == ["2/3", "3/3"]
            assert all(item["title"] == "任务重试" for item in relay.sent)
        else:
            assert relay.sent == []
        assert not entry.is_locked
        assert (await manager.request_close(child)).closed
        if switch_retry or stage in {"user", "derived", "derived_notify_failure"}:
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
        assert not LogFlowSession.has_shared_environment_readers()
        if stage == "logflow":
            analysis = script.users[uid].log_analysis
            assert script.status == "完成", script.current.log
            assert analysis.close_reason == "complete"
            assert [node.text for node in analysis.nodes] == ["remote:done"]
        elif switch_retry or send_retry:
            assert script.status == script.users[uid].status == "完成"
            persisted = entry.users[account].result
            assert (persisted.checkpoint, persisted.derived_result) == (7, 21)
        elif stage == "host_derived":
            assert script.status == "异常"
            assert "主进程处理执行器请求失败" in script.current.log
            result = entry.users[account].result
            assert (result.checkpoint, result.derived_result) == (0, 0)
            await config_manager.flush()
            stored = read_dict_file(persisted_path)["users"]["data"][str(account)]
            assert stored["result"] == {
                "checkpoint": 0,
                "derived_result": 0,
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
async def test_user_patch_after_commit_uses_host_ticket_and_rejects_late_write():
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
    from app.execution_session.remote_runner import RemoteL3Runner
    from app.execution_session.rpc_bridge import Accounts
    from app.models.config import UserEntry
    from app.models.task import TaskUserItem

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

        async def call(self, method, **data):
            assert not config_manager.in_transaction
            return await asyncio.create_task(
                runner.dispatch(method, data), context=host_context
            )

    async with asyncio.timeout(5):
        async with Accounts(Loopback(), PatchUserConfig).open(
            script.users[uid]
        ) as user:
            assert entry.users[account].is_locked
            async with config_manager.transaction():
                user.info.remained_day = 0
                user.info.proxy_status = "完成"
                user.Info.RemainedDay = 9
                user.Info.Checkpoint = 4
                user.Data.ProxyTimes = 2
                user.data.ProxyTimes = 3
                await user.commit()
                assert entry.users[account].info.remained_day == 1
            host = entry.users[account]
            assert host.info.remained_day == 0
            assert host.info.proxy_status == "完成"
            assert host.Info.RemainedDay == 1
            assert host.Info.Checkpoint == 4
            assert host.Data.ProxyTimes == 2
            assert host.data.ProxyTimes == 3
            for patch in (
                {"Info": {"RemainedDay": 9}},
                {"Info": {"SlotIdx": 2}},
                {"info": {"name": "other", "remained_day": 7}},
                {"info": {"remained_day": True}},
                {"info": {"slot_idx": 1001}},  # 当前账号模型未声明
                {"info": {"plan_id": "-"}},
                {"info": {"enabled": False}},
                {"info": {"tags": []}},
                {"custom_webhooks": {"data": {}}},
                {"notify": {"enabled": True}},
            ):
                with pytest.raises(SessionUnavailable):
                    await runner.dispatch(
                        "patch_user", {"uid": str(uid), "patch": patch}
                    )
            assert host.info.remained_day == 0
            user.info.remained_day = -1
            await user.commit()
            assert host.info.remained_day == -1
    assert not entry.users[account].is_locked
    with pytest.raises(SessionUnavailable):
        await runner.dispatch(
            "patch_user", {"uid": str(uid), "patch": {"info": {"remained_day": 1}}}
        )


@pytest.mark.asyncio
async def test_group_lock_rolls_back_busy_prefix_and_releases_after_failure():
    from uuid import uuid4

    from app.config import ConfigCollection, collection
    from app.execution_session.remote_runner import RemoteL3Runner
    from app.execution_session.rpc_bridge import Accounts
    from app.models.config import UserEntry
    from app.models.task import TaskUserItem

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
            with pytest.raises(SessionUnavailable):
                await runner.dispatch("used_slots", {"users": [str(uuid4())]})
            raise RuntimeError("stop")
    assert all(not item.is_locked for item in entry.users.values())


@pytest.mark.asyncio
async def test_worker_download_keeps_one_reference_until_l3_exit(monkeypatch):
    from unittest.mock import AsyncMock, Mock

    from app.core import Downloads
    from app.execution_session.remote_runner import RemoteL3Runner
    from app.execution_session.rpc_bridge import WorkerDownloads
    from app.models.schema import DownloadRequest, DownloadSnapshot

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
        check_terminal,
        encode,
        read_frame,
        terminal,
    )
    from app.utils.common.fluxdown_cli import FluxdownCancelUnconfirmed

    stream = BytesIO(encode(terminal(FluxdownCancelUnconfirmed("未停写"), True)))
    with pytest.raises(FluxdownCancelUnconfirmed, match="未停写"):
        check_terminal(read_frame(stream))


@pytest.mark.asyncio
async def test_disconnect_during_account_cleanup_does_not_wait_for_reply(monkeypatch):
    from io import BytesIO

    from app.execution_session import worker_entry
    from app.execution_session.rpc_bridge import Bridge

    bridge = Bridge(BytesIO(), BytesIO())
    running = asyncio.Event()
    cleaned = asyncio.Event()

    async def eof():
        await running.wait()
        raise EOFError

    async def execute(request, connection, *, log=None, retry_jobs=None):
        running.set()
        try:
            await connection.call("acquire")
        finally:
            with pytest.raises(SessionUnavailable):
                await connection.call("release")
            cleaned.set()

    monkeypatch.setattr(worker_entry, "execute", execute)
    monkeypatch.setattr(bridge, "read", eof)
    await asyncio.wait_for(worker_entry.serve({}, bridge), 3)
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

    marker = "synthetic value must not enter local diagnostics"
    reader = asyncio.StreamReader()
    reader.feed_data(encode({"type": "hello", "version": VERSION, "token": marker}))
    reader.feed_data(encode({"type": "run", "private": marker}))

    class Writer(BytesIO):
        async def drain(self):
            pass

    async def fail(request, bridge, *, log, retry_jobs=None):
        assert request["private"] == marker
        raise ModuleNotFoundError(marker)

    observed = []

    def record(event, **fields):
        observed.append((event, fields))

    monkeypatch.setattr(worker_entry, "execute", fail)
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
    from app.execution_session import temporary
    from app.execution_session.temporary import launch, preview
    from app.models.config import GeneralConfig, QueueConfig
    from app.models.task import TaskMode
    from app.task.script_expander import ScriptExpander
    from tests.support.session_admission import mock_session_catalog

    mock_session_catalog(monkeypatch)
    manager, _, queues, _ = scheduler
    monkeypatch.setattr("app.core.TaskManager", manager)
    scripts = ConfigCollection.build([ScriptEntry, GeneralConfig])
    monkeypatch.setitem(config_manager._collections, "ScriptConfig", scripts)
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    await scripts.activate()
    supported = scripts.add(ScriptEntry)
    general = scripts.add(GeneralConfig)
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
    decl = SimpleNamespace(execution_session_reason=AsyncMock(return_value=None))
    real_adapter = Plugin.execution_adapter
    monkeypatch.setattr(
        Plugin,
        "execution_adapter",
        lambda entry: (
            real_adapter(entry)
            if isinstance(entry, GeneralConfig)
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
        changed.setattr(temporary, "query_task_reason", AsyncMock(return_value=None))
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

    from app.execution_session.rpc_bridge import pack_payload, unpack_payload
    from app.models.notification import (
        NotificationImage,
        NotificationSummary,
        NotifyPayload,
    )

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

    from app.execution_session import WorkerLaunchSpec, remote_runner
    from app.execution_session.protocol import encode, read_frame
    from app.models.task import TaskItem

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
    monkeypatch.setattr(remote_runner, "os", SimpleNamespace(name="nt", path=os.path))
    error = psutil.AccessDenied(42) if denied else psutil.NoSuchProcess(42)
    probe = (
        Mock(side_effect=error)
        if not at_ppid
        else Mock(return_value=SimpleNamespace(ppid=Mock(side_effect=error)))
    )
    monkeypatch.setattr(remote_runner.psutil, "Process", probe)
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

    from app.execution_session import WorkerLaunchSpec, remote_runner
    from app.models.task import TaskItem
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
        session=session, spawn_worker=AsyncMock(return_value=process)
    )
    spec = WorkerLaunchSpec(tmp_path / "python", tmp_path, tmp_path, tmp_path, tmp_path)

    async def drive(*args):
        assert LogFlowSession.has_shared_environment_readers()

    monkeypatch.setattr(runner, "drive", drive)
    with LogFlowSession.block_new_shared_environment_readers():
        with pytest.raises(SessionUnavailable, match="插件环境正在变更"):
            await runner._run_worker(lease, "test_worker", spec, None)
        lease.spawn_worker.assert_not_awaited()
    with pytest.raises(TimeoutError):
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
    from app.execution_session import WorkerLaunchSpec, remote_runner
    from app.models.config import UserEntry
    from app.models.task import TaskItem, TaskUserItem
    from app.plugin.base.game import DeviceSubscribeError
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
        session=session, spawn_worker=AsyncMock(return_value=process)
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
            assert (await runner.dispatch("acquire_user_game", {"uid": str(uid)}))[
                "game"
            ]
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
        with pytest.raises(TimeoutError):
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
async def test_worker_accounts_mount_and_unmount_on_script_users(monkeypatch):
    from uuid import uuid4

    from pydantic import Field

    from app.config import ConfigCollection, ConfigGroup, collection, config_manager
    from app.core import Config
    from app.execution_session.remote_runner import RemoteL3Runner
    from app.execution_session.rpc_bridge import Accounts
    from app.models.config import UserEntry
    from app.models.config.game import GameDeviceEntry, GameEntry
    from app.models.task import TaskUserItem
    from app.task.game import game_device_id, game_target_id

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

        async def call(self, method, **data):
            return await runner.dispatch(method, data)

    accounts = Accounts(Loopback(), MountedUser, script_entry=worker_script)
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
    tmp_path, worker_test_secret_provider
):
    import json
    import os
    import subprocess
    import sys
    from pathlib import Path

    from app.execution_session.remote_runner import (
        sanitize_global_setting,
        sanitize_proxy_address,
    )
    from app.models.config import GlobalConfig
    from app.models.config.queue import Webhook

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
            "Replay": {"Password": "obs-password-secret"},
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

    sanitized = sanitize_global_setting(setting)
    assert "MirrorChyanCDK" not in sanitized["Update"]
    assert "Replay" not in sanitized
    serialized = json.dumps(sanitized, ensure_ascii=False)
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
        "obs-password-secret",
        "share-secret",
        "webhook-secret-token",
        "webhook-secret",
    ):
        assert secret not in serialized

    assert sanitized["Function"]["IfSilence"] is True
    assert sanitized["Update"]["GitHubMirror"] == "Off"
    assert sanitized["Update"]["ProxyAddress"] == ""
    assert sanitized["Notify"]["IfSendStatistic"] is True
    assert sanitize_proxy_address("http://alice:hunter2@127.0.0.1:7890") is None
    assert sanitize_proxy_address("127.0.0.1:7890") == "http://127.0.0.1:7890"
    assert (
        sanitize_proxy_address("socks5://127.0.0.1:1080") == "socks5://127.0.0.1:1080"
    )

    root = Path(__file__).resolve().parents[2]
    paths = [root, root / "plugins/auto_mas_core/src"]
    code = f"""
import asyncio
from pathlib import Path
from app.execution_session.worker_entry import _build_worker_config
from app.execution_session.services import WorkerServices, install_worker_services
from app.models.config import GlobalConfig

request = {{
    "paths": {{
        "source_root": {str(tmp_path / "src")!r},
        "work_path": {str(tmp_path / "work")!r},
        "data_path": {str(tmp_path / "data")!r},
        "cwd": {str(tmp_path)!r},
        "config_path": {str(tmp_path / "work" / "config")!r},
        "resource_path": {str(tmp_path / "src" / "res")!r},
    }},
    "version": "v5.10.0-test",
    "proxy": "http://127.0.0.1:7890",
    "setting": {sanitized!r},
}}
config = _build_worker_config(request)
install_worker_services(
    WorkerServices(
        config=config,
        publisher=object(),
        history=object(),
        notify=object(),
        game_manager=None,
        game_maintenance=object(),
        downloads=object(),
    )
)
from auto_mas_core import Config

async def check():
    config.setting = GlobalConfig.build(payload=request["setting"])
    await config.setting.activate()
    await config.setting.lock_s()
    assert Config.source_path == Path(request["paths"]["source_root"])
    assert Config.config_path == Path(request["paths"]["config_path"])
    assert Config.resource_path == Path(request["paths"]["resource_path"])
    assert Config.VERSION == "v5.10.0-test"
    assert Config.proxy == "http://127.0.0.1:7890"
    assert Config.proxy_url == "http://127.0.0.1:7890"
    assert Config.setting.Function.IfSilence is True
    assert Config.setting.Update.MirrorChyanCDK == ""
    assert Config.setting.Notify.ServerChanKey == ""
    assert not hasattr(Config.setting, "Replay")
    assert len(Config.setting.Notify_CustomWebhooks) == 0
    try:
        Config.setting.Function.IfSilence = False
    except ValueError:
        pass
    else:
        raise AssertionError("Config.setting should be read-only")

asyncio.run(check())
"""
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join([*map(str, paths), env.get("PYTHONPATH", "")])
    subprocess.run(
        [sys.executable, "-c", code], cwd=tmp_path, env=env, check=True, timeout=30
    )


@pytest.mark.asyncio
async def test_worker_plugin_services_assembly_and_host_guard(
    tmp_path, monkeypatch, worker_test_secret_provider
):
    import importlib
    import os
    import subprocess
    import sys
    from pathlib import Path
    from uuid import uuid4

    from app.core import Plugin
    from app.execution_session import mirror
    from app.execution_session.remote_runner import collect_service_plugins
    from app.models.config import PluginRecord
    from app.models.task import TaskItem
    from app.plugin.types import PluginState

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
        from auto_mas_core.execution_session import is_worker
        assert is_worker()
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

        entry = demo.DemoScript.build(uid=uuid4())
        await entry.activate()
        plugin_name, specs = collect_service_plugins(entry)
        assert plugin_name == "demo_script"
        assert [(item["name"], item["phase"]) for item in specs] == [
            ("demo_upstream", "before"),
            ("demo_optional", "before"),
            ("demo_engine", "after"),
        ]
        assert specs[0]["config"]["info"]["endpoint"] == "https://service.example"
        assert "api_token" not in specs[0]["config"]["info"]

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
        tree_snapshot = mirror.snapshot(task.scripts[sid])
    finally:
        sys.modules.pop("demo_service_plugins", None)

    root = Path(__file__).resolve().parents[2]
    import_roots = [
        str(tmp_path),
        str(root),
        str(root / "plugins/auto_mas_core/src"),
        *[os.path.abspath(p) for p in sys.path if p],
    ]
    code = f"""
import asyncio
from io import BytesIO
from app.execution_session import worker_entry
from app.execution_session.rpc_bridge import Bridge

request = {{
    "type": "run",
    "game": None,
    "global_statistics": False,
    "plans": {{}},
    "module": "demo_service_plugins:DemoScriptPlugin",
    "plugin_name": "demo_script",
    "service_plugins": {specs!r},
    "version": "v5.10.0-test",
    "proxy": None,
    "setting": {{}},
    "import_roots": {import_roots!r},
    "paths": {{
        "source_root": {str(root)!r},
        "work_path": {str(tmp_path)!r},
        "data_path": {str(tmp_path / "data")!r},
        "cwd": {str(tmp_path)!r},
    }},
    "tree": {tree_snapshot!r},
    "config": {{}},
}}

async def run():
    bridge = Bridge(BytesIO(), BytesIO())
    await worker_entry.execute(request, bridge)
    import demo_service_plugins
    assert demo_service_plugins.TEARDOWN_LOG == ["engine", "script", "upstream"]

asyncio.run(run())
"""
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join([*import_roots, env.get("PYTHONPATH", "")])
    subprocess.run(
        [sys.executable, "-c", code], cwd=tmp_path, env=env, check=True, timeout=30
    )


@pytest.mark.asyncio
async def test_slot_idx_patch_follows_declared_range_and_strict_wire_type():
    from typing import Annotated
    from uuid import uuid4

    from pydantic import Field

    from app.config import ConfigCollection, collection, config_manager
    from app.execution_session.remote_runner import RemoteL3Runner
    from app.execution_session.rpc_bridge import Accounts
    from app.models.config import UserEntry
    from app.models.task import TaskUserItem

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

        async def call(self, method, **data):
            assert not config_manager.in_transaction
            return await asyncio.create_task(
                runner.dispatch(method, data), context=host_context
            )

    loopback = Loopback()
    async with Accounts(loopback, SlotUser, script_entry=worker_script).open(
        script.users[uid]
    ) as user:
        assert user is not None
        async with config_manager.transaction():
            user.info.slot_idx = 1001
            await user.commit()
        assert host_script.users[account].info.slot_idx == 1001

        await loopback.call("patch_user", uid=str(uid), patch={"info": {"slot_idx": 0}})
        assert host_script.users[account].info.slot_idx == 0

        for bad_value in (True, False, -5, "1001", 1.5, None, 10000):
            with pytest.raises(SessionUnavailable):
                await loopback.call(
                    "patch_user",
                    uid=str(uid),
                    patch={"info": {"slot_idx": bad_value}},
                )
        with pytest.raises(SessionUnavailable):
            await loopback.call(
                "patch_user",
                uid=str(uid),
                patch={"info": {"name": "越权修改"}},
            )
        assert host_script.users[account].info.name == "原名"
        assert host_script.users[account].info.slot_idx == 0

        # 模型允许回到「未分配」，分身和主桌面对同一操作使用同一约束。
        user.info.slot_idx = -1
        await user.commit()
        assert host_script.users[account].info.slot_idx == -1


@pytest.mark.asyncio
async def test_record_resource_failure_uses_user_history_rpc_in_worker(monkeypatch):
    from unittest.mock import AsyncMock
    from uuid import uuid4

    from app.core import History
    from app.execution_session.remote_runner import RemoteL3Runner
    from app.execution_session.rpc_bridge import Accounts, HistorySession
    from app.models.config import UserEntry
    from app.models.task import TaskUserItem
    from app.task import history_core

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
        monkeypatch.setattr("app.execution_session.services.is_worker", lambda: True)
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
    from app.execution_session.remote_runner import (
        collect_worker_import_roots,
        collect_worker_local_plugins,
    )
    from app.plugin.types import PluginCodeDrift, PluginState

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
    installed = set()
    local_plugins = collect_worker_local_plugins(
        ["script-plugin", "svc-plugin", "wheel-plugin", "core-plugin"],
        installed=installed,
    )
    assert installed == {"wheel_pkg"}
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
    from app.execution_session.remote_runner import (
        collect_worker_game_modules,
        collect_worker_local_plugins,
    )
    from app.plugin.types import PluginCodeDrift, PluginState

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
    monkeypatch.setattr(worker_mod.pythoncom, "CoInitialize", lambda: None)
    monkeypatch.setattr(worker_mod.pythoncom, "CoUninitialize", lambda: None)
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
async def test_general_adapter_can_be_loaded_by_child_session(
    scheduler, tmp_path, monkeypatch
):
    from app.config import ConfigCollection, config_manager
    from app.core import Config, Plugin
    from app.execution_session.worker_entry import _import_plugin_class
    from app.models.config.game import GameDeviceEntry, GameEntry
    from app.plugin.base.script import ExecutionSessionCheckContext

    _, scripts, _, sid = scheduler
    script = scripts[sid]
    (tmp_path / "run.exe").touch()
    script.Script.ScriptPath = tmp_path / "run.exe"
    script.Script.ConfigPath = tmp_path / "config"
    script.Script.LogPath = tmp_path / "run.log"
    await script.commit()
    with Plugin.execution_adapter(script) as (decl, module):
        adapter = _import_plugin_class(module)
        assert adapter().decl is decl
        assert adapter.script_type_key == "General"
        ctx = ExecutionSessionCheckContext(
            session=ExecutionSessionSpec.resolve("child_session")
        )
        assert await decl.execution_session_reason(script, ctx) is None
        script.Game.Enabled = True
        for kind in ("URL", "Emulator", "Client"):
            script.Game.Type = kind
            await script.commit()
            assert (
                await decl.execution_session_reason(script, ctx) == "unsupported_config"
            )

        games = ConfigCollection.build([GameEntry])
        await games.activate()
        client = games.add(GameEntry, payload={"info": {"type": "client"}})
        emulator = games.add(GameEntry)
        await games.commit()
        monkeypatch.setitem(config_manager._collections, "games", games)
        monkeypatch.setattr(Config, "GameConfig", games)
        for target, owner, reason in (
            (client, script, None),
            (emulator, next(iter(script.users.values())), "unsupported_config"),
        ):
            device = games[target].devices.add(GameDeviceEntry)
            await games[target].devices.commit()
            owner.game.game_id = target
            owner.game.device_id = device
            await owner.commit()
            assert await decl.execution_session_reason(script, ctx) == reason


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["ScriptConfig", "ScriptView"])
async def test_native_editor_never_acquires_child_session(scheduler, monkeypatch, mode):
    from unittest.mock import AsyncMock

    from app.models.task import TaskMode
    from app.task.script_expander import ScriptExpander
    from tests.support.scheduler import create_runtime_tree

    manager, scripts, _, sid = scheduler
    root, row, _ = await create_runtime_tree(
        script_id=str(sid), user_id=str(next(iter(scripts[sid].users.keys())))
    )
    root.info.mode = TaskMode(mode)
    await root.commit()
    row.info.execution_session = ExecutionSessionSpec(kind="child_session")
    await row.commit()
    acquire = AsyncMock()
    monkeypatch.setattr(
        "app.task.script_expander.sessions.acquire_session_lease", acquire
    )
    probe = AsyncMock(return_value=None)
    monkeypatch.setattr("app.task.script_expander.query_task_reason", probe)
    run = ScriptExpander(root, manager)
    try:
        await run._run_script(row)
    finally:
        await run._prefetch.close()
    acquire.assert_not_awaited()
    probe.assert_not_awaited()
    assert row.status == "异常" and "仅支持主桌面" in row.log
