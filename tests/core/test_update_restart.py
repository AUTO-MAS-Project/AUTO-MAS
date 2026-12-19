"""退出原因、启动恢复与更新重启定时去重的可观察契约。"""

import asyncio
import json
import subprocess
import sys
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI

from app import core
from app.api import core as core_api
from app.config import config_manager
from app.core import ChangeGate, local_control_auth, timer
from app.core.change_drain import ChangeConflict, TaskAdmissionClosed
from app.core.lifecycle import _ShutdownCoordinator
from app.core.startup import StartupActivation
from app.core.ws import protocol
from app.execution_session import sessions
from app.models.task import TaskMode, TaskTriggerReason
from tests.support.queue import make_queue
from tests.support.scheduler import Builtin
from tests.support.scheduler import scheduler as scheduler


@pytest.fixture(autouse=True)
def environment(monkeypatch):
    monkeypatch.delenv("AUTO_MAS_BACKEND_REPO", raising=False)
    monkeypatch.setenv("AUTO_MAS_DEVELOPER_AUTOMATION", "1")
    for key in (
        "AUTO_MAS_SCHEDULED_WAKEUP",
        "AUTO_MAS_SYSTEM_RESUME",
        "AUTO_MAS_START_REASON",
        "AUTO_MAS_TIMED_RESUME_FROM",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(ChangeGate, "_active", None)
    monkeypatch.setattr(ChangeGate, "_quitting", False)
    monkeypatch.setattr(sessions, "_quitting", False)
    monkeypatch.setattr(config_manager, "_change_pending", False)


@pytest.fixture
def desktop_control_headers(monkeypatch):
    token = "test-desktop-control-token"
    monkeypatch.setattr(local_control_auth, "_control_token", token)
    return {local_control_auth.CONTROL_HEADER: token}


def _setup_coordinator(
    monkeypatch, *, preserve_backend=False, teardown=None, patch_publisher=True
):
    coordinator = _ShutdownCoordinator()
    monkeypatch.setattr(core, "ShutdownCoordinator", coordinator)
    monkeypatch.setattr(core_api, "ShutdownCoordinator", coordinator)
    monkeypatch.setattr(core_api, "should_preserve_backend", lambda: preserve_backend)
    if patch_publisher:
        send = AsyncMock()
        monkeypatch.setattr(core.Publisher, "send", send)
    else:
        send = core.Publisher.send
        send.reset_mock()
    server = SimpleNamespace(should_exit=False)
    monkeypatch.setattr(core.Config, "server", server)
    teardown = teardown or AsyncMock()
    coordinator.set_teardown(teardown)
    app = FastAPI()
    app.include_router(core_api.router)
    return coordinator, server, send, teardown, app


def _local_client(app, headers=None):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 41000)),
        base_url="http://127.0.0.1:36164",
        headers=headers,
    )


