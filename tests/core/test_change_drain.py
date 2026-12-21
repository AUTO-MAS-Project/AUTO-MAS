"""封口、任务收尾与旧插件重启协议的进程内并发契约。"""

import asyncio
import sqlite3
import threading
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from loguru import logger

from app import core
from app.api import _config_editors, desktop_session, dispatch, games, plugin
from app.api import core as core_api
from app.api.community import accounts as community_accounts
from app.config import ConfigCollection, config_manager
from app.config.core.manager import ConfigManager
from app.core import ChangeGate, Publisher, change_drain, local_control_auth, timer
from app.core.background_tasks import BackgroundTaskRegistry
from app.core.change_drain import ChangeConflict, TaskAdmissionClosed
from app.core.notify.commands import execute_notification_command
from app.core.startup import StartupActivation
from app.core.ws import protocol
from app.models.config import QueueConfig
from app.models.config.game import GameEntry
from app.models.task import TaskItem, TaskMode
from app.plugin.errors import PluginBusyError
from app.utils.contracts.power import PowerSignal
from tests.config_support import activate_config
from tests.core.test_config_triggers import CommandConfig
from tests.support.queue import make_queue
from tests.support.scheduler import Builtin
from tests.support.scheduler import scheduler as scheduler


@pytest.fixture(autouse=True)
def isolated_gate(monkeypatch):
    monkeypatch.delenv("AUTO_MAS_BACKEND_REPO", raising=False)
    monkeypatch.setenv("AUTO_MAS_DEVELOPER_AUTOMATION", "1")
    monkeypatch.setattr(ChangeGate, "_active", None)
    monkeypatch.setattr(ChangeGate, "_stop_error", None, raising=False)
    monkeypatch.setattr(ChangeGate, "_stop_task", None, raising=False)
    monkeypatch.setattr(ChangeGate, "_manual_community_sign_count", 0)
    monkeypatch.setattr(change_drain.config_manager, "_change_pending", False)


@pytest.fixture
def change_client(monkeypatch):
    token = "test-desktop-control-token"
    monkeypatch.setattr(local_control_auth, "_control_token", token)

    def connect(app, peer="127.0.0.1"):
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=(peer, 41000)),
            base_url="http://127.0.0.1:36164",
            headers={local_control_auth.CONTROL_HEADER: token},
        )

    return connect


@pytest.mark.asyncio
@pytest.mark.parametrize("stopping", [False, True])
async def test_stop_retry_clears_error_and_cancels_login_prompt(
    scheduler, monkeypatch, stopping
):
    from app.execution_session import child_provider

    manager = scheduler[0]
    monkeypatch.setattr(core, "TaskManager", manager)
    monkeypatch.setattr(type(manager), "stopping_all", property(lambda self: stopping))
    gate = change_drain._ChangeGate()
    gate.begin("update", "wait")
    gate._active = change_drain.replace(gate.active, policy="stop")
    gate._stop_error = "上次停止失败"
    monkeypatch.setattr(child_provider, "prompt", {"id": "pending-login"})
    answer = asyncio.get_running_loop().create_future()
    monkeypatch.setattr(child_provider, "_answer", answer)

    gate.upgrade_to_stop("update")
    assert gate.snapshot()["stopError"] is None
    assert answer.done() and answer.result() is None


@pytest.mark.asyncio
async def test_stop_retry_does_not_start_session_shutdown_during_state_check(
    scheduler, monkeypatch
):
    from app import execution_session

    monkeypatch.setattr(core, "TaskManager", scheduler[0])
    gate = change_drain._ChangeGate()
    gate.begin("update", "wait")
    gate._active = change_drain.replace(gate.active, policy="stop")
    closing = AsyncMock()
    sessions = SimpleNamespace(active=True, shutdown=closing)
    monkeypatch.setattr(execution_session, "sessions", sessions)
    gate.upgrade_to_stop("update")
    # 状态检查不启动异步收尾，轮询仍按既有契约发起且只发起一次。
    assert gate._draining_sessions is None
    assert gate.snapshot()["isDrained"] is False
    pending = gate._draining_sessions
    assert gate.snapshot()["isDrained"] is False
    assert gate._draining_sessions is pending
    await pending
    closing.assert_awaited_once()
    sessions.active = False
    assert gate.is_drained


