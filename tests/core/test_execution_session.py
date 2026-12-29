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
async def test_general_migration_moves_to_main_once(scheduler, monkeypatch):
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
    assert items[old].Info.ExecutionSession == "main"
    assert setting.DesktopSession.Targets == [missing]
    assert "script" in Config.startup_notices[0]["lines"]
    new = items.add(QueueItem, payload={"Info": {"ScriptId": str(sid)}})
    await items.commit()
    await migrate_execution_sessions(Config)
    assert items[new].Info.ExecutionSession == "inherit"
    assert len(Config.startup_notices) == 1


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
        "host_derived",
        "logflow",
        "parity",
        "local",
        "clients",
        "disconnect",
    ],
)
async def test_real_l3_executes_configuration_operations_on_host(
    scheduler, tmp_path, monkeypatch, stage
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
from pydantic import BaseModel, BeforeValidator, Field, model_validator
from app.config import ConfigAggregateError, ConfigCollection, ConfigGroup, ConfigEntry, collection, config_manager
from app.config import Trigger, trigger_field
from app.config.core.manager import TriggerUnavailable
from app.config.errors import ConfigPersistenceError, ConfigRemoveRejected, DeletedNodeError
from app.config.task_fields import _TaskField
from auto_mas_core import host_operation
from decimal import Decimal
from app.models.config import ScriptEntry, UserEntry
from app.plugin.base.script import ScriptAdapterPlugin, ScriptTypeDecl
from app.task.mode_worker import AutoProxyWorker
from app.task.user_expander import UserExpander


class Reports(UserEntry.Notify):
    if_send_six_star: bool = False


class Runtime(ConfigGroup):
    mixed: dict[int | str, int] = Field(default_factory=dict)
    number: Decimal | str = "initial"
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
        else:
            return self
        object.__setattr__(
            self, "derived_result", self.__dict__["checkpoint"] * multiplier
        )
        return self


class Sample(ConfigEntry):
    value: Runtime = Field(default_factory=Runtime)


class Period(ConfigGroup):
    start: int | None = None
    end: int | None = None

    @model_validator(mode="after")
    def require_pair(self):
        if (self.start is None) != (self.end is None):
            raise ValueError("起止时间须同时给出")
        return self


class Delay(BaseModel):
    delay_ms: Annotated[int, BeforeValidator(lambda seconds: seconds * 1000)] = 0


class Timing(ConfigGroup):
    slot: int = Field(default=0, validation_alias="slotNumber")
    retry: Delay = Field(default_factory=Delay)


class Counter(ConfigEntry):
    samples: ConfigCollection[Sample] = collection(Sample)
    value: Runtime = Field(default_factory=Runtime)
    timing: Timing = Field(default_factory=Timing)


class ExtendedCounter(Counter):
    pass


class Commands(ConfigGroup):
    run: Trigger = None


class SyntheticUserConfig(UserEntry):
    commands: Commands = Field(default_factory=Commands)

    @trigger_field("commands.run")
    async def run_command(self):
        raise AssertionError("持锁账号不能启动触发器")

    timing: Timing = Field(default_factory=Timing)
    period: Period = Field(default_factory=Period)
    records: ConfigCollection[Counter] = collection(Counter)
    templates: ConfigCollection[ExtendedCounter] = collection(ExtendedCounter)
    notify: Reports = Field(default_factory=Reports)
    result: Runtime = Field(default_factory=Runtime)

    @host_operation
    async def observe(self, checkpoint: int, *, factor: Decimal) -> Decimal:
        from app.execution_session.services import is_worker
        assert not is_worker()
        self.result.checkpoint = checkpoint
        await self.commit()
        return factor * self.result.checkpoint

    @host_operation
    async def apply_series(self) -> int:
        async def write(value):
            self.result.checkpoint = value
            await self.commit()

        await write(31)
        await write(32)
        await asyncio.create_task(write(33))
        try:
            async with config_manager.transaction():
                await write(34)
                raise ValueError("回退本项")
        except ValueError:
            return self.result.checkpoint

    @host_operation
    async def add_records(self) -> None:
        # 同一回执里的两次新增之间，已有成员的值也能改变。
        item = self.records.add(Counter, payload={"value": {"checkpoint": 9}})
        await self.records.commit()
        self.records[item].value.checkpoint = 10
        await self.records[item].commit()
        self.records.add(Counter, source_uid=item, regenerate_uuids=True)
        await self.records.commit()

    def validate_update(self, data, *, scale=1):
        if scale != 1:
            data = {"result": {"derived_result": data["result"]["derived_result"] * scale}}
        return super().validate_update(data)

    async def update(self, other, *, check_visibility=True, increment=0):
        if increment:
            other.result.derived_result += increment
        from app.execution_session.services import is_worker
        assert not is_worker()
        await super().update(other, check_visibility=check_visibility)


class SyntheticScriptConfig(ScriptEntry):
    class ExtraInfo(ConfigGroup):
        RootPath: str = ""

    Info: ExtraInfo = Field(default_factory=ExtraInfo)
    notify: Reports = Field(default_factory=Reports)
    users: ConfigCollection[SyntheticUserConfig] = collection(SyntheticUserConfig)


async def check_record_observations(account):
    extra = account.templates.entry_types["ExtendedCounter"]
    account.records.add_type(extra)
    await account.records.commit()
    assert account.records.entry_types["ExtendedCounter"] is extra
    activated = []
    select = dict(phase="init", group="value", field="checkpoint")
    @Counter.connect(**select)
    def on_create(sender, event):
        if event.value == 9:
            activated.append((sender, sender.value.checkpoint))

    initial = []
    @account.records.connect(kind="add", phase="runtime")
    def read_initial(sender, event):
        assert sender[event.uid] is event.entry
        if initial:
            assert event.add_arguments.source_uid == next(sender.keys())
            assert event.add_arguments.regenerate_uuids
        initial.append([entry.value.checkpoint for entry in sender.values()])

    async with config_manager.transaction():
        await account.add_records()
        assert len(account.records) == 2 and not account.records.data and not account.records.order
        assert len(account.records.effective.model_dump()["data"]) == 2
        first, _ = account.records.values()
        first.value.checkpoint = 12
        await first.commit()
    Counter.disconnect(on_create, **select)
    assert len(activated) == 1 and activated[0][0] is first and activated[0][1] == 9, activated
    account.records.disconnect(read_initial, kind="add", phase="runtime")
    assert initial == [[9], [10, 0]] and first.value.checkpoint == 12

    async def protect(sender, uid, entry):
        assert sender[uid] is entry is first
        raise ConfigRemoveRejected("记录仍在使用")
    @account.records.connect(kind="add", phase="runtime")
    def protect_after_add(sender, event):
        sender.register_remove_guard(protect)
    account.records.add(Counter)
    account.records.remove(first.uid)
    try:
        await account.records.commit()
        raise AssertionError("拒删守卫没有执行")
    except ConfigAggregateError as exc:
        assert isinstance(exc.errors[0], ConfigRemoveRejected)
    finally:
        account.records.disconnect(protect_after_add, kind="add", phase="runtime")
        account.records.unregister_remove_guard(protect)
    assert account.records[first.uid] is first and not first.deleted


async def check_replacements(records, uid, changes):
    old = records[uid]
    sample_id = old.samples.add(Sample, payload={"value": {"checkpoint": 37}})
    await old.samples.commit()
    sample = old.samples[sample_id]
    try:
        async with config_manager.transaction():
            records.remove(uid)
            await records.commit()
            assert old.deleted and old.samples.deleted and sample.deleted
            raise RuntimeError("撤销级联删除")
    except RuntimeError as exc:
        assert str(exc) == "撤销级联删除"
    assert records[uid] is old and sample.value.checkpoint == 37

    changes.clear()
    observed = []
    @records.connect(phase="runtime", kind="add")
    def read_added(sender, event):
        assert sender[uid] is event.entry
        observed.append((sender[uid].value.checkpoint, event.entry.timing.retry.delay_ms))
    for point in (2, 3):
        records.remove(uid)
        records.add(Counter, uid=uid, payload={
            "value": {"checkpoint": point}, "timing": {"retry": Delay(delay_ms=point)}
        })
    await records.commit()
    assert observed == [(2, 2000), (3, 3000)]
    records.disconnect(read_added, kind="add", phase="runtime")
    removed, first, discarded, last = changes
    assert removed.entry is old and first.entry is discarded.entry
    assert first.entry.deleted and last.entry is records[uid] and first.entry is not last.entry
    assert [e.add_arguments.payload["value"]["checkpoint"] for e in (first, last)] == [2, 3]
    try:
        _ = sample.value.checkpoint
        raise AssertionError("已删除记录的子项仍可读取")
    except DeletedNodeError:
        pass
    records.reload_type("Counter")
    records.remove(uid)
    records.add(Counter, uid=uid)
    await records.commit()
    reloaded, removed_again, added = changes[-3:]
    assert reloaded.kind == "reload_type" and removed_again.entry.deleted
    assert removed_again.entry is not last.entry and added.entry is records[uid]


async def check_published_failure(account, user):
    # 触发器在根事务发布后才因账号锁被拒绝。调用方要收到错误，也要保留已提交的结果。
    callbacks = []
    observed = []
    @account.connect(group="result", field="checkpoint", phase="runtime")
    def record(sender, event):
        observed.append(event.value)

    try:
        async with config_manager.transaction():
            config_manager.on_commit(lambda: callbacks.append("commit"))
            config_manager.on_rollback(lambda: callbacks.append("rollback"))
            account.result.checkpoint = 89
            await account.commit()
            await user.set_state(status="完成")
            account.commands.run = True
    except ConfigAggregateError as error:
        assert isinstance(error.errors[0], TriggerUnavailable)
    else:
        raise AssertionError("触发器拒绝必须在事务退出时报告")
    assert callbacks == ["commit"] and observed == [89]
    assert account.result.checkpoint == 89 and user.status == "完成"


async def check_independent_commits(account):
    history = []
    select = dict(phase="runtime", group="result", field="checkpoint")

    @account.connect(**select)
    def observe(sender, event):
        history.append(event.value)
        if event.value == 35:
            return
        if event.value == 36 and history.count(36) == 1:
            config_manager.on_rollback(lambda: history.append("undone"))
            asyncio.current_task().cancel()
            async def later():
                await asyncio.sleep(0)
                history.append("late")
            return later()
        config_manager.on_commit(lambda: history.append(("done", event.value)))
        if event.value == 34:
            @config_manager.on_rollback
            async def restore():
                sender.result.checkpoint = 35
                await sender.commit()

    try:
        # 一次宿主调用内多次提交，第三次来自新 Task，回退收尾还会重入配置。
        assert await account.apply_series() == 35
        assert history == [31, ("done", 31), 32, ("done", 32), 33, ("done", 33), 34, 35], history
        # 现场函数取消不应结束整个配置执行者，原暂存可由同一 Task 重试。
        account.result.checkpoint = 36
        try:
            await account.commit()
        except asyncio.CancelledError:
            assert account.result.checkpoint == 35
        await account.commit()
        assert history[-4:] == [36, "undone", 36, ("done", 36)], history
    finally:
        account.disconnect(observe, **select)


async def check_signal_boundaries(account, other, user):
    patch = account.validate_update({"result": {"derived_result": 4}}, scale=3)
    await account.update(patch, increment=2)
    assert account.result.derived_result == 14

    # 前项回调只暂存就失败，后两项仍生效。收尾读取整批最终状态。
    completed = []
    @account.connect(phase="runtime", group="result", field="derived_result")
    async def progress(sender, event):
        if event.value == 15:
            user.info.status = "完成"
            raise ValueError("进度无效")
        await user.set_state(status="执行中" if event.value == 16 else "完成")
        config_manager.on_commit(lambda: completed.append((event.value, user.status)))

    account.result.derived_result = 15
    account.result.derived_result = 16
    account.result.derived_result = 17
    try:
        await account.commit()
        raise AssertionError("未传播进度异常")
    except ConfigAggregateError as exc:
        assert [type(error) for error in exc.errors] == [ValueError]
    assert account.result.derived_result == 17
    assert completed == [(16, "完成"), (17, "完成")]
    account.disconnect(progress, phase="runtime", group="result", field="derived_result")

    seen = []
    select = dict(phase="runtime", group="info", field="proxy_status")
    async def observe(sender, event):
        seen.append((event.value, next(tag.text for tag in sender.info.tags if tag.text.startswith("代理："))))
        config_manager.on_commit(lambda: seen.append("commit"))
        config_manager.on_rollback(lambda: seen.append("rollback"))
        sender.disconnect(observe, **select)
        if event.value != "accepted":
            other.result.derived_result = 46
            raise ValueError("拒绝本次修改")
        await user.set_state(status="执行中")
        try:
            async with config_manager.transaction(new_boundary=True):
                other.result.derived_result = 77
                await other.commit()
                assert other.result.derived_result == 77
                raise RuntimeError("撤销内层修改")
        except RuntimeError as exc:
            assert str(exc) == "撤销内层修改"
    account.connect(observe, **select)
    account.info.proxy_status = "first"
    account.info.proxy_status = "second"
    try:
        await account.commit()
        raise AssertionError("未传播观察者异常")
    except ConfigAggregateError as exc:
        assert [type(error) for error in exc.errors] == [ValueError, ValueError]
    await other.commit()
    assert not account.info.proxy_status and other.result.derived_result == 0
    account.info.proxy_status = "accepted"
    await account.commit()
    assert user.status == "执行中"
    account.info.proxy_status = ""
    await account.commit()
    assert seen == [
        ("first", "代理：first"), "rollback",
        ("second", "代理：second"), "rollback",
        ("accepted", "代理：accepted"), "commit",
    ]
    assert other.result.derived_result == 0


async def check_subscriptions(account):
    first, second = [], []
    delivered = asyncio.Event()

    def before(sender, event):
        first.append(event.value)

    def after(sender, event):
        second.append(event.value)

    async def published(sender, event):
        if event.value == 11:
            delivered.set()

    select = dict(phase="runtime", group="result", field="checkpoint")
    account.connect(before, **select)
    account.connect(published, **select)
    with config_manager.transaction_sync():
        account.result.checkpoint = 11
        await account.commit()
    assert first == [11]
    await asyncio.wait_for(delivered.wait(), 2)
    account.disconnect(published, **select)
    async with config_manager.transaction():
        account.result.checkpoint = 17
        await account.commit()
        account.disconnect(before, **select)
        account.connect(after, **select)
        account.result.checkpoint = 19
        await account.commit()
    assert first == [11, 17] and second == [19]
    account.disconnect(after, **select)


class SyntheticWorker(AutoProxyWorker):
    async def check(self) -> str | None:
        assert self.user_config.notify.if_send_six_star
        assert self.user_config.notify.to_address == ""
        exe = Path(self.expander.script_config.Info.RootPath) / "synthetic_app.exe"
        if not exe.exists():
            return f"缺少可执行文件：{exe.name}"
        return None

    async def main_logic(self) -> None:
        if (Path(self.expander.script_config.Info.RootPath) / "clients").exists():
            assert self.device.device_uid == self.user_config.game.device_id
            devices = self.device.control.config.devices
            order = list(devices.keys())
            devices.set_order(order[::-1])
            await devices.commit()
            assert list(devices.keys()) == order[::-1]
        if (Path(self.expander.script_config.Info.RootPath) / "logflow").exists():
            from tests.support.log_flow_functions import exercise_remote_analysis
            await exercise_remote_analysis(self)
        result = self.user_config.result
        assert result.host_multiplier == 0
        if not result.derive_on_host:
            # 现场值由执行端作为显式输入交给宿主，宿主依赖则在宿主计算。
            result.derived_result = 7 * 3
        result.checkpoint = 7
        await self.user_config.commit()
        assert result.derived_result == 21
        if (Path(self.expander.script_config.Info.RootPath) / "unrelated").is_file():
            try:
                await config_manager.flush()
                raise AssertionError("显式保存应返回宿主的写盘错误")
            except ConfigAggregateError as exc:
                assert any(isinstance(error, ConfigPersistenceError) for error in exc.errors)
        await self.user_info.set_state(status="完成")


class SyntheticExpander(UserExpander):
    def __init__(self, script, config, *, device=None):
        super().__init__(script, config, device=device)
        self.constructor_check = asyncio.create_task(self._probe_constructor_scope())

    async def _probe_constructor_scope(self):
        self.script_config.info.name = "构造器后台写设置"
        await self.script_config.commit()
        assert self.script_config.info.name == "构造器后台写设置"

    async def check(self) -> str | None:
        await self.constructor_check
        assert self.script_config.notify.if_send_six_star
        if self.account_group_scope is not None:
            assert self.script_config.notify.to_address == ""
        if not self.script_config.Info.RootPath:
            return "未配置安装目录"
        return None

    async def dispatch_users(self, users):
        if not (Path(self.script_config.Info.RootPath) / "parity").exists():
            return await super().dispatch_users(users)
        group = self.account_group_scope or self.lock_user_group
        async with group(users) as accounts:
            a, b = accounts.values() if self.account_group_scope else (row for _, row in accounts)
            assert a.is_locked and b.is_locked
            if (Path(self.script_config.Info.RootPath) / "disconnect").exists():
                import os
                async with config_manager.transaction():
                    a.info.enabled = False
                    await a.commit()
                    assert a.info.last_result == "disabled"
                    os._exit(18)  # 仅终止当前测试启动的临时执行器。
            try:
                async with config_manager.transaction():
                    a.info.enabled = False
                    await a.commit()
                    assert a.info.last_result == "disabled"
                    async def external():
                        assert a.info.model_dump()["enabled"]
                        assert a.effective.info.model_dump()["enabled"]
                        return a.info.enabled
                    assert a.info.model_dump()["enabled"]
                    assert a.effective is a.effective and not a.effective.info.model_dump()["enabled"]
                    assert await asyncio.create_task(external())
                    b.info.proxy_status = "bad"
                    await b.commit()
                    raise AssertionError("拒绝操作应当场抛错")
            except ConfigAggregateError:
                pass
            assert a.info.enabled and not a.info.last_result
            observed_results = []
            @b.connect(phase="runtime", group="info", field="last_result")
            def result_changed(sender, event):
                observed_results.append(event.value)
            b.info.proxy_status = "bad"
            b.info.last_result = "kept"
            try:
                await b.commit()
                raise AssertionError("普通提交没有汇总错误")
            except ConfigAggregateError:
                assert b.info.last_result == "kept" and not b.info.proxy_status
                assert observed_results == ["kept"]
            retry = asyncio.Event()
            cancelled = asyncio.Event()

            async def concurrent():
                b.info.name = "并发修改"
                try:
                    await b.commit()
                except asyncio.CancelledError:
                    cancelled.set()
                    await retry.wait()
                    await b.commit()

            async with config_manager.transaction():
                writer = asyncio.create_task(concurrent())
                await asyncio.sleep(0)
                a.info.enabled = False
                await a.commit()
                assert not writer.done()
                writer.cancel()
                await asyncio.wait_for(cancelled.wait(), 3)
                try:
                    async with config_manager.transaction(new_boundary=True):
                        b.info.last_result = "drop"
                        await b.commit()
                        raise ValueError("撤销内层")
                except ValueError:
                    pass
                assert b.info.last_result == "kept"
            retry.set()
            await asyncio.wait_for(writer, 3)
            assert a.info.last_result == "disabled" and b.info.name == "并发修改"
            # 复位旧设备引用的内部事务不能消费外层暂存的改名。
            a.info.name = "保留改名"
            await a.update(type(a).model_validate({"game": {"game_id": "-"}}))
            assert not a.game.unavailable_reason and a.info.name != "保留改名"
            await a.commit()
            assert a.info.name == "保留改名"
            collection_changes = []
            @a.records.connect(phase="runtime")
            def records_changed(sender, event):
                if event.kind == "remove":
                    assert event.entry.deleted and event.entry.activation_state.name == "ACTIVE"
                    assert not config_manager.is_persisted(event.entry)
                    assert not config_manager.is_persist_root(event.entry)
                collection_changes.append(event)
            item = a.records.add(Counter, payload={"value": {"checkpoint": 9}})
            duplicate = a.records.add(Counter)
            await a.records.commit()
            added = collection_changes[0]
            assert added.entry is a.records[item] and added.add_arguments.entry_type is Counter
            assert added.add_arguments.uid is None
            assert added.add_arguments.payload == {"value": {"checkpoint": 9}}
            a.records.set_order([duplicate, item])
            await a.records.commit()
            assert list(a.records.keys()) == [duplicate, item]
            removed = a.records[duplicate]
            async with config_manager.transaction():
                a.records.remove(duplicate)
                await a.records.commit()
                async with config_manager.transaction(new_boundary=True):
                    a.records.add("Counter", uid=str(duplicate), source_uid=item)
                    await a.records.commit()
                    replacement = a.records[duplicate]
                a.records.remove(duplicate)
                await a.records.commit()
            assert removed.deleted and list(a.records.keys()) == [item]
            assert [(e.kind, e.uid) for e in collection_changes] == [
                ("add", item), ("add", duplicate), ("set_order", None),
                ("remove", duplicate), ("add", duplicate), ("remove", duplicate)
            ]
            assert removed is not replacement and collection_changes[3].entry is removed
            assert collection_changes[4].entry is replacement and collection_changes[5].entry is replacement
            args = collection_changes[4].add_arguments
            assert args.uid == str(duplicate) and args.entry_type == "Counter" and args.source_uid == item
            await check_replacements(records=a.records, uid=item, changes=collection_changes)
            await check_record_observations(b)
            await check_signal_boundaries(account=a, other=b, user=users[0])
            await check_subscriptions(b)
            await check_independent_commits(b)
            await check_published_failure(b, users[1])
            accounts = self.script_config.users
            key = accounts.add(SyntheticUserConfig)
            await accounts.commit()
            previous = accounts[key]
            accounts.remove(key)
            accounts.add(SyntheticUserConfig, uid=key, payload={"info": {"name": "替换账号"}})
            await accounts.commit()
            assert previous.deleted and accounts[key].info.name == "替换账号"
            a.records[item].value.checkpoint = 7
            await a.records[item].commit()
            assert a.records[item].value.checkpoint == 7
            a.result.mixed = {1: 1, "1": 2}
            a.result.number = Decimal("1.25")
            await a.commit()
            assert type(a.result.number) is Decimal and a.result.mixed == {1: 1, "1": 2}
            a.result.number = "1.25"
            await a.commit()
            assert type(a.result.number) is str
            def synchronous():
                with config_manager.transaction_sync():
                    assert not a.info.enabled
            synchronous()
            await asyncio.to_thread(synchronous)
            periods = []
            @a.connect(phase="runtime", group="period", field="start")
            def read_period(sender, event):
                periods.append((sender.period.start, sender.period.end))

            async with config_manager.transaction():
                await a.update(type(a).model_validate({"period": {"start": 3, "end": 7}}))
                assert (a.period.start, a.period.end) == (3, 7)
                try:
                    async with config_manager.transaction(new_boundary=True):
                        await a.update(type(a).model_validate({"period": {"start": None, "end": None}}))
                        assert a.period.start is None and a.period.end is None
                        raise RuntimeError("撤销内层修改")
                except RuntimeError as exc:
                    assert str(exc) == "撤销内层修改"
                    assert (a.period.start, a.period.end) == (3, 7)
            a.disconnect(read_period, phase="runtime", group="period", field="start")
            assert periods[0] == (3, 7)
            cold = type(a).model_validate({
                "period": {"start": 5, "end": 9},
                "timing": {"slotNumber": 27, "retry": {"delay_ms": 8}},
            })
            cold.period.model_fields_set.remove("end")
            await a.update(cold)
            assert (a.period.start, a.period.end) == (5, 7)
            async def prepare():
                return a.validate_update({"period": {"start": 4}})
            prepared = await asyncio.create_task(prepare())
            copied = prepared.model_copy()
            await a.update(copied)
            assert (a.period.start, a.period.end) == (4, 7)
            await a.update(a.validate_update({"period": {"start": 5}}))
            await a.update(prepared)
            assert (a.period.start, a.period.end) == (4, 7)
            await a.update(prepared)
            async with config_manager.transaction():
                await b.update(type(b).model_validate({"period": {"start": 6, "end": 11}}))
                await b.update(prepared)
            assert (b.period.start, b.period.end) == (4, 11) and a.period.end == 7
            patch = a.validate_update({"info": {"name": "更新账号", "tags": []}})
            assert patch.info.model_fields_set == {"name", "tags"}
            a.info.enabled = True
            await a.commit()
            # 和校验时的补全值相同，仍是调用者显式给出的字段。
            patch.info.enabled = False
            await asyncio.gather(a.update(patch))
            assert a.info.name == "更新账号" and not a.info.enabled
            seen = []
            @a.connect(phase="runtime", group="result", field="checkpoint")
            async def progress(sender, event):
                seen.append((event.old_value, event.value, sender.result.checkpoint))
            async with config_manager.transaction():
                a.result.checkpoint = 2
                await a.commit()
                assert seen == [(0, 2, 2)]
            assert seen == [(0, 2, 2)]
            observed = await a.observe(6, factor=Decimal("3.5"))
            assert type(observed) is Decimal and observed == 21 and a.result.checkpoint == 6
            assert seen == [(0, 2, 2), (2, 6, 6)]
            async with config_manager.transaction():
                a.result.checkpoint = 11
                a.result.checkpoint = 17
                await a.commit()
            assert seen[-2:] == [(6, 11, 11), (11, 17, 17)]
            for user in users:
                await user.set_state(status="完成")

    def build_worker(self, user, config, *, device):
        return SyntheticWorker(self, user, config, device=device)

    async def finish(self) -> None:
        from app.core import Notify
        from app.models.notification.report import TaskResultReport

        if (Path(self.script_config.Info.RootPath) / "parity").exists():
            self.script_config.info.name = "收尾已提交"
            await self.script_config.commit()
            self.script_config.info.name = "未确认的暂存"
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
        monkeypatch.setattr(Plugin, "script_decl", lambda entry: decl)
        (tmp_path / "work").mkdir()
        (tmp_path / "game").mkdir()
        if stage in {"parity", "local", "disconnect"}:
            (tmp_path / "game" / "parity").touch()
            (tmp_path / "game" / stage).touch()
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
        if stage in {"derived", "host_derived", "logflow", "clients"}:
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
            config_manager.register_root(entry, persisted_path)
            persistence.callback(config_manager.unregister_root, entry)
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
        await asyncio.wait_for(expander._run_script(script), 30)
        assert not entry.is_locked
        if stage != "local":
            assert (await manager.request_close(child)).closed
        if stage == "clients":
            await config_manager.flush()
            saved = type(entry).build(payload=read_dict_file(persisted_path))
            await saved.activate()
            reloaded = ConfigCollection.build(
                list(games.entry_types.values()), payload=read_dict_file(games_path)
            )
            await reloaded.activate()
            for key, (game, device, extra, removed) in bindings.items():
                binding = saved.users[key].game
                assert (binding.game_id, binding.device_id) == (game.uid, device)
                assert saved.users[key].result.checkpoint == 7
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
            assert script.status == "完成", [
                (user.status, user.iter_history_logs())
                for user in script.users.values()
            ]
            assert all(user.status == "完成" for user in script.users.values())
            return
        if stage in {"parity", "local"}:
            assert script.status == "完成", script.current.log
            assert changes == ["构造器后台写设置", "收尾已提交"], script.current.log
        else:
            assert entry.info.name == "构造器后台写设置", script.current.log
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
        assert not LogFlowSession.has_shared_environment_readers()
        if stage in {"local", "parity", "disconnect"}:
            await config_manager.flush()
            saved = read_dict_file(persisted_path)
            persisted_a = saved["users"]["data"][str(account)]
            persisted_b = saved["users"]["data"][str(disabled)]
            assert saved["info"]["name"] == entry.info.name
            assert persisted_a["info"]["enabled"] is (stage == "disconnect")
            assert not persisted_b["info"]["proxy_status"]
            if stage != "disconnect":
                assert (
                    additions[0].entry_type
                    is entry.users[account].records.entry_types["Counter"]
                )
                assert additions[0].uid is None
                assert additions[2].entry_type == "Counter" and isinstance(
                    additions[2].uid, str
                )
                assert persisted_a["period"] == {"start": 4, "end": 7}
                assert persisted_a["timing"] == {
                    "slot": 27,
                    "retry": {"delay_ms": 8000},
                }
                assert any(
                    row["info"]["name"] == "替换账号"
                    for row in saved["users"]["data"].values()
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
        elif stage == "logflow":
            analysis = script.users[uid].log_analysis
            assert script.status == "完成", script.current.log
            assert analysis.close_reason == "complete"
            assert [node.text for node in analysis.nodes] == ["remote:done"]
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
            stored = read_dict_file(persisted_path)["users"]["data"][str(account)]
            assert stored["result"] == {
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

    async def execute(request, connection, *, log=None):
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

    async def fail(request, bridge, *, log):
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
    monkeypatch.setattr(
        Plugin, "execution_adapter", lambda entry: nullcontext((decl, "test"))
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
async def test_worker_accounts_mount_and_unmount_on_script_users(
    config_loopback, monkeypatch
):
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
async def test_slot_idx_commit_uses_host_field_range_and_recovers_after_rejection(
    config_loopback,
):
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
async def test_worker_thread_uses_host_transaction_and_original_workspace():
    from app.config import config_manager
    from app.config.core.remote import worker_bridge
    from app.execution_session.config_client import ConfigClient
    from app.execution_session.config_host import ConfigSession
    from app.models.config import UserEntry

    host = UserEntry.build()
    await host.activate()
    session = ConfigSession()
    client = ConfigClient(_ConfigReadChannel(session))
    view = session.attach(host, current=lambda: True, shared=True)
    local = client.mount(cls=UserEntry, view=view, snapshot={})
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
async def test_shared_devices_read_one_current_view_per_query():
    from app.config.errors import DeletedNodeError
    from app.execution_session.config_client import ConfigClient
    from app.execution_session.config_host import ConfigSession
    from app.models.config.game import GameDeviceEntry, GameEntry

    host = GameEntry.build()
    await host.activate()
    first = host.devices.add(GameDeviceEntry, payload={"info": {"index": "first"}})
    await host.devices.commit()
    session = ConfigSession()
    channel = _ConfigReadChannel(session)
    current = True
    try:
        view = session.attach(host, current=lambda: current, shared=True)
        local = ConfigClient(channel).mount(cls=GameEntry, view=view, snapshot={})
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
        rows = await asyncio.to_thread(lambda: list(devices.items()))
        assert [uid for uid, _ in rows] == [second, first]
        assert rows[0][1] is member
        assert channel.requests == ["cfg.read"]

        host.devices.remove(second)
        await host.devices.commit()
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
    from app.execution_session.config_client import ConfigClient
    from app.execution_session.config_host import ConfigSession
    from app.models.config import UserEntry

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
        local = ConfigClient(channel).mount(cls=Root, view=view, snapshot={})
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
    from app.execution_session.config_client import ConfigClient
    from app.execution_session.config_host import ConfigSession
    from app.models.config import UserEntry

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
    local = client.mount(cls=UserEntry, view=view, snapshot={})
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
        ticket = await local.lock_x()
        await asyncio.create_task(local.unlock(ticket))
        await local.update(UserEntry.model_validate({"info": {"enabled": False}}))
        assert not host.is_locked and not host.info.enabled
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_disconnect_while_first_config_request_is_queued():
    from app.execution_session.config_host import ConfigSession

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
    from app.execution_session.config_host import ConfigSession
    from app.models.config import UserEntry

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
    from app.execution_session.config_host import ConfigSession
    from app.models.config import UserEntry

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
    from app.execution_session.config_host import ConfigSession
    from app.execution_session.errors import SessionUnavailable
    from app.models.config import UserEntry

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