@pytest.mark.asyncio
async def test_exit_waits_for_accepted_session_operation_before_teardown(monkeypatch):
    entered, release = asyncio.Event(), asyncio.Event()
    coordinator, server, _, teardown, _ = _setup_coordinator(monkeypatch)
    quitting = asyncio.Event()
    begin_quit = ChangeGate.begin_quit

    def begin_observed_quit():
        begin_quit()
        quitting.set()

    monkeypatch.setattr(ChangeGate, "begin_quit", begin_observed_quit)

    async def operation():
        async with ChangeGate.session_operation():
            entered.set()
            await release.wait()

    task = asyncio.create_task(operation())
    await asyncio.wait_for(entered.wait(), 2)
    request = asyncio.create_task(coordinator.request_exit(reason="restart"))
    try:
        await asyncio.wait_for(quitting.wait(), 2)
        assert not request.done()
        teardown.assert_not_awaited()
        with pytest.raises(TaskAdmissionClosed):
            async with ChangeGate.session_operation():
                pass
        release.set()
        await task
        assert await asyncio.wait_for(request, 2)
        assert coordinator._exit_task is not None
        await asyncio.wait_for(coordinator._exit_task, 2)
    finally:
        release.set()
        await asyncio.gather(task, request, return_exceptions=True)
    teardown.assert_awaited_once()
    assert server.should_exit


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reason", "internal"),
    [
        ("normal", False),
        ("normal", True),
        ("restart", True),
        ("restart", False),
        ("update_restart", True),
        ("update_restart", False),
    ],
)
async def test_exit_reasons_notices_and_first_reason_lock(
    monkeypatch, desktop_control_headers, reason, internal
):
    entered, release = asyncio.Event(), asyncio.Event()

    async def cleanup():
        entered.set()
        await release.wait()

    coordinator, server, send, teardown, app = _setup_coordinator(
        monkeypatch, teardown=AsyncMock(side_effect=cleanup)
    )
    ChangeGate.begin("owner", "wait")
    async with _local_client(app, desktop_control_headers) as client:
        if internal:
            assert await coordinator.request_exit(reason=reason)
        else:
            assert (
                await client.post("/api/core/close", json={"reason": reason})
            ).status_code == 200
        try:
            await asyncio.wait_for(entered.wait(), 2)
            assert (await client.post("/api/core/close")).status_code == 200
            assert (await core.Commands.execute("core.close"))["success"]
            assert (
                coordinator.exit_reason == ChangeGate.snapshot()["exitReason"] == reason
            )
            assert (
                await client.post(
                    "/api/core/change-drain/stop", json={"ownerId": "owner"}
                )
            ).status_code == 409
            with pytest.raises(ChangeConflict, match="开始退出"):
                ChangeGate.abort("owner")
            if reason != "update_restart":
                conflict = await client.post(
                    "/api/core/close", json={"reason": "update_restart"}
                )
                assert conflict.status_code == 409
                assert conflict.json()["detail"]["reason"] == "exit_pending"
                assert coordinator.exit_reason == reason
        finally:
            release.set()
            await asyncio.gather(coordinator.run_teardown(), coordinator._exit_task)
    teardown.assert_awaited_once()
    assert server.should_exit
    expected = []
    if internal and reason != "update_restart":
        expected.append(
            protocol.FRONTEND_RESTART_REQUESTED
            if reason == "restart"
            else protocol.FRONTEND_CLOSE_REQUESTED
        )
    assert [c.kwargs["type"] for c in send.await_args_list] == [
        *expected,
        protocol.BACKEND_SHUTDOWN_READY,
    ]