@pytest.mark.asyncio
async def test_backup_requires_drained_owner_and_distinguishes_flush_failure(
    scheduler, change_client, monkeypatch, tmp_path
):
    app = FastAPI()
    app.include_router(core_api.router)
    op = "01K9T1B000A1B2C3D4E5F6G7H8"
    body = {
        "ownerId": f"operation:{op}",
        "operationId": op,
        "instanceId": ChangeGate.instance_id,
    }
    path = "/api/core/change-drain"
    monkeypatch.setattr(core_api.Config, "work_path", tmp_path)
    async with change_client(app) as client:
        assert (await client.post(f"{path}/backup", json=body)).status_code == 409
        assert (
            await client.post(f"{path}/begin", json=body | {"policy": "wait"})
        ).status_code == 200
        assert (
            await client.post(f"{path}/backup", json=body | {"instanceId": "other"})
        ).status_code == 409
        with monkeypatch.context() as patch:
            patch.setattr(
                config_manager, "flush", AsyncMock(side_effect=OSError("flush failed"))
            )
            failed = await client.post(f"{path}/backup", json=body)
            assert failed.json()["detail"] == {
                "canSafelyResume": False,
                "code": "CONFIG_FLUSH_FAILED",
            }
        assert not (tmp_path / "backup").exists()
        for error in (
            PermissionError("archive occupied"),
            sqlite3.OperationalError("busy"),
        ):
            with monkeypatch.context() as patch:

                def occupied(*_, failure=error):
                    raise failure

                patch.setattr(core_api, "publish_backup", occupied)
                failed = await client.post(f"{path}/backup", json=body)
                assert failed.json()["detail"] == {
                    "canSafelyResume": True,
                    "code": "BACKUP_PUBLICATION_FAILED",
                }
        ok = await client.post(f"{path}/backup", json=body)
        assert ok.status_code == 200, ok.text
        assert ok.json()["backup"]["verifiedAtStop"] == "pending"
        assert (tmp_path / ok.json()["backup"]["archivePath"]).is_file()
        assert ChangeGate.active.owner_id == body["ownerId"]


@pytest.mark.asyncio
async def test_online_backup_holds_gate_and_config_execution_barrier(
    scheduler, change_client, monkeypatch, tmp_path
):
    app = FastAPI()
    app.include_router(core_api.router)
    op = "01K9T1B000A1B2C3D4E5F6G7H8"
    owner = {"ownerId": f"operation:{op}"}
    path = "/api/core/change-drain"
    entered, leave, writer_started = (
        threading.Event(),
        threading.Event(),
        asyncio.Event(),
    )
    publish = core_api.publish_backup

    def snapshot(*args):
        entered.set()
        assert leave.wait(5)
        return publish(*args)

    async def writer():
        writer_started.set()
        async with config_manager.execution_gate():
            (tmp_path / "late-write").touch()

    monkeypatch.setattr(core_api, "publish_backup", snapshot)
    monkeypatch.setattr(core_api.Config, "work_path", tmp_path)
    async with change_client(app) as client:
        assert (
            await client.post(path + "/begin", json=owner | {"policy": "wait"})
        ).status_code == 200
        pending = asyncio.create_task(
            client.post(
                path + "/backup",
                json=owner
                | {
                    "operationId": op,
                    "instanceId": ChangeGate.instance_id,
                },
            )
        )
        assert await asyncio.to_thread(entered.wait, 5)
        write = asyncio.create_task(writer())
        try:
            await writer_started.wait()
            assert not write.done()
            assert (await client.post(path + "/abort", json=owner)).status_code == 409
            closing = await client.post(
                "/api/core/close", json={"reason": "update_restart"}
            )
            assert closing.status_code == 409
            assert closing.json()["detail"]["reason"] == "backup_in_progress"
        finally:
            leave.set()
        assert (await pending).status_code == 200
        await write
        assert (tmp_path / "late-write").exists()


def selection(sid):
    return {0: {"uid": "-", "children": {0: {"uid": str(sid)}}}}


async def completed(manager, sid):
    uid = await manager.start(TaskMode.AUTO_PROXY, selection(sid))
    run = manager.task_handler[uid]
    await asyncio.wait_for(run.accomplish.wait(), 4)
    assert run.task_info.status == "success"
    return uid


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("peer", "headers", "read_code", "write_code"),
    [
        ("127.0.0.1", {}, 200, 200),
        ("::1", {}, 200, 200),
        ("::ffff:127.0.0.1", {"Host": "[::ffff:127.0.0.1]:36163"}, 200, 200),
        (
            "127.0.0.1",
            {"Host": "localhost:36164", "Origin": "http://localhost:36164"},
            200,
            200,
        ),
        ("192.0.2.10", {}, 403, 403),
        ("::ffff:192.0.2.10", {}, 403, 403),
        ("localhost", {}, 403, 403),
        ("127.0.0.1", {"Origin": "https://evil.example"}, 403, 403),
        ("127.0.0.1", {"Host": "127.0.0.1.evil.example:36164"}, 403, 403),
        ("127.0.0.1", {local_control_auth.CONTROL_HEADER: None}, 200, 403),
        ("127.0.0.1", {local_control_auth.CONTROL_HEADER: "wrong-token"}, 200, 403),
    ],
)
async def test_change_control_auth(
    scheduler, change_client, peer, headers, read_code, write_code
):
    app = FastAPI()
    app.include_router(core_api.router)
    path = "/api/core/change-drain"
    async with change_client(app, peer) as client:
        client.headers["X-Forwarded-For"] = "127.0.0.1"
        for key, value in headers.items():
            if value is None:
                client.headers.pop(key, None)
            else:
                client.headers[key] = value
        assert (await client.get(path)).status_code == read_code
        begin = await client.post(
            f"{path}/begin", json={"ownerId": "update", "policy": "wait"}
        )
        assert begin.status_code == write_code
        if write_code == 200:
            assert (
                await client.post(f"{path}/abort", json={"ownerId": "update"})
            ).status_code == 200
        else:
            assert ChangeGate.active is None and not config_manager._change_pending
            assert (
                await client.post("/api/core/close", json={"reason": "update_restart"})
            ).status_code == 403


