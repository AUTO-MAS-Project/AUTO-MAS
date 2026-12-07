"""封口、任务收尾和旧安装协议的进程内并发契约。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI

from app import core
from app.api import config_triggers, dispatch, plugin
from app.api import core as core_api
from app.api.scripts import operations
from app.config.core.manager import ConfigManager
from app.core import ChangeGate, Publisher, change_drain
from app.core.background_tasks import BackgroundTaskRegistry
from app.core.change_drain import ChangeConflict, TaskAdmissionClosed
from app.core.desktop_session.lifecycle import DesktopSessionLifecycle
from app.core.notify.commands import execute_notification_command
from app.core.ws import protocol
from app.models.config import QueueConfig
from app.models.task import TaskItem, TaskMode
from app.utils.contracts.power import PowerSignal
from tests.core.test_config_triggers import CommandConfig
from tests.support.scheduler import scheduler as scheduler


@pytest.fixture(autouse=True)
def isolated_gate(monkeypatch):
    monkeypatch.delenv("AUTO_MAS_BACKEND_REPO", raising=False)
    monkeypatch.setenv("AUTO_MAS_DEVELOPER_AUTOMATION", "1")
    monkeypatch.setattr(ChangeGate, "_active", None)
    monkeypatch.setattr(change_drain.config_manager, "_change_pending", False)


def selection(sid):
    return {0: {"uid": "-", "children": {0: {"uid": str(sid)}}}}


async def completed(manager, sid):
    uid = await manager.start(TaskMode.AUTO_PROXY, selection(sid))
    run = manager.task_handler[uid]
    await asyncio.wait_for(run.accomplish.wait(), 4)
    assert run.task_info.status == "success"
    return uid


@pytest.mark.asyncio
async def test_atomic_admission_and_all_finishing_windows(scheduler, monkeypatch):
    manager, _, queues, sid = scheduler
    monkeypatch.setattr(core, "TaskManager", manager)
    monkeypatch.setattr(dispatch, "TaskManager", manager)
    monkeypatch.setattr(operations, "TaskManager", manager)
    qid = queues.add(
        QueueConfig,
        payload={"Info": {"Name": "分身队列", "ExecutionSession": "desktop"}},
    )
    await queues.commit()
    installation_id = uuid4()
    monkeypatch.setattr(
        "app.plugin.uv.environment.read_installation",
        lambda: SimpleNamespace(
            progress=SimpleNamespace(
                installationId=installation_id, state="waiting_restart"
            )
        ),
    )
    install = plugin.PluginInstallationRestartIn(installationId=installation_id)

    entered, release = asyncio.Event(), asyncio.Event()
    created, publish = asyncio.Event(), asyncio.Event()
    ending, finish = asyncio.Event(), asyncio.Event()
    activate = TaskItem.activate
    send = Publisher.send

    async def slow_activate(info, **kwargs):
        entered.set()
        await release.wait()
        await activate(info, **kwargs)

    async def slow_created(**kwargs):
        if kwargs["type"] == protocol.TASK_CREATED:
            created.set()
            await publish.wait()
        return await send(**kwargs)

    async def slow_ended(sender, *, task):
        ending.set()
        await finish.wait()

    monkeypatch.setattr(TaskItem, "activate", slow_activate)
    app = FastAPI()
    for router in (core_api.router, dispatch.router, operations.router):
        app.include_router(router)
    assert not any("change-drain" in path for path in app.openapi()["paths"])

    manager.task_ended.connect(slow_ended, sender=manager)
    send_patch = patch.object(Publisher, "send", slow_created)
    send_patch.start()
    creating = asyncio.create_task(manager.start(TaskMode.AUTO_PROXY, selection(sid)))
    try:
        async with (
            asyncio.timeout(6),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client,
        ):
            await entered.wait()
            assert not (await plugin.prepare_plugin_installation_restart(install)).ready
            assert not ChangeGate.active
            control = "/api/core/change-drain"
            res = await client.post(
                control + "/begin", json={"ownerId": "update", "policy": "wait"}
            )
            assert res.status_code == 200
            assert res.json()["creatingCount"] == 1 and not res.json()["isDrained"]
            refused = await client.post(
                "/api/dispatch/start",
                json={"mode": "AutoProxy", "tasks": {"0": {"uid": str(qid)}}},
            )
            assert refused.status_code == 200
            for key, value in {
                "reason": "environment_change_pending",
                "taskId": "",
                "code": 409,
                "status": "error",
            }.items():
                assert refused.json()[key] == value
            assert "环境变更" in refused.json()["message"]
            assert (
                await client.post("/operations/start", json={"targetId": str(sid)})
            ).json()["reason"] == "environment_change_pending"
            assert "环境变更" in await execute_notification_command(
                "start_queue", "分身队列"
            )
            batch = await DesktopSessionLifecycle.dispatch_queues(
                [qid], preview_only=False, main_session_queue_ids=set()
            )
            assert batch[0]["reason"] == "environment_change_pending"
            assert all(
                c.kwargs["type"] != protocol.DESKTOP_SESSION_LOGIN_NEEDED
                for c in send.await_args_list
            )
            assert (
                await client.get("/api/dispatch/runtime-snapshot")
            ).status_code == 200
            assert not (await plugin.prepare_plugin_installation_restart(install)).ready
            await plugin.resume_after_plugin_installation_restart(install)
            assert ChangeGate.active.owner_id == "update"
            assert (
                await client.post(control + "/abort", json={"ownerId": "other"})
            ).status_code == 409
            release.set()
            await created.wait()
            snap = (await client.get(control)).json()
            assert (snap["creatingCount"], snap["runningCount"], snap["isDrained"]) == (
                1,
                1,
                False,
            )
            (run,) = manager.task_handler.values()
            publish.set()
            uid = await creating
            await ending.wait()
            snap = ChangeGate.snapshot()
            assert (
                snap["runningCount"],
                snap["finishingCount"],
                snap["isDrained"],
            ) == (0, 1, False)
            assert manager.get_task_status(str(uid)).status == "success"
            task_status = await client.get(f"/api/dispatch/task/{uid}")
            assert task_status.json()["status"] == "success"
            tree = await client.post("/api/dispatch/get", json={"taskId": str(uid)})
            assert tree.json()["data"][str(uid)]["info"]["status"] == "success"
            finish.set()
            await run.accomplish.wait()
            assert ChangeGate.is_drained
            assert (
                await client.post(control + "/abort", json={"ownerId": "update"})
            ).status_code == 200
            assert await completed(manager, sid) != uid
            assert (await plugin.prepare_plugin_installation_restart(install)).ready
            assert (await plugin.prepare_plugin_installation_restart(install)).ready
            assert ChangeGate.active.owner_id == f"plugin:{installation_id}"
            await plugin.resume_after_plugin_installation_restart(install)
            assert not ChangeGate.active
    finally:
        release.set()
        publish.set()
        finish.set()
        send_patch.stop()
        manager.task_ended.disconnect(slow_ended, sender=manager)


@pytest.mark.asyncio
async def test_trigger_admission_preserves_cancel_duplicate_and_protected_cleanup(
    monkeypatch,
):
    dispatcher = ConfigManager()
    background = BackgroundTaskRegistry()
    dispatcher.initialize_triggers(background, max_running=3)
    monkeypatch.setattr(change_drain, "config_manager", dispatcher)
    monkeypatch.setattr(config_triggers, "config_manager", dispatcher)
    entry = CommandConfig.build()
    await entry.activate()
    monkeypatch.setattr(dispatcher, "trigger_target", lambda uid: entry)

    async def write(field, value):
        return await config_triggers.write_config_trigger(
            config_triggers.TriggerWriteIn(
                configUid=entry.uid, group="action", field=field, value=value
            ),
            guard=None,
        )

    try:
        fixed = (await write("fixed", True)).data
        await entry._started.wait()
        ChangeGate.begin("update", "wait")
        assert (
            ChangeGate.snapshot()["activeTriggerCount"] == 1
            and not ChangeGate.is_drained
        )
        assert (await write("fixed", True)).data == fixed
        assert (await write("run", None)).code == 200
        assert (await write("run", False)).code == 200
        refused = await write("run", True)
        assert (refused.code, refused.reason) == (409, "environment_change_pending")
        waiter = asyncio.create_task(dispatcher.wait_active_triggers())
        ChangeGate.upgrade_to_stop("update")
        await core.TaskManager.stop("ALL")
        assert not waiter.done() and not ChangeGate.is_drained
        entry._release.set()
        await waiter
        assert (
            dispatcher.trigger_result(fixed).state == "succeeded"
            and ChangeGate.is_drained
        )
        ChangeGate.abort("update")
        running = (await write("run", True)).data
        ChangeGate.begin("update", "stop")
        await dispatcher.wait_active_triggers()
        await core.TaskManager.stop("ALL")
        assert dispatcher.trigger_result(running).state == "cancelled"
    finally:
        entry._release.set()
        await dispatcher.shutdown_triggers()


@pytest.mark.asyncio
async def test_stop_settles_every_run_before_reopening(scheduler, monkeypatch):
    manager, _, _, sid = scheduler
    monkeypatch.setattr(core, "TaskManager", manager)
    waiting, release = asyncio.Event(), asyncio.Event()

    async def slow_stop():
        waiting.set()
        await release.wait()

    bad = AsyncMock(side_effect=RuntimeError("stop failed"))
    slow = AsyncMock(side_effect=slow_stop)
    monkeypatch.setattr(
        manager,
        "_running",
        {uuid4(): SimpleNamespace(stop=bad), uuid4(): SimpleNamespace(stop=slow)},
    )
    first = ChangeGate.begin("same", "wait")
    assert ChangeGate.begin("same", "stop") is first
    with pytest.raises(ChangeConflict):
        ChangeGate.upgrade_to_stop("other")
    upgraded = ChangeGate.upgrade_to_stop("same")
    assert upgraded.policy == "stop"
    assert ChangeGate.upgrade_to_stop("same") is upgraded
    assert ChangeGate.begin("same", "wait") is upgraded
    worker = manager.begin_stop_all()
    ChangeGate.abort("same")
    await waiting.wait()
    with pytest.raises(RuntimeError, match="停止全部"):
        await manager.start(TaskMode.AUTO_PROXY, selection(sid))
    release.set()
    with pytest.raises(RuntimeError, match="stop failed"):
        await worker
    bad.assert_awaited_once()
    slow.assert_awaited_once()
    manager._running.clear()
    await completed(manager, sid)


@pytest.mark.asyncio
async def test_power_intent_and_abort_during_running_task(scheduler, monkeypatch):
    from datetime import datetime

    from tests.support.queue import make_queue
    from tests.support.scheduler import Builtin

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
    ChangeGate.begin("owner", "wait")
    assert power.signal == PowerSignal.NO_ACTION
    with pytest.raises(TaskAdmissionClosed):
        await power.set_signal(PowerSignal.SLEEP, overwrite=True)
    ChangeGate.abort("owner")
    new = await manager.start(TaskMode.AUTO_PROXY, selection(sid))
    second = manager.task_handler[new]
    ChangeGate.begin("again", "wait")
    release.set()
    await asyncio.gather(run.accomplish.wait(), second.accomplish.wait())
    assert new != uid and second.task_info.status == "success"
    assert ChangeGate.is_drained and power.power_task is None
    ChangeGate.abort("again")
    assert power.signal == PowerSignal.NO_ACTION and not await power.start_power_task()


@pytest.mark.asyncio
async def test_desktop_batch_keeps_first_admission_and_allows_preview(
    scheduler, monkeypatch
):
    from app.api import desktop_session
    from app.core.desktop_session import lifecycle

    manager, _, queues, _ = scheduler
    monkeypatch.setattr(core, "TaskManager", manager)
    first, second = [queues.add(QueueConfig) for _ in range(2)]
    await queues.commit()
    service = lifecycle._DesktopSessionLifecycle()
    monkeypatch.setattr(desktop_session, "DesktopSessionLifecycle", service)
    monkeypatch.setattr(desktop_session, "authenticated", lambda token: token == "test")
    monkeypatch.setattr(service, "_connected_target", lambda: object())
    start = manager.start

    async def start_and_seal(*args, **kwargs):
        uid = await start(*args, **kwargs)
        ChangeGate.begin("update", "wait")
        return uid

    monkeypatch.setattr(manager, "start", start_and_seal)
    app = FastAPI()
    app.include_router(desktop_session.router)
    body = {"queueIds": [str(first), str(second)], "mainSessionQueueIds": [str(first)]}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://localhost",
        headers={lifecycle.CONTROL_HEADER: "test"},
    ) as client:
        path = "/internal/desktop-session/queues"
        result = await client.post(path, json=body)
        assert result.status_code == 200
        accepted, rejected = result.json()["results"]
        assert accepted["taskId"] and manager.get_task(accepted["taskId"])
        assert (
            rejected["taskId"] == ""
            and rejected["reason"] == "environment_change_pending"
        )
        preview = await client.post(path, json={**body, "previewOnly": True})
        assert [item["code"] for item in preview.json()["results"]] == ["", ""]


@pytest.mark.asyncio
async def test_abort_during_real_stop_preserves_its_barrier(scheduler, monkeypatch):
    from tests.support.scheduler import Builtin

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
            single = asyncio.create_task(
                dispatch.stop_task(dispatch.DispatchIn(taskId=str(old)))
            )
            ChangeGate.abort("update")
            assert not ChangeGate.is_drained
            with pytest.raises(RuntimeError, match="停止全部"):
                await manager.start(TaskMode.AUTO_PROXY, selection(sid))
            release.set()
            await manager.stop("ALL")
            assert (await single).code == 200
            assert manager.get_task_status(str(old)).status == "cancelled"
            assert await completed(manager, sid) != old
    finally:
        release.set()
        manager.task_ended.disconnect(hold_finalizer, sender=manager)