@pytest.mark.asyncio
async def test_update_close_guards_and_legacy_compat(
    scheduler, monkeypatch, desktop_control_headers
):
    coordinator, _, send, teardown, app = _setup_coordinator(
        monkeypatch, patch_publisher=False
    )
    manager, _, _, sid = scheduler
    monkeypatch.setattr(core, "TaskManager", manager)
    release = asyncio.Event()

    async def wait_for_release(self):
        await release.wait()

    monkeypatch.setattr(Builtin, "main_task", wait_for_release)

    # 无令牌拒绝 restart / update_restart，但保留无参/normal 兼容
    async with _local_client(app) as anon:
        assert (
            await anon.post("/api/core/close", json={"reason": "restart"})
        ).status_code == 403
        assert (
            await anon.post("/api/core/close", json={"reason": "update_restart"})
        ).status_code == 403

    # 有令牌但未封口 -> change_not_sealed；已封口但未排空 -> change_not_drained；排空后 -> 200
    async with _local_client(app, desktop_control_headers) as client:
        denied = await client.post("/api/core/close", json={"reason": "update_restart"})
        assert denied.status_code == 409
        assert denied.json()["detail"]["reason"] == "change_not_sealed"

        uid = await manager.start(
            TaskMode.AUTO_PROXY, {0: {"uid": "-", "children": {0: {"uid": str(sid)}}}}
        )
        run = manager.task_handler[uid]
        ChangeGate.begin("update", "wait")
        try:
            busy = await client.post(
                "/api/core/close", json={"reason": "update_restart"}
            )
            assert busy.status_code == 409
            assert busy.json()["detail"]["reason"] == "change_not_drained"
            teardown.assert_not_awaited()
        finally:
            release.set()
            await asyncio.wait_for(run.accomplish.wait(), 4)
        send.reset_mock()
        assert (
            await client.post("/api/core/close", json={"reason": "update_restart"})
        ).status_code == 200
        await coordinator._exit_task
    teardown.assert_awaited_once()
    assert coordinator.exit_reason == "update_restart"
    send.assert_awaited_once_with(
        id=protocol.ID_MAIN, type=protocol.BACKEND_SHUTDOWN_READY
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("during_cleanup", ["unchanged", "upgrade", "replaced"])
async def test_development_close_preserves_backend_and_lease(
    monkeypatch, during_cleanup
):
    coordinator, server, send, teardown, _ = _setup_coordinator(
        monkeypatch, preserve_backend=True
    )
    ChangeGate.begin("update", "wait")
    sealed = ChangeGate.active
    replacement = None

    async def stop_tasks(task_id):
        nonlocal replacement
        assert task_id == "ALL" and ChangeGate.active is sealed
        if during_cleanup == "upgrade":
            assert ChangeGate.upgrade_to_stop("update").lease_id == sealed.lease_id
            await core.TaskManager.begin_stop_all()
        elif during_cleanup == "replaced":
            ChangeGate.abort("update")
            replacement = ChangeGate.begin("other", "wait")
            assert replacement.lease_id != sealed.lease_id

    monkeypatch.setattr(
        core.TaskManager, "stop_task", AsyncMock(side_effect=stop_tasks)
    )
    monkeypatch.setattr(core.Power, "cancel_power_task", AsyncMock())
    assert await coordinator.request_close("normal", preserve_backend=True)
    with pytest.raises(ChangeConflict, match="正在清理"):
        await coordinator.request_close("update_restart", preserve_backend=False)
    await coordinator._exit_task
    assert coordinator.exit_reason is None and not server.should_exit
    teardown.assert_not_awaited()
    send.assert_awaited_once_with(
        id=protocol.ID_MAIN, type=protocol.BACKEND_SHUTDOWN_READY
    )
    if replacement is None:
        assert ChangeGate.active is None and not config_manager._change_pending
    else:
        assert ChangeGate.active is replacement and config_manager._change_pending
        with pytest.raises(TaskAdmissionClosed):
            ChangeGate.check_accepting()


@pytest.mark.parametrize(
    ("reason", "cursor", "error"),
    [
        ("", None, None),
        ("restart", None, None),
        ("update_restart", "2026-12-05T18:25:05+08:00", None),
        ("unknown", None, "literal_error"),
        ("normal", "2026-12-05T18:25:05", "AUTO_MAS_TIMED_RESUME_FROM"),
    ],
)
def test_startup_environment(monkeypatch, reason, cursor, error):
    monkeypatch.setenv("AUTO_MAS_SUPERVISED", "1")
    monkeypatch.setenv("AUTO_MAS_DEFER_BUSINESS_START", "1")
    monkeypatch.setenv("AUTO_MAS_START_REASON", reason)
    if cursor is not None:
        monkeypatch.setenv("AUTO_MAS_TIMED_RESUME_FROM", cursor)
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import json\n"
            "from main import prepare_startup_activation\n"
            "from app.core import Startup\n"
            "prepare_startup_activation()\n"
            "c = Startup.timed_resume_from\n"
            "print(json.dumps([Startup.status, Startup.start_reason, c.isoformat() if c else None]))\n",
        ],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
    )
    if error:
        assert result.returncode != 0 and error in result.stderr
    else:
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout.splitlines()[-1]) == [
            "pending",
            reason or "normal",
            cursor,
        ]