@pytest.mark.asyncio
async def test_atomic_admission_rejection_and_drain_lifecycle(
    scheduler, monkeypatch, change_client
):
    manager, _, queues, sid = scheduler
    monkeypatch.setattr(core, "TaskManager", manager)
    monkeypatch.setattr(dispatch, "TaskManager", manager)
    qid = queues.add(
        QueueConfig,
        payload={"Info": {"Name": "分身队列", "ExecutionSession": "desktop"}},
    )
    await queues.commit()

    entered, release = asyncio.Event(), asyncio.Event()
    ending, finish = asyncio.Event(), asyncio.Event()
    activate = TaskItem.activate
    send = Publisher.send

    async def slow_activate(info, **kwargs):
        entered.set()
        await release.wait()
        await activate(info, **kwargs)

    async def slow_ended(sender, *, task):
        ending.set()
        await finish.wait()

    monkeypatch.setattr(TaskItem, "activate", slow_activate)
    app = FastAPI()
    for router in (core_api.router, dispatch.router):
        app.include_router(router)
    assert not any("change-drain" in path for path in app.openapi()["paths"])

    manager.task_ended.connect(slow_ended, sender=manager)
    creating = asyncio.create_task(manager.start(TaskMode.AUTO_PROXY, selection(sid)))
    try:
        async with asyncio.timeout(6), change_client(app) as client:
            await entered.wait()
            control = "/api/core/change-drain"
            res = await client.post(
                f"{control}/begin", json={"ownerId": "update", "policy": "wait"}
            )
            assert res.status_code == 200
            assert res.json()["creatingCount"] == 1 and not res.json()["isDrained"]

            # 各业务入口均明确拒绝，读接口保持可用
            refused = (
                await client.post(
                    "/api/dispatch/start",
                    json={"mode": "AutoProxy", "tasks": {"0": {"uid": str(qid)}}},
                )
            ).json()
            assert (refused["code"], refused["reason"], refused["taskId"]) == (
                409,
                "environment_change_pending",
                "",
            )
            assert "环境变更" in await execute_notification_command(
                "start_queue", "分身队列"
            )
            from app.api.desktop_session import TemporaryStart, temporary_start

            batch = await temporary_start(TemporaryStart(targets=[qid]))
            assert batch["results"][0]["reason"] == "environment_change_pending"
            assert all(
                c.kwargs["type"] != protocol.EXECUTION_SESSION_PROMPT
                for c in send.await_args_list
            )
            assert (
                await client.get("/api/dispatch/runtime-snapshot")
            ).status_code == 200
            assert (
                await client.post(f"{control}/abort", json={"ownerId": "other"})
            ).status_code == 409

            # 创建完成进入运行与收尾窗口期间保持未排空，且最终状态可查
            release.set()
            uid = await creating
            run = manager.task_handler[uid]
            await ending.wait()
            snap = ChangeGate.snapshot()
            assert (
                snap["runningCount"],
                snap["finishingCount"],
                snap["isDrained"],
            ) == (
                0,
                1,
                False,
            )
            assert (await client.get(f"/api/dispatch/task/{uid}")).json()[
                "status"
            ] == "success"

            finish.set()
            await run.accomplish.wait()
            assert ChangeGate.is_drained
            assert (
                await client.post(f"{control}/abort", json={"ownerId": "update"})
            ).status_code == 200
            assert await completed(manager, sid) != uid
    finally:
        release.set()
        finish.set()
        manager.task_ended.disconnect(slow_ended, sender=manager)


@pytest.mark.asyncio
async def test_legacy_plugin_seal_and_lifecycle_hold(monkeypatch):
    installation_id = uuid4()
    owner = f"plugin:{installation_id}"
    monkeypatch.setattr(
        "app.plugin.uv.environment.read_installation",
        lambda: SimpleNamespace(
            progress=SimpleNamespace(
                installationId=installation_id, state="waiting_restart"
            )
        ),
    )
    install = plugin.PluginInstallationRestartIn(installationId=installation_id)

    # 通用更新封口阻断插件生命周期与旧安装协议，且旧协议不能释放通用封口
    generic = ChangeGate.begin(owner, "wait")
    with pytest.raises(PluginBusyError):
        async with core.Plugin._hold():
            pytest.fail("更新封口期间进入了插件生命周期")
    assert not (await plugin.prepare_plugin_installation_restart(install)).ready
    assert (await plugin.resume_after_plugin_installation_restart(install)).code == 409
    assert ChangeGate.active is generic
    ChangeGate.abort(owner)

    # 旧安装协议独立持有 legacy_plugin 封口，不支持通用变更接口操作
    assert (await plugin.prepare_plugin_installation_restart(install)).ready
    assert ChangeGate.active.source == "legacy_plugin"
    for action in (ChangeGate.abort, ChangeGate.upgrade_to_stop):
        with pytest.raises(ChangeConflict):
            action(owner)
    assert (await plugin.prepare_plugin_installation_restart(install)).ready
    await plugin.resume_after_plugin_installation_restart(install)
    assert ChangeGate.active is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("policy", "field"), [("wait", "run"), ("stop", "fixed")])
