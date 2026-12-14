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

    async def ensure_ready(self, target, *, timeout=None, cancel_event=None):
        self.calls += 1
        self.started.set()
        if not self.ready.is_set():
            await cancel_event.wait()
            self.stopped.set()
            raise asyncio.CancelledError
        return ReadySession(target, 2, "test", self.calls, adopted=self.adopted)

    async def request_close(self, session_id, *, mode="logoff", force=False):
        self.stopped.set()
        return CloseResult(True)

    async def spawn_worker(self, session, *, worker_spec):
        raise AssertionError("失效租约不可启动进程")


class Local(Child):
    kind = "local_user"

    def conflicts_with(self):
        return ()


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


def test_options_scope():
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    import sys

    options = ["main", "child_session"] if sys.platform == "win32" else ["main"]
    for scope, expected in (("script", options), ("queue_item", ["inherit", *options])):
        result = client.get("/api/execution-session/options", params={"scope": scope})
        assert [option["value"] for option in result.json()["data"]] == expected
    assert client.get("/api/execution-session/options?scope=x").status_code == 422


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
@pytest.mark.parametrize("keep", [False, True])
async def test_detach_keeps_task_created_session_only_when_requested(keep):
    manager = ExecutionSessionManager(grace=0)
    provider = Child()
    provider.ready.set()
    manager.register(provider)
    lease = await manager.acquire_session_lease(child)
    manager.preview(child, True)
    lease.release()

    manager.preview(child, False, keep=keep)
    await manager.settle_idle()
    assert provider.stopped.is_set() is not keep
    assert manager.active is keep
    await manager.shutdown()


@pytest.mark.asyncio
async def test_task_in_manually_opened_session_drains_before_idle_logoff():
    manager = ExecutionSessionManager(grace=0)
    provider = Child()
    provider.ready.set()
    manager.register(provider)
    preview_lease = await manager.acquire_session_lease(child, preview=True)
    manager.preview(child, True)
    preview_lease.release()
    task = await manager.acquire_session_lease(child)

    manager.preview(child, False, keep=False)
    await manager.settle_idle()
    assert manager.active
    assert not provider.stopped.is_set()

    task.release()
    await manager.settle_idle()
    assert provider.stopped.is_set()
    assert not manager.active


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

    manager.preview(child, False, keep=False)
    assert manager._slots[child].origin == "adopted"
    task.release()
    await manager.settle_idle()
    assert manager.active
    assert not provider.stopped.is_set()
    await manager.shutdown()