@pytest.mark.asyncio
async def test_update_restart_skips_startup_and_dedups_due_slots(
    scheduler, monkeypatch
):
    _, _, queues, sid = scheduler
    now = datetime(2026, 12, 6, 0, 5).astimezone()
    startup = StartupActivation(deferred=False)
    startup.prepare(
        deferred=True,
        start_reason="update_restart",
        timed_resume_from=now - timedelta(minutes=17),
    )
    monkeypatch.setattr(timer, "Startup", startup)
    monkeypatch.setattr(timer, "_local_now", lambda: now)

    # 左边界外(18m)、超宽限(11m)、精确宽限(10m)、已受理(5m)、未受理(2m)
    due_ids = []
    for minutes, mode, accepted in [
        (18, "Always", False),
        (11, "Always", False),
        (10, "DailyFirst", False),
        (5, "Always", True),
        (2, "Always", False),
    ]:
        slot = now - timedelta(minutes=minutes)
        uid, queue = await make_queue(
            queues, sid, now=slot, startup=mode, timed=True, cycle=False
        )
        if accepted:
            queue.Data.LastTimedStart = slot
            await queue.commit()
        elif minutes in (10, 2):
            due_ids.append(str(uid))
    cycle_id, _ = await make_queue(queues, sid, now=now, startup="Always", cycle=True)

    seen = []

    async def record(mode, tasks, *, trigger):
        node = tasks[0]
        seen.append((node.uid, trigger))
        if trigger == TaskTriggerReason.CYCLE:
            queues[node.uid].Cycle.LastRunAt = now
            await queues[node.uid].commit()

    monkeypatch.setattr(core.TaskManager, "start", record)
    clock = timer._MainTimer()
    sign = Mock()
    monkeypatch.setattr(clock, "schedule_community_for_startup", sign)
    for name in ("second_task", "wakeup_task", "hour_task", "calendar_task"):
        monkeypatch.setattr(clock, name, AsyncMock())
    first = asyncio.create_task(clock._start_automatic_work())
    await asyncio.sleep(0)
    assert clock.second_timer is None and not seen
    startup.activate()
    await first
    await asyncio.gather(
        clock.second_timer, clock.wakeup_timer, clock.hour_timer, clock.calendar_timer
    )
    await clock.timed_start()
    assert seen == [(uid, TaskTriggerReason.TIMED) for uid in due_ids] + [
        (str(cycle_id), TaskTriggerReason.CYCLE)
    ]
    sign.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("wakeup", [False, True])
async def test_update_restart_keeps_exact_cursor_unless_explicit_wakeup(
    scheduler, monkeypatch, wakeup
):
    _, _, queues, sid = scheduler
    now = datetime(2026, 12, 6, 0, 3, 50).astimezone()
    cursor = now - timedelta(seconds=15)
    startup = StartupActivation(deferred=False)
    startup.prepare(
        deferred=False, start_reason="update_restart", timed_resume_from=cursor
    )
    monkeypatch.setattr(timer, "Startup", startup)
    monkeypatch.setattr(timer, "_local_now", lambda: now)
    if wakeup:
        monkeypatch.setenv("AUTO_MAS_SCHEDULED_WAKEUP", "1")
    uid, _ = await make_queue(queues, sid, now=now, timed=True, cycle=False)
    accept = AsyncMock()
    monkeypatch.setattr(core.TaskManager, "start", accept)
    clock = timer._MainTimer()
    if not wakeup:
        assert clock.timed_resume_from == cursor
    await clock.timed_start()
    await clock.timed_start()
    assert [call.args[1][0].uid for call in accept.await_args_list] == (
        [str(uid)] if wakeup else []
    )