async def test_admitted_trigger_can_finish_plugin_operation(
    scheduler, monkeypatch, policy, field
):
    monkeypatch.setattr(core, "TaskManager", scheduler[0])
    dispatcher = ConfigManager()
    background = BackgroundTaskRegistry()
    dispatcher.initialize_triggers(background, max_running=1)
    monkeypatch.setattr(change_drain, "config_manager", dispatcher)
    monkeypatch.setattr("app.core.plugin.manager.config_manager", dispatcher)
    entry = CommandConfig.build()
    await entry.activate()

    async def hold_plugin():
        async with core.Plugin._hold():
            pass

    async def plugin_operation(self):
        self._started.set()
        await self._release.wait()
        with pytest.raises(PluginBusyError):
            await asyncio.create_task(hold_plugin())
        await hold_plugin()
        self._calls += 1

    monkeypatch.setattr(CommandConfig, "run_command", plugin_operation)
    try:
        uid = dispatcher.submit_trigger(entry, group="action", field=field, value=True)
        await asyncio.wait_for(entry._started.wait(), 2)
        ChangeGate.begin("update", policy)
        with pytest.raises(PluginBusyError):
            await hold_plugin()
        entry._release.set()
        assert await background.get_group("config-triggers").drain(2)
        if policy == "stop":
            await core.TaskManager.stop("ALL")
        assert background.public_result(uid).state == "succeeded"
        assert entry._calls == 1 and ChangeGate.is_drained
    finally:
        entry._release.set()
        await dispatcher.shutdown_triggers()