@pytest.mark.asyncio
async def test_detach_view_clears_preview_attached_when_provider_fails(monkeypatch):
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
        await desktop_session.update_view(
            desktop_session.ViewUpdate(action="detach", keep=False)
        )

    assert manager._slots[child].preview_attached is False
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
    paths = [root, root / "plugins/auto_mas_core/src", root / ".test-plugins"]
    code = """
from app.execution_session.services import WorkerServices, install_worker_services
services = WorkerServices(*(object() for _ in range(7)))
install_worker_services(services)
import whimbox_adapter
import auto_mas_core
import app.core
from app.models.config import ScriptEntry
assert issubclass(whimbox_adapter.PLUGIN.decl.script_type, ScriptEntry)
assert auto_mas_core.Config is services.config is app.core.Config
assert auto_mas_core.Publisher is services.publisher is app.core.Publisher
assert auto_mas_core.History is services.history is app.core.History
assert app.core.Notify is services.notify
assert app.core.GameManager is services.game_manager
assert app.core.Downloads is services.downloads
assert app.core.GameMaintenance is services.game_maintenance
from app.execution_session.errors import SessionUnsupported
for name in ("MainTimer", "TaskManager", "ChangeGate", "MCP", "Power"):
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
@pytest.mark.parametrize("stage", ["script", "user"])
async def test_real_l3_replays_validation_failure(
    scheduler, tmp_path, monkeypatch, stage
):
    import os
    from contextlib import nullcontext
    from dataclasses import replace
    from unittest.mock import AsyncMock, Mock
    from uuid import uuid4

    from whimbox_adapter import PLUGIN

    from app.core import Config, Notify, Plugin
    from app.core.task_manager import _TaskManager
    from app.models.task import TaskItem, TaskUserItem
    from app.task import script_expander

    class LocalWorker(Child):
        async def spawn_worker(self, session, *, worker_spec):
            env = os.environ.copy()
            root = worker_spec.source_root
            env["PYTHONPATH"] = os.pathsep.join(
                [
                    str(root),
                    str(root / "plugins/auto_mas_core/src"),
                    str(root / ".test-plugins"),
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
        lambda entry: nullcontext((decl, "whimbox_adapter")),
    )
    monkeypatch.setattr(Plugin, "check_prefetch", decl.prefetch_check)
    (tmp_path / "work").mkdir()
    (tmp_path / "game").mkdir()
    payload = {"Info": {"RootPath": str(tmp_path / "game")}} if stage == "user" else {}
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
    account = entry.users.add(PLUGIN.decl.user_type)
    disabled = entry.users.add(
        PLUGIN.decl.user_type, payload={"Info": {"Status": False}}
    )
    await entry.users.commit()
    uid = script.users.add(TaskUserItem, payload={"info": {"user_id": str(account)}})
    skip = script.users.add(TaskUserItem, payload={"info": {"user_id": str(disabled)}})
    await script.users.commit()
    from app.models.notification.channel import DispatchResult

    report = AsyncMock(return_value=DispatchResult(queued=True))
    monkeypatch.setattr(Notify, "push_proxy_result", report)
    expander = script_expander.ScriptExpander(
        task, _TaskManager(plugin_expander=Mock(side_effect=AssertionError))
    )
    await asyncio.wait_for(expander._run_script(script), 30)
    assert not entry.is_locked
    assert (await manager.request_close(child)).closed
    if stage == "user":
        assert script.users[skip].status == "跳过", (
            script.status,
            script.current.log,
            script.users[uid].status,
            report.await_count,
            provider.calls,
        )
        assert not entry.users[account].is_locked
        assert not entry.users[disabled].is_locked
    assert script.status == "异常"
    assert script.users[uid].status == "异常"
    reason = script.users[uid].iter_history_logs()[0][1].status
    assert ("安装目录" if stage == "script" else "whimbox_app.exe") in reason
    assert report.await_args.kwargs["task_info"] is task


@pytest.mark.asyncio
async def test_user_patch_after_commit_uses_host_ticket_and_rejects_late_write():
    from uuid import uuid4

    from whimbox_adapter import PLUGIN

    from app.config import config_manager
    from app.execution_session.remote_runner import RemoteL3Runner
    from app.execution_session.rpc_bridge import Accounts
    from app.models.task import TaskUserItem

    entry = PLUGIN.decl.script_type.build(uid=uuid4())
    await entry.activate()
    account = entry.users.add(
        PLUGIN.decl.user_type, payload={"Info": {"RemainedDay": 1}}
    )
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
        async with Accounts(Loopback(), PLUGIN.decl.user_type).open(
            script.users[uid]
        ) as user:
            assert entry.users[account].is_locked
            async with config_manager.transaction():
                user.Info.RemainedDay = 0
                user.Data.ProxyTimes = 2
                await user.commit()
                assert entry.users[account].Info.RemainedDay == 1
            assert entry.users[account].Info.RemainedDay == 0
            assert entry.users[account].Data.ProxyTimes == 2
            with pytest.raises(SessionUnavailable):
                await runner.dispatch(
                    "patch_user",
                    {"uid": str(uid), "patch": {"Info": {"Name": "other"}}},
                )
    assert not entry.users[account].is_locked
    with pytest.raises(SessionUnavailable):
        await runner.dispatch(
            "patch_user", {"uid": str(uid), "patch": {"Data": {"ProxyTimes": 0}}}
        )


@pytest.mark.asyncio
async def test_group_lock_rolls_back_busy_prefix_and_releases_after_failure():
    from uuid import uuid4

    from whimbox_adapter import PLUGIN

    from app.execution_session.remote_runner import RemoteL3Runner
    from app.execution_session.rpc_bridge import Accounts
    from app.models.task import TaskUserItem

    entry = PLUGIN.decl.script_type.build(uid=uuid4())
    await entry.activate()
    accounts = [entry.users.add(PLUGIN.decl.user_type) for _ in range(2)]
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
        async with Accounts(Local(), PLUGIN.decl.user_type).group(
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
    Downloads.release.assert_awaited_once_with("file", owner=f"worker:{script.uid}")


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

    async def execute(request, connection):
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
async def test_temporary_child_is_per_item_and_never_changes_defaults(
    scheduler, monkeypatch
):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.config import ConfigCollection, config_manager
    from app.core import Config, Plugin
    from app.execution_session.temporary import launch, preview
    from app.models.config import GeneralConfig, QueueConfig
    from app.models.task import TaskMode
    from app.task.script_expander import ScriptExpander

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

    async def sessions_for(uid):
        run = manager.task_handler[uid]
        await asyncio.wait_for(run.accomplish.wait(), 4)
        return [s.info.execution_session.kind for s in run.task_info.script_list]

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
    normal = await manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(qid)}})
    assert await sessions_for(normal) == ["main"] * 3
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

    async def connect(target, deadline):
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
    send = AsyncMock()
    monkeypatch.setattr(Publisher, "send", send)

    async def connect(target, deadline):
        await provider._ask("waiting_auth", deadline, "password_required")

    monkeypatch.setattr(provider, "_connect", connect)
    with pytest.raises(TimeoutError):
        await provider.ensure_ready(child, timeout=0.05)
    assert provider.prompt is None
    assert [c.kwargs["data"]["state"] for c in send.await_args_list] == [
        "waiting_auth",
        "idle",
    ]