@pytest.mark.asyncio
async def test_seal_during_first_and_partial_timer_scan(scheduler, monkeypatch):
    _, _, queues, sid = scheduler
    now = datetime(2026, 12, 6, 8, 0, 45).astimezone()
    monkeypatch.setattr(timer, "_local_now", lambda: now)
    clock = timer._MainTimer()
    monkeypatch.setattr(core, "MainTimer", clock)
    slot = now.replace(second=0)
    first, _ = await make_queue(
        queues, sid, now=slot, startup="Always", timed=True, cycle=False
    )
    second, _ = await make_queue(
        queues, sid, now=slot, startup="Always", timed=True, cycle=False
    )

    # 1. 首轮扫描前封口再撤销，不跳过当前分钟槽
    ChangeGate.begin("upgrade", "wait")
    expected_cursor = (slot - timedelta(microseconds=1)).isoformat()
    assert ChangeGate.snapshot()["timedResumeFrom"] == expected_cursor
    await clock.timed_start()
    ChangeGate.abort("upgrade")

    # 2. 半轮扫描时被封口：只保留未受理队列重试，不重复触发已受理队列
    seen = []

    async def accept(mode, tasks, *, trigger):
        node = tasks[0]
        if node.uid == str(second) and (node.uid, "blocked") not in seen:
            ChangeGate.begin("update", "wait")
            seen.append((node.uid, "blocked"))
            raise TaskAdmissionClosed()
        seen.append((node.uid, trigger.value))

    monkeypatch.setattr(core.TaskManager, "start", accept)
    await clock.timed_start(startup=True)
    assert ChangeGate.snapshot()["timedResumeFrom"] == expected_cursor
    ChangeGate.abort("update")
    now += timedelta(minutes=1)
    await clock.timed_start()
    await clock.timed_start()
    assert seen == [
        (str(first), "startup"),
        (str(first), "timed"),
        (str(second), "blocked"),
        (str(second), "startup"),
        (str(second), "timed"),
    ]


@pytest.mark.asyncio
async def test_snapshot_handoff_keeps_timed_admission(
    scheduler, monkeypatch, desktop_control_headers
):
    _, _, queues, sid = scheduler
    t_0802 = datetime(2026, 12, 6, 8, 2, 10).astimezone()
    t_0803 = datetime(2026, 12, 6, 8, 3, 0).astimezone()
    t_0804 = datetime(2026, 12, 6, 8, 4, 15).astimezone()
    current = t_0802
    monkeypatch.setattr(timer, "_local_now", lambda: current)

    uid, _ = await make_queue(
        queues, sid, now=t_0803, startup="Always", timed=True, cycle=False
    )
    old_timer = timer._MainTimer()
    monkeypatch.setattr(core, "MainTimer", old_timer)
    old_accept = AsyncMock()
    monkeypatch.setattr(core.TaskManager, "start", old_accept)
    await old_timer.timed_start()

    app = FastAPI()
    app.include_router(core_api.router)
    async with _local_client(app, desktop_control_headers) as client:
        assert (
            await client.post(
                "/api/core/change-drain/begin",
                json={"ownerId": "upgrade-0802", "policy": "wait"},
            )
        ).status_code == 200
        current = t_0803
        await old_timer.timed_start()
        old_accept.assert_not_awaited()
        resume_from = (await client.get("/api/core/change-drain")).json()[
            "timedResumeFrom"
        ]
        assert resume_from == t_0802.isoformat()

    # 新进程携带旧快照游标以 update_restart 启动，只补跑一次 08:03 定时槽
    ChangeGate.abort("upgrade-0802")
    current = t_0804
    monkeypatch.setenv("AUTO_MAS_START_REASON", "update_restart")
    monkeypatch.setenv("AUTO_MAS_TIMED_RESUME_FROM", resume_from)
    new_startup = StartupActivation(deferred=False)
    monkeypatch.setattr(core, "Startup", new_startup)
    monkeypatch.setattr(timer, "Startup", new_startup)
    import main as main_module

    main_module.prepare_startup_activation()
    new_seen = []

    async def new_accept(mode, tasks, *, trigger):
        node = tasks[0]
        new_seen.append((node.uid, trigger))

    monkeypatch.setattr(core.TaskManager, "start", new_accept)
    new_timer = timer._MainTimer()
    monkeypatch.setattr(core, "MainTimer", new_timer)
    for name in ("second_task", "wakeup_task", "hour_task", "calendar_task"):
        monkeypatch.setattr(new_timer, name, AsyncMock())
    await new_timer._start_automatic_work()
    await asyncio.gather(
        new_timer.second_timer,
        new_timer.wakeup_timer,
        new_timer.hour_timer,
        new_timer.calendar_timer,
    )
    await new_timer.timed_start()
    assert new_seen == [(str(uid), TaskTriggerReason.TIMED)]