@pytest.mark.asyncio
@pytest.mark.parametrize("seal_during_commit", [False, True])
async def test_game_update_with_trigger_rejects_before_saving(
    tmp_path, monkeypatch, seal_during_commit
):
    collection = ConfigCollection.build([GameEntry])
    path = tmp_path / "games.yaml"
    await activate_config(collection, path)
    monkeypatch.setattr(core.Config, "GameConfig", collection)
    uid = collection.add(GameEntry, payload={"info": {"name": "旧名称"}})
    await collection.commit()
    await config_manager.flush()
    entry = collection[uid]
    before = path.read_bytes()

    async def seal(sender, event):
        ChangeGate.begin("update", "wait")

    if seal_during_commit:
        entry.connect(seal, kind="set", group="info", field="name")
    else:
        ChangeGate.begin("update", "wait")
    app = FastAPI()
    app.include_router(games.router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as client:
        response = await client.post(
            "/api/games/update",
            json={
                "gameId": str(uid),
                "data": {"info": {"name": "新名称"}, "action": {"refresh": True}},
            },
        )
    await config_manager.flush()
    assert entry.info.name == "旧名称" and path.read_bytes() == before
    assert not entry.is_locked and config_manager.active_trigger_count == 0
    assert response.status_code == 200
    assert response.json() == {
        "code": 409,
        "status": "error",
        "message": "正在准备环境变更，暂不接受新的配置操作。",
        "triggerTasks": {},
        "fieldErrors": {},
        "reason": "environment_change_pending",
    }


@pytest.mark.asyncio
async def test_trigger_admission_and_stop_cancellation(monkeypatch):
    dispatcher = ConfigManager()
    background = BackgroundTaskRegistry()
    dispatcher.initialize_triggers(background, max_running=3)
    monkeypatch.setattr(change_drain, "config_manager", dispatcher)
    monkeypatch.setattr(_config_editors, "config_manager", dispatcher)
    monkeypatch.setattr("app.config.core.entry.config_manager", dispatcher)
    entry = CommandConfig.build()
    await entry.activate()

    async def write(field, value):
        patch = CommandConfig.model_validate({"action": {field: value}})
        return await _config_editors.config_update_result(
            entry, entry.update(patch), _config_editors.ConfigUpdateOut()
        )

    try:
        fixed = (await write("fixed", True)).triggerTasks["action.fixed"]
        await entry._started.wait()
        ChangeGate.begin("update", "wait")
        assert (
            ChangeGate.snapshot()["activeTriggerCount"] == 1
            and not ChangeGate.is_drained
        )
        assert (await write("fixed", True)).triggerTasks["action.fixed"] == fixed
        assert (await write("run", None)).code == 200
        refused = await write("run", True)
        assert (refused.code, refused.reason) == (409, "environment_change_pending")

        entry._release.set()
        assert await background.get_group("config-triggers").drain(2)
        assert (
            background.public_result(fixed).state == "succeeded"
            and ChangeGate.is_drained
        )

        ChangeGate.abort("update")
        running = (await write("run", True)).triggerTasks["action.run"]
        ChangeGate.begin("update", "stop")
        assert await background.get_group("config-triggers").drain(2)
        await core.TaskManager.stop("ALL")
        assert background.public_result(running).state == "cancelled"
    finally:
        entry._release.set()
        await dispatcher.shutdown_triggers()


@pytest.mark.asyncio
async def test_stop_policy_upgrade_retry_and_error_isolation(
    scheduler, monkeypatch, change_client
):
    manager, _, _, _ = scheduler
    monkeypatch.setattr(core, "TaskManager", manager)
    first_err, second_err = (
        RuntimeError("first stop failed"),
        OSError("second stop failed"),
    )
    retried = asyncio.Event()
    uid1, uid2 = uuid4(), uuid4()

    async def stop_first():
        if not retried.is_set():
            raise first_err
        manager._running.pop(uid1, None)

    async def stop_second():
        if not retried.is_set():
            raise second_err
        manager._running.pop(uid2, None)

    monkeypatch.setattr(
        manager,
        "_running",
        {
            uid1: SimpleNamespace(stop=stop_first),
            uid2: SimpleNamespace(stop=stop_second),
        },
    )
    app = FastAPI()
    app.include_router(core_api.router)
    path = "/api/core/change-drain"
    messages = []
    sink = logger.add(messages.append, level="ERROR")
    try:
        first = ChangeGate.begin("update", "wait")
        assert ChangeGate.begin("update", "wait") is first
        upgraded = ChangeGate.begin("update", "stop")
        assert upgraded.policy == "stop" and upgraded.lease_id == first.lease_id
        with pytest.raises(ChangeConflict) as conflict:
            ChangeGate.begin("update", "wait")
        assert conflict.value.reason == "policy_downgrade"

        with pytest.raises(RuntimeError, match="first stop failed"):
            await manager.begin_stop_all()
        assert any(m.record["exception"].value is second_err for m in messages)

        async with change_client(app) as client:
            snap = (await client.get(path)).json()
            assert snap["stopError"] == "first stop failed" and not snap["isDrained"]
            assert (
                await client.post(f"{path}/stop", json={"ownerId": "other"})
            ).status_code == 409
            retried.set()
            retry = await client.post(f"{path}/stop", json={"ownerId": "update"})
            assert retry.status_code == 200 and retry.json()["stopError"] is None
            await manager.begin_stop_all()
            assert (await client.get(path)).json()["isDrained"]
    finally:
        logger.remove(sink)
        manager._running.clear()


@pytest.mark.asyncio
async def test_stop_drains_cleanup_and_keeps_barrier_on_abort(scheduler, monkeypatch):
    manager, scripts, _, sid = scheduler
    monkeypatch.setattr(core, "TaskManager", manager)
    monkeypatch.setattr(dispatch, "TaskManager", manager)
    started, finishing, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    class Waiting(Builtin):
        async def main_task(self):
            started.set()
            await release.wait()

    async def hold_finalizer(sender, *, task):
        finishing.set()
        await release.wait()

    manager.manager_factories = {type(scripts[sid]): Waiting}
    manager.task_ended.connect(hold_finalizer, sender=manager)
    try:
        async with asyncio.timeout(6):
            old = await manager.start(TaskMode.AUTO_PROXY, selection(sid))
            await started.wait()
            ChangeGate.begin("update", "wait")
            assert (
                await core_api.stop_change(core_api.ChangeOwnerIn(ownerId="update"))
            )["stoppingAll"]
            await finishing.wait()
            ChangeGate.abort("update")
            assert not ChangeGate.is_drained
            with pytest.raises(RuntimeError, match="停止全部"):
                await manager.start(TaskMode.AUTO_PROXY, selection(sid))
            release.set()
            await manager.stop("ALL")
            assert manager.get_task_status(str(old)).status == "cancelled"
            assert await completed(manager, sid) != old
    finally:
        release.set()
        manager.task_ended.disconnect(hold_finalizer, sender=manager)


@pytest.mark.asyncio
@pytest.mark.parametrize("cleanup", ["game", "process"])
async def test_stop_drains_in_progress_task_cleanup(scheduler, monkeypatch, cleanup):
    from app.core.game_manager import _GameManager
    from app.models.config import ScriptEntry, UserEntry
    from app.models.config.game import GameDeviceEntry, GameEntry
    from app.plugin.base.game import GameControl
    from app.plugin.base.script import ScriptTypeDecl
    from app.task.user_expander import UserExpander
    from app.utils.common.process.scope import TaskProcessScope

    manager, scripts, _, _ = scheduler
    monkeypatch.setattr(core, "TaskManager", manager)
    started, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def finish_cleanup(_):
        started.set()
        await release.wait()
        finished.set()

    class Script(ScriptEntry):
        pass

    class FinishedPlugin(UserExpander):
        async def main_task(self):
            pass

        def build_worker(self, user, config, *, device=None):
            pytest.fail("主流程已完成")

    class Control(GameControl):
        async def refresh(self):
            pass

        async def open(self, device_uid, *, ticket):
            self.check_subscription(device_uid, ticket)

        close = show = hide = minimize = maximize = open

        async def _on_device_unsubscribed(self, device_uid):
            if cleanup == "game":
                await finish_cleanup(device_uid)

    game_configs = ConfigCollection.build(GameEntry)
    await game_configs.activate()
    gid = game_configs.add(GameEntry)
    await game_configs.commit()
    game = game_configs[gid]
    did = game.devices.add(GameDeviceEntry)
    await game.devices.commit()
    _GameManager.create_control(config=game, control_class=Control)
    monkeypatch.setattr(core.Config, "GameConfig", game_configs)
    monkeypatch.setitem(config_manager._collections, "games", game_configs)
    monkeypatch.setattr(core, "GameManager", _GameManager())
    scripts.add_type(Script)
    await scripts.commit()
    sid = scripts.add(
        Script, payload={"game": {"game_id": str(gid), "device_id": str(did)}}
    )
    await scripts.commit()
    monkeypatch.setattr(manager, "plugin_expander", FinishedPlugin)
    declaration = ScriptTypeDecl(Script, UserEntry, FinishedPlugin)
    monkeypatch.setattr(core.Plugin, "script_decl", lambda entry: declaration)
    if cleanup == "process":
        monkeypatch.setattr(TaskProcessScope, "force_close", finish_cleanup)

    uid = await manager.start(TaskMode.AUTO_PROXY, selection(sid))
    run = manager.task_handler[uid]
    try:
        async with asyncio.timeout(4):
            await started.wait()
            ChangeGate.begin("update", "stop")
            while not run._task.cancelling() and not run._task.done():
                await asyncio.sleep(0)
            assert not ChangeGate.is_drained
            release.set()
            await manager.stop("ALL")
            assert finished.is_set() and ChangeGate.is_drained
    finally:
        release.set()
        await asyncio.wait_for(run.accomplish.wait(), 4)


@pytest.mark.asyncio
async def test_power_countdown_and_signal_suppression(scheduler, monkeypatch):
    manager, scripts, queues, sid = scheduler
    monkeypatch.setattr(core, "TaskManager", manager)
    power = core.Power

    await power.set_signal(PowerSignal.SLEEP, overwrite=True)
    assert await power.start_power_task()
    with pytest.raises(ChangeConflict) as conflict:
        ChangeGate.begin("owner", "wait")
    assert conflict.value.reason == "power_countdown_active" and not ChangeGate.active
    await power.cancel_power_task()

    entered, release = asyncio.Event(), asyncio.Event()

    class Waiting(Builtin):
        async def main_task(self):
            entered.set()
            await release.wait()
            await super().main_task()

    manager.manager_factories = {type(scripts[sid]): Waiting}
    qid, queue = await make_queue(
        queues, sid, now=datetime.now().astimezone(), cycle=False
    )
    queue.Info.AfterAccomplish = PowerSignal.SLEEP
    await queue.commit()
    uid = await manager.start(TaskMode.AUTO_PROXY, {0: {"uid": str(qid)}})
    run = manager.task_handler[uid]
    await entered.wait()

    await power.set_signal(PowerSignal.REBOOT, overwrite=True)
    Publisher.send.reset_mock()
    ChangeGate.begin("owner", "wait")
    await asyncio.sleep(0)
    assert power.signal == PowerSignal.NO_ACTION
    Publisher.send.assert_awaited_once()
    assert Publisher.send.await_args.kwargs["type"] == protocol.POWER_SIGN_UPDATED
    with pytest.raises(TaskAdmissionClosed):
        await power.set_signal(PowerSignal.SLEEP, overwrite=True)

    release.set()
    await run.accomplish.wait()
    assert ChangeGate.is_drained and power.power_task is None
    ChangeGate.abort("owner")
    assert power.signal == PowerSignal.NO_ACTION and not await power.start_power_task()


@pytest.mark.asyncio
async def test_desktop_batch_keeps_first_admission_and_allows_preview(
    scheduler, monkeypatch
):
    manager, _, queues, sid = scheduler
    monkeypatch.setattr(core, "TaskManager", manager)
    first, second = [queues.add(QueueConfig) for _ in range(2)]
    await queues.commit()
    from app.models.config import QueueItem

    approvals = []
    for uid in (first, second):
        items = queues[uid].QueueItem
        row = items.add(QueueItem, payload={"Info": {"ScriptId": str(sid)}})
        await items.commit()
        approvals.append([str(row), str(sid)])
    monkeypatch.setattr(desktop_session, "authenticated", lambda token: token == "test")
    start = manager.start

    async def start_and_seal(*args, **kwargs):
        uid = await start(*args, **kwargs)
        ChangeGate.begin("update", "wait")
        return uid

    monkeypatch.setattr(manager, "start", start_and_seal)
    app = FastAPI()
    app.include_router(desktop_session.router)
    body = {"targets": [str(first), str(second)], "confirmedMain": approvals}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://localhost",
        headers={local_control_auth.CONTROL_HEADER: "test"},
    ) as client:
        path = "/internal/execution-session/temporary"
        accepted, rejected = (await client.post(path, json=body)).json()["results"]
        assert accepted["taskId"] and rejected["reason"] == "environment_change_pending"
        preview = (await client.post(path, json={**body, "preview": True})).json()[
            "results"
        ]
        assert [item["code"] for item in preview] == ["", ""]


@pytest.mark.asyncio
async def test_community_sign_admission_drain_and_startup_resume(
    scheduler, monkeypatch
):
    monkeypatch.setattr(core, "TaskManager", scheduler[0])

    class _ToolsConfigStub:
        GameSign = SimpleNamespace(Enabled=True, RunOnStartup=True)
        GameSign_Accounts: dict[str, object] = {}
        update = AsyncMock()

        @classmethod
        def model_validate(cls, payload):
            return payload

    tools_config = _ToolsConfigStub()
    monkeypatch.setattr(timer.Config, "ToolsConfig", tools_config)
    monkeypatch.setattr(community_accounts.Config, "ToolsConfig", tools_config)
    monkeypatch.setattr(
        community_accounts.Config, "update_community_results", AsyncMock()
    )
    monkeypatch.setattr(
        community_accounts.Notify.community, "submit", AsyncMock(return_value=[])
    )

    # 1. 已开始的启动签到在 wait / stop 策略下保持未排空，自然完成后排空
    clock = timer._MainTimer()
    monkeypatch.setattr(core, "MainTimer", clock)
    started, release = asyncio.Event(), asyncio.Event()

    async def slow_startup_sign(*, source=None):
        started.set()
        await release.wait()
        return []

    monkeypatch.setattr(clock, "try_community_for_task", slow_startup_sign)
    clock.schedule_community_for_startup()
    try:
        async with asyncio.timeout(4):
            await started.wait()
            ChangeGate.begin("update", "wait")
            assert ChangeGate.snapshot()["activeCommunitySignCount"] == 1
            assert not ChangeGate.is_drained

            ChangeGate.upgrade_to_stop("update")
            await core.TaskManager.stop("ALL")
            assert not ChangeGate.is_drained and not clock.community_sign_task.done()

            release.set()
            await clock.community_sign_task
            assert ChangeGate.snapshot()["activeCommunitySignCount"] == 0
            assert ChangeGate.is_drained

            # 2. 封口期间任务附带签到直接以空结果回调跳过，不启动新任务
            received = []
            clock.schedule_community_for_task(
                source="task_manual", on_completed=received.append
            )
            assert received == [[]] and clock.community_sign_task is None

            # 3. 启动阶段遇封口延后，撤销后补发一次启动签到
            startup = StartupActivation(deferred=False)
            startup.prepare(deferred=False, start_reason="normal")
            monkeypatch.setattr(timer, "Startup", startup)
            deferred_clock = timer._MainTimer()
            monkeypatch.setattr(core, "MainTimer", deferred_clock)
            resumed = asyncio.Event()

            async def resume_sign(*, source=None):
                resumed.set()
                return []

            monkeypatch.setattr(deferred_clock, "try_community_for_task", resume_sign)
            for name in (
                "second_task",
                "wakeup_task",
                "hour_task",
                "calendar_task",
                "timed_start",
            ):
                monkeypatch.setattr(deferred_clock, name, AsyncMock())
            await deferred_clock._start_automatic_work()
            await asyncio.gather(
                deferred_clock.second_timer,
                deferred_clock.wakeup_timer,
                deferred_clock.hour_timer,
                deferred_clock.calendar_timer,
            )
            assert deferred_clock.community_sign_task is None
            deferred_clock._dispatch_pending_startup_sign()
            assert deferred_clock.community_sign_task is None

            ChangeGate.abort("update")
            deferred_clock._dispatch_pending_startup_sign()
            await resumed.wait()
            await deferred_clock.community_sign_task
            assert ChangeGate.is_drained
    finally:
        release.set()
        if clock.community_sign_task is not None:
            await asyncio.gather(clock.community_sign_task, return_exceptions=True)

    # 4. 手动签到：在途期间保持未排空，封口后新请求返回 409
    manual_started, manual_release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def slow_manual_sign(*, force=False):
        nonlocal calls
        calls += 1
        manual_started.set()
        await manual_release.wait()
        return []

    monkeypatch.setattr(
        community_accounts.Community, "run_community_sign_in", slow_manual_sign
    )
    app = FastAPI()
    app.include_router(community_accounts.router)
    async with (
        asyncio.timeout(4),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost"
        ) as client,
    ):
        in_flight = asyncio.create_task(client.post("/api/tools/sign"))
        try:
            await manual_started.wait()
            ChangeGate.begin("update", "wait")
            assert ChangeGate.snapshot()["activeCommunitySignCount"] == 1
            assert not ChangeGate.is_drained

            blocked = (await client.post("/api/tools/sign")).json()
            assert blocked["code"] == 409 and "环境变更" in blocked["message"]

            manual_release.set()
            assert (await in_flight).json()["code"] == 200
            assert ChangeGate.snapshot()["activeCommunitySignCount"] == 0
            assert ChangeGate.is_drained

            blocked_idle = (await client.post("/api/tools/sign")).json()
            assert blocked_idle["code"] == 409 and "环境变更" in blocked_idle["message"]
            assert calls == 1
        finally:
            manual_release.set()
            await asyncio.gather(in_flight, return_exceptions=True)