@pytest.mark.asyncio
async def test_update_close_checks_same_lease_after_last_snapshot(
    scheduler, monkeypatch, desktop_control_headers
):
    coordinator, _, _, teardown, app = _setup_coordinator(monkeypatch)
    monkeypatch.setattr(core, "TaskManager", scheduler[0])
    owner = {"ownerId": "operation:upgrade"}
    begin = owner | {"policy": "wait", "instanceId": ChangeGate.instance_id}
    path = "/api/core/change-drain"
    async with _local_client(app, desktop_control_headers) as client:
        stale = await client.post(path + "/begin", json=begin | {"instanceId": "old"})
        assert stale.status_code == 409 and ChangeGate.active is None
        lease = (await client.post(path + "/begin", json=begin)).json()["leaseId"]
        assert (await client.post(path + "/abort", json=owner)).status_code == 200
        renewed = (await client.post(path + "/begin", json=begin)).json()["leaseId"]
        assert lease and renewed and lease != renewed
        stale = await client.post(path + "/abort", json=owner | {"leaseId": lease})
        assert stale.status_code == 409
        for token, expected in ((lease, 409), (renewed, 200)):
            reply = await client.post(
                "/api/core/close",
                headers={"X-Mas-Change-Lease": token},
                json={"reason": "update_restart"},
            )
            assert reply.status_code == expected
            if expected == 409:
                teardown.assert_not_awaited()
                assert coordinator.exit_reason is None
        await coordinator._exit_task
        teardown.assert_awaited_once()
        assert coordinator.exit_reason == "update_restart"


@pytest.mark.asyncio
@pytest.mark.parametrize("supervised", [False, True])
async def test_supervised_upgrade_starts_teardown_only_on_runtime_close(
    scheduler, monkeypatch, desktop_control_headers, supervised
):
    coordinator, server, send, teardown, app = _setup_coordinator(monkeypatch)
    monkeypatch.setattr(core, "TaskManager", scheduler[0])
    monkeypatch.setattr("app.core.lifecycle.is_supervised", lambda: supervised)
    close_sessions = AsyncMock()
    monkeypatch.setattr(sessions, "shutdown", close_sessions)
    async with _local_client(app, desktop_control_headers) as client:
        base = "/api/core/change-drain"
        owner = {"ownerId": "operation:test"}
        lease = (
            await client.post(base + "/begin", json=owner | {"policy": "wait"})
        ).json()["leaseId"]
        assert (
            await client.post(base + "/prepare-update-exit", json={"leaseId": "stale"})
        ).status_code == 409
        assert (
            await client.post(base + "/prepare-update-exit", json={"leaseId": lease})
        ).status_code == 200
        assert close_sessions.await_count == int(supervised)
        assert coordinator.exit_reason is None and not server.should_exit
        teardown.assert_not_awaited()
        denied = await client.post(
            base + "/abort",
            json=owner | {"leaseId": lease, "instanceId": ChangeGate.instance_id},
        )
        assert (
            denied.status_code == 409
            and denied.json()["detail"]["reason"] == "exit_pending"
        )
        assert (await client.post("/api/core/close")).status_code == 200
        await coordinator._exit_task
        teardown.assert_awaited_once()
        assert server.should_exit and coordinator.exit_reason == "update_restart"