@pytest.mark.asyncio
async def test_calendar_notifications_paused_during_change(monkeypatch):
    clock = timer._MainTimer()
    send = AsyncMock()
    monkeypatch.setattr(timer.GameCalendar, "has_due_reminders", lambda: True)
    monkeypatch.setattr(timer.GameCalendar, "send_due_reminders", send)

    ChangeGate.begin("update", "wait")
    await clock.schedule_calendar_notifications()
    assert clock.calendar_send_task is None
    send.assert_not_awaited()

    ChangeGate.abort("update")
    await clock.schedule_calendar_notifications()
    assert clock.calendar_send_task is not None
    await clock.calendar_send_task
    send.assert_awaited_once()


@pytest.mark.asyncio
async def test_confirm_can_seal_without_closing_sessions_then_stop_with_same_lease(
    scheduler, change_client, monkeypatch
):
    from app import execution_session

    manager = scheduler[0]
    monkeypatch.setattr(core, "TaskManager", manager)
    closed = AsyncMock()
    sessions = SimpleNamespace(active=True, shutdown=closed)
    monkeypatch.setattr(execution_session, "sessions", sessions)
    app = FastAPI()
    app.include_router(core_api.router)
    path = "/api/core/change-drain"
    owner = {"ownerId": "operation:plugin", "instanceId": ChangeGate.instance_id}
    async with change_client(app) as client:
        for reject in (True, False):
            start = await client.post(
                path + "/begin",
                json=owner | {"policy": "wait", "deferSessionClose": True},
            )
            assert start.status_code == 200
            lease = start.json()["leaseId"]
            assert start.json()["isDrained"] is False
            assert ChangeGate._stop_task is None
            assert ChangeGate._draining_sessions is None
            with pytest.raises(TaskAdmissionClosed):
                ChangeGate.check_accepting()

            wrong = await client.post(
                path + "/begin", json=owner | {"policy": "stop", "leaseId": "old-lease"}
            )
            assert wrong.status_code == 409
            assert ChangeGate.active.policy == "wait"
            if reject:
                for wrong_owner in ({"leaseId": "old-lease"}, {"ownerId": "other"}):
                    stale = await client.post(path + "/abort", json=owner | wrong_owner)
                    assert stale.status_code == 409
                    assert ChangeGate.active.lease_id == lease
                    assert not ChangeGate.accepting
                abort = await client.post(
                    path + "/abort", json=owner | {"leaseId": lease}
                )
                assert abort.json()["releasedOwnerId"] == owner["ownerId"]
                ChangeGate.check_accepting()
                closed.assert_not_awaited()
                continue

            stop = await client.post(
                path + "/begin", json=owner | {"policy": "stop", "leaseId": lease}
            )
            assert stop.status_code == 200
            assert stop.json()["leaseId"] == lease
            assert stop.json()["policy"] == "stop"
            with pytest.raises(TaskAdmissionClosed):
                ChangeGate.check_accepting()
            stopping = ChangeGate._stop_task
            assert stopping is not None
            await stopping
            assert (await client.get(path)).status_code == 200
            await client.post(path + "/abort", json=owner | {"leaseId": lease})
    closed.assert_awaited_once()


@pytest.mark.asyncio
async def test_abort_waits_for_session_shutdown_before_accepting(
    scheduler, change_client, monkeypatch
):
    from app import execution_session

    started, finish = asyncio.Event(), asyncio.Event()

    async def shutdown():
        started.set()
        await finish.wait()
        sessions.active = False

    sessions = SimpleNamespace(active=True, shutdown=shutdown)
    monkeypatch.setattr(execution_session, "sessions", sessions)
    monkeypatch.setattr(core, "TaskManager", scheduler[0])
    app = FastAPI()
    app.include_router(core_api.router)
    path = "/api/core/change-drain"
    owner = {"ownerId": "operation:upgrade"}
    async with change_client(app) as client, asyncio.timeout(4):
        opened = await client.post(path + "/begin", json=owner | {"policy": "wait"})
        await started.wait()
        try:
            pending = asyncio.create_task(
                client.post(
                    path + "/abort", json=owner | {"leaseId": opened.json()["leaseId"]}
                )
            )
            await asyncio.sleep(0)
            assert not pending.done()
            with pytest.raises(TaskAdmissionClosed):
                ChangeGate.check_accepting()
        finally:
            finish.set()
        assert not (await pending).json()["active"]
        ChangeGate.check_accepting()


@pytest.mark.asyncio
@pytest.mark.parametrize("with_receipt", [False, True])
async def test_cancel_does_not_start_session_shutdown(
    scheduler, change_client, monkeypatch, with_receipt
):
    from app import execution_session

    manager = scheduler[0]
    monkeypatch.setattr(core, "TaskManager", manager)
    owner = {"ownerId": "operation:cancel", "instanceId": ChangeGate.instance_id}
    sessions = SimpleNamespace(active=True, shutdown=AsyncMock())
    monkeypatch.setattr(execution_session, "sessions", sessions)
    # 最后一个任务刚结束，尚未再读排空快照，此刻按取消。
    change = ChangeGate.begin(owner["ownerId"], "wait")
    app = FastAPI()
    app.include_router(core_api.router)
    async with change_client(app) as client:
        response = await client.post(
            "/api/core/change-drain/abort",
            json=owner | ({"leaseId": change.lease_id} if with_receipt else {}),
        )
        assert response.json() == {
            "instanceId": ChangeGate.instance_id,
            "releasedOwnerId": owner["ownerId"],
            "accepting": True,
        }
        replay = await client.post("/api/core/change-drain/abort", json=owner)
        assert replay.json() == response.json()
    await asyncio.sleep(0)
    sessions.shutdown.assert_not_awaited()
    ChangeGate.check_accepting()
