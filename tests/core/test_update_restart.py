"""监督器关闭、启动放行和半轮定时恢复的可观察契约。"""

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
from app.core import ChangeGate, timer
from app.core.change_drain import ChangeConflict, TaskAdmissionClosed
from app.core.desktop_session import lifecycle as desktop_lifecycle
from app.core.lifecycle import _ShutdownCoordinator
from app.core.startup import StartupActivation
from app.core.ws import protocol
from app.models.task import TaskTriggerReason
from tests.support.queue import make_queue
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
    monkeypatch.setattr(config_manager, "_change_pending", False)


@pytest.fixture
def desktop_control_headers(monkeypatch):
    token = "test-desktop-control-token"
    monkeypatch.setattr(desktop_lifecycle, "_control_token", token)
    return {desktop_lifecycle.CONTROL_HEADER: token}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reason", "internal", "preserve_backend"),
    [
        ("restart", True, False),
        ("update_restart", True, False),
        ("update_restart", False, False),
        ("update_restart", False, True),
    ],
)
async def test_close_and_ws_preserve_strongest_reason(
    monkeypatch, desktop_control_headers, reason, internal, preserve_backend
):
    coordinator = _ShutdownCoordinator()
    monkeypatch.setattr(core, "ShutdownCoordinator", coordinator)
    monkeypatch.setattr(core_api, "ShutdownCoordinator", coordinator)
    monkeypatch.setattr(core_api, "should_preserve_backend", lambda: preserve_backend)
    monkeypatch.setattr(core.Publisher, "send", AsyncMock())
    server = SimpleNamespace(should_exit=False)
    monkeypatch.setattr(core.Config, "server", server)
    entered, release = asyncio.Event(), asyncio.Event()

    async def cleanup():
        entered.set()
        await release.wait()

    teardown = AsyncMock(side_effect=cleanup)
    coordinator.set_teardown(teardown)
    ChangeGate.begin("owner", "wait")
    app = FastAPI()
    app.include_router(core_api.router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 41000)),
        base_url="http://127.0.0.1:36164",
        headers=desktop_control_headers,
    ) as client:
        if internal:
            coordinator.request_exit(reason=reason)
        else:
            assert (
                await client.post("/api/core/close", json={"reason": reason})
            ).status_code == 200
        try:
            await asyncio.wait_for(entered.wait(), 2)
            assert (await client.post("/api/core/close")).status_code == 200
            assert (
                await client.post("/api/core/close", json={"reason": "normal"})
            ).status_code == 200
            assert (await core.Commands.execute("core.close"))["success"]
            assert (
                coordinator.exit_reason == ChangeGate.snapshot()["exitReason"] == reason
            )
            stopped = await client.post(
                "/api/core/change-drain/stop", json={"ownerId": "owner"}
            )
            assert stopped.status_code == 409
            assert stopped.json()["detail"]["reason"] == "exit_pending"
            with pytest.raises(ChangeConflict, match="开始退出"):
                ChangeGate.abort("owner")
            with pytest.raises(ChangeConflict, match="开始退出"):
                ChangeGate.begin("new", "stop")
            assert not server.should_exit
        finally:
            release.set()
            await asyncio.gather(coordinator.run_teardown(), coordinator._exit_task)
        teardown.assert_awaited_once()
        assert server.should_exit
        expected = [protocol.FRONTEND_RESTART_REQUESTED] if reason == "restart" else []
        assert [
            call.kwargs["type"] for call in core.Publisher.send.await_args_list
        ] == [*expected, protocol.BACKEND_SHUTDOWN_READY]


@pytest.mark.asyncio
@pytest.mark.parametrize("during_cleanup", ["unchanged", "upgrade", "other", "update"])
async def test_development_close_preserves_backend(monkeypatch, during_cleanup):
    coordinator = _ShutdownCoordinator()
    monkeypatch.setattr(core, "ShutdownCoordinator", coordinator)
    cleanup = AsyncMock()
    coordinator.set_teardown(cleanup)
    ChangeGate.begin("update", "wait")
    sealed = ChangeGate.active
    replacement = None

    async def stop_tasks(task_id):
        nonlocal replacement
        assert task_id == "ALL"
        assert ChangeGate.active is sealed
        with pytest.raises(TaskAdmissionClosed):
            ChangeGate.check_accepting()
        if during_cleanup == "upgrade":
            upgraded = ChangeGate.upgrade_to_stop("update")
            assert upgraded.lease_id == sealed.lease_id and upgraded.policy == "stop"
            await core.TaskManager.begin_stop_all()
        elif during_cleanup != "unchanged":
            ChangeGate.abort("update")
            replacement = ChangeGate.begin(during_cleanup, "wait")
            assert replacement.lease_id != sealed.lease_id
            with pytest.raises(ChangeConflict):
                ChangeGate.abort("update", lease_id=sealed.lease_id)

    stop = AsyncMock(side_effect=stop_tasks)
    monkeypatch.setattr(core.TaskManager, "stop_task", stop)
    monkeypatch.setattr(core.Power, "cancel_power_task", AsyncMock())
    send = AsyncMock()
    monkeypatch.setattr(core.Publisher, "send", send)
    server = SimpleNamespace(should_exit=False)
    monkeypatch.setattr(core.Config, "server", server)
    assert coordinator.request_close("normal", preserve_backend=True)
    await coordinator._exit_task
    assert coordinator.exit_reason is None and not server.should_exit
    stop.assert_awaited_once_with("ALL")
    cleanup.assert_not_awaited()
    send.assert_awaited_once_with(
        id=protocol.ID_MAIN, type=protocol.BACKEND_SHUTDOWN_READY
    )
    if replacement is None:
        assert ChangeGate.active is None and not config_manager._change_pending
        ChangeGate.check_accepting()
    else:
        assert ChangeGate.active is replacement and replacement is not sealed
        assert config_manager._change_pending
        with pytest.raises(TaskAdmissionClosed):
            ChangeGate.check_accepting()


@pytest.mark.asyncio
async def test_shutdown_reason_cannot_upgrade_after_exit_is_committed(monkeypatch):
    coordinator = _ShutdownCoordinator()
    coordinator.set_teardown(AsyncMock())
    server = SimpleNamespace(should_exit=False)
    monkeypatch.setattr(core.Config, "server", server)
    send = AsyncMock()
    monkeypatch.setattr(core.Publisher, "send", send)
    coordinator.request_close("normal", preserve_backend=False)
    await coordinator._exit_task
    assert server.should_exit
    coordinator.request_exit(reason="update_restart")
    assert coordinator.exit_reason == "normal"
    assert [call.kwargs["type"] for call in send.await_args_list] == [
        protocol.BACKEND_SHUTDOWN_READY,
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("upgrade", [None, "internal", "restart", "update_restart"])
async def test_close_sends_restart_notice_once_on_upgrade(
    monkeypatch, desktop_control_headers, upgrade
):
    coordinator = _ShutdownCoordinator()
    monkeypatch.setattr(core, "ShutdownCoordinator", coordinator)
    monkeypatch.setattr(core_api, "ShutdownCoordinator", coordinator)
    monkeypatch.setattr(core_api, "should_preserve_backend", lambda: False)
    server = SimpleNamespace(should_exit=False)
    monkeypatch.setattr(core.Config, "server", server)
    entered, release, notified = asyncio.Event(), asyncio.Event(), asyncio.Event()
    messages = []

    async def send(*, id, type, data=None):
        assert id == protocol.ID_MAIN
        messages.append(type)
        if type == protocol.FRONTEND_RESTART_REQUESTED:
            notified.set()

    async def cleanup():
        entered.set()
        await release.wait()

    teardown = AsyncMock(side_effect=cleanup)
    coordinator.set_teardown(teardown)
    monkeypatch.setattr(core.Publisher, "send", send)
    if upgrade == "update_restart":
        ChangeGate.begin("update", "wait")
    app = FastAPI()
    app.include_router(core_api.router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://localhost",
        headers=desktop_control_headers,
    ) as client:
        assert (await client.post("/api/core/close")).status_code == 200
        original_exit = coordinator._exit_task
        try:
            await asyncio.wait_for(entered.wait(), 2)
            assert messages == []
            if upgrade == "internal":
                coordinator.request_exit(restart=True)
            elif upgrade is not None:
                assert (
                    await client.post("/api/core/close", json={"reason": upgrade})
                ).status_code == 200
            if upgrade in ("internal", "restart"):
                await asyncio.wait_for(notified.wait(), 2)
                coordinator.request_exit(restart=True)
                with pytest.raises(ChangeConflict, match="已通知前端"):
                    coordinator.request_exit(reason="update_restart")
                assert coordinator.exit_reason == "restart"
            elif upgrade == "update_restart":
                assert coordinator.exit_reason == "update_restart"
            assert coordinator._exit_task is original_exit
        finally:
            release.set()
            await original_exit
    teardown.assert_awaited_once()
    expected = (
        [protocol.FRONTEND_RESTART_REQUESTED]
        if upgrade in ("internal", "restart")
        else []
    )
    assert messages == [*expected, protocol.BACKEND_SHUTDOWN_READY]
    assert server.should_exit


@pytest.mark.asyncio
async def test_update_restart_supersedes_unsent_restart_notice(monkeypatch):
    coordinator = _ShutdownCoordinator()
    teardown = AsyncMock()
    coordinator.set_teardown(teardown)
    send = AsyncMock()
    monkeypatch.setattr(core.Publisher, "send", send)
    monkeypatch.setattr(core.Config, "server", None)
    coordinator.request_exit(reason="restart")
    coordinator.request_exit(reason="update_restart")
    await coordinator._exit_task
    teardown.assert_awaited_once()
    send.assert_awaited_once_with(
        id=protocol.ID_MAIN, type=protocol.BACKEND_SHUTDOWN_READY
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("aborted", [False, True])
async def test_explicit_update_close_requires_active_seal(
    monkeypatch, desktop_control_headers, aborted
):
    coordinator = _ShutdownCoordinator()
    monkeypatch.setattr(core, "ShutdownCoordinator", coordinator)
    monkeypatch.setattr(core_api, "ShutdownCoordinator", coordinator)
    monkeypatch.setattr(core_api, "should_preserve_backend", lambda: False)
    send = AsyncMock()
    monkeypatch.setattr(core.Publisher, "send", send)
    monkeypatch.setattr(core.Config, "server", None)
    teardown = AsyncMock()
    coordinator.set_teardown(teardown)
    app = FastAPI()
    app.include_router(core_api.router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 41000)),
        base_url="http://127.0.0.1:36164",
        headers=desktop_control_headers,
    ) as client:
        if aborted:
            ChangeGate.begin("update", "wait")
            result = await client.post(
                "/api/core/change-drain/abort", json={"ownerId": "update"}
            )
            assert result.status_code == 200 and not result.json()["active"]
        denied = await client.post("/api/core/close", json={"reason": "update_restart"})
        if coordinator._exit_task is not None:
            await coordinator._exit_task
    assert denied.status_code == 409
    assert denied.json()["detail"] == {
        "reason": "change_not_sealed",
        "message": "尚未封口环境变更，无法执行更新退出。",
    }
    assert coordinator.exit_reason is None and coordinator._exit_task is None
    teardown.assert_not_awaited()
    send.assert_not_awaited()


@pytest.mark.asyncio
async def test_explicit_update_close_waits_for_change_to_drain(
    monkeypatch, desktop_control_headers
):
    coordinator = _ShutdownCoordinator()
    monkeypatch.setattr(core, "ShutdownCoordinator", coordinator)
    monkeypatch.setattr(core_api, "ShutdownCoordinator", coordinator)
    monkeypatch.setattr(core_api, "should_preserve_backend", lambda: False)
    monkeypatch.setattr(core.Publisher, "send", AsyncMock())
    teardown = AsyncMock()
    coordinator.set_teardown(teardown)
    clock = timer._MainTimer()
    monkeypatch.setattr(core, "MainTimer", clock)
    release = asyncio.Event()
    signing = asyncio.create_task(release.wait())
    clock.community_sign_task = signing
    ChangeGate.begin("update", "wait")
    app = FastAPI()
    app.include_router(core_api.router)
    body = {"reason": "update_restart"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://localhost",
        headers=desktop_control_headers,
    ) as client:
        try:
            denied = await client.post("/api/core/close", json=body)
            assert denied.status_code == 409
            assert denied.json()["detail"]["reason"] == "change_not_drained"
            assert coordinator.exit_reason is None
            assert not signing.done() and not signing.cancelling()
            teardown.assert_not_awaited()
        finally:
            release.set()
            await signing
            if coordinator._exit_task is not None:
                await coordinator._exit_task
        assert (await client.post("/api/core/close", json=body)).status_code == 200
        await coordinator._exit_task
    teardown.assert_awaited_once()
    assert coordinator.exit_reason == "update_restart"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reason,notice",
    [
        ("normal", protocol.FRONTEND_CLOSE_REQUESTED),
        ("restart", protocol.FRONTEND_RESTART_REQUESTED),
    ],
)
async def test_frontend_notice_commits_before_delivery(
    monkeypatch, desktop_control_headers, reason, notice
):
    coordinator = _ShutdownCoordinator()
    monkeypatch.setattr(core, "ShutdownCoordinator", coordinator)
    monkeypatch.setattr(core_api, "ShutdownCoordinator", coordinator)
    monkeypatch.setattr(core.Config, "server", None)
    coordinator.set_teardown(AsyncMock())
    ChangeGate.begin("update", "wait")
    sending, release = asyncio.Event(), asyncio.Event()

    async def send(*, id, type, data=None):
        if type == notice:
            sending.set()
            await release.wait()

    monkeypatch.setattr(core.Publisher, "send", send)
    app = FastAPI()
    app.include_router(core_api.router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://localhost",
        headers=desktop_control_headers,
    ) as client:
        coordinator.request_exit(reason=reason)
        try:
            await asyncio.wait_for(sending.wait(), 2)
            denied = await client.post(
                "/api/core/close", json={"reason": "update_restart"}
            )
            assert denied.status_code == 409
            assert denied.json()["detail"]["reason"] == "frontend_notice_committed"
            assert coordinator.exit_reason == reason
        finally:
            release.set()
            await coordinator._exit_task


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", [None, "normal", "restart"])
async def test_legacy_close_without_token(monkeypatch, desktop_control_headers, reason):
    coordinator = _ShutdownCoordinator()
    monkeypatch.setattr(core_api, "ShutdownCoordinator", coordinator)
    monkeypatch.setattr(core_api, "should_preserve_backend", lambda: False)
    monkeypatch.setattr(core.Publisher, "send", AsyncMock())
    monkeypatch.setattr(core.Config, "server", None)
    coordinator.set_teardown(AsyncMock())
    ChangeGate.begin("update", "wait")
    app = FastAPI()
    app.include_router(core_api.router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as client:
        assert (
            await client.post("/api/core/close", json={"reason": "update_restart"})
        ).status_code == 403
        assert coordinator.exit_reason is None
        reply = (
            await client.post("/api/core/close", json={"reason": reason})
            if reason is not None
            else await client.post("/api/core/close")
        )
        assert reply.status_code == 200
        await coordinator._exit_task
        assert coordinator.exit_reason == (reason or "normal")


@pytest.mark.parametrize(
    ("reason", "cursor", "error"),
    [
        (None, None, None),
        ("", None, None),
        ("restart", None, None),
        ("update_restart", "2026-12-05T18:25:05+08:00", None),
        ("unknown", None, "literal_error"),
        ("normal", "2026-12-05T18:25:05", "AUTO_MAS_TIMED_RESUME_FROM"),
    ],
)
def test_startup_environment(monkeypatch, reason, cursor, error):
    # main 导入时会接管 logging 并清理 uv 环境，仅在独立启动边界执行。
    monkeypatch.setenv("AUTO_MAS_SUPERVISED", "1")
    monkeypatch.setenv("AUTO_MAS_DEFER_BUSINESS_START", "1")
    if reason is not None:
        monkeypatch.setenv("AUTO_MAS_START_REASON", reason)
    if cursor is not None:
        monkeypatch.setenv("AUTO_MAS_TIMED_RESUME_FROM", cursor)
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import json
from main import prepare_startup_activation
from app.core import Startup
prepare_startup_activation()
cursor = Startup.timed_resume_from
print(json.dumps([Startup.status, Startup.start_reason, cursor.isoformat() if cursor else None]))
""",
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
async def test_update_restart_across_midnight_checks_only_due_slots_and_cycles(
    scheduler, monkeypatch
):
    _, _, queues, sid = scheduler
    now = datetime(2026, 12, 6, 0, 5).astimezone()
    startup = StartupActivation(deferred=False)
    cursor = now - timedelta(minutes=17)
    startup.prepare(
        deferred=True, start_reason="update_restart", timed_resume_from=cursor
    )
    monkeypatch.setattr(timer, "Startup", startup)
    monkeypatch.setattr(timer, "_local_now", lambda: now)
    # 左边界外、超宽限、精确十分钟、已受理、尚未受理。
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

    async def record(node, *, trigger, require_desktop):
        seen.append((node.uid, trigger))
        if trigger == TaskTriggerReason.CYCLE:
            queues[node.uid].Cycle.LastRunAt = now
            await queues[node.uid].commit()

    monkeypatch.setattr(timer.DesktopSessionLifecycle, "start_configured_task", record)
    clock = timer._MainTimer()
    monkeypatch.setattr(
        core.Config,
        "ToolsConfig",
        SimpleNamespace(GameSign=SimpleNamespace(Enabled=True, RunOnStartup=True)),
    )
    sign = Mock()
    monkeypatch.setattr(clock, "schedule_community_for_startup", sign)
    for name in ("second_task", "wakeup_task", "hour_task", "calendar_task"):
        monkeypatch.setattr(clock, name, AsyncMock())
    first = asyncio.create_task(clock._start_automatic_work())
    await asyncio.sleep(0)
    assert clock.second_timer is None and not seen
    startup.activate()
    startup.activate()
    await first
    await asyncio.gather(
        clock.second_timer, clock.wakeup_timer, clock.hour_timer, clock.calendar_timer
    )
    assert not clock.is_scheduled_wakeup()
    await clock.timed_start()
    assert seen == [(uid, TaskTriggerReason.TIMED) for uid in due_ids] + [
        (str(cycle_id), TaskTriggerReason.CYCLE)
    ]
    sign.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("scan_while_sealed", [True, False])
async def test_first_timer_scan_resumes_from_change_seal(
    scheduler, monkeypatch, scan_while_sealed
):
    _, _, queues, sid = scheduler
    now = datetime(2026, 12, 6, 8, 0, 45).astimezone()
    monkeypatch.setattr(timer, "_local_now", lambda: now)
    clock = timer._MainTimer()
    monkeypatch.setattr(core, "MainTimer", clock)
    slot = now.replace(minute=1, second=0)
    uid, _ = await make_queue(queues, sid, now=slot, timed=True, cycle=False)
    start = AsyncMock()
    monkeypatch.setattr(timer.DesktopSessionLifecycle, "start_configured_task", start)

    ChangeGate.begin("upgrade", "wait")
    resume_from = now.isoformat()
    assert ChangeGate.snapshot()["timedResumeFrom"] == resume_from
    now = now.replace(minute=3)
    if scan_while_sealed:
        await clock.timed_start()
        start.assert_not_awaited()
        assert ChangeGate.snapshot()["timedResumeFrom"] == resume_from
    ChangeGate.abort("upgrade")
    await clock.timed_start()
    await clock.timed_start()
    assert [
        (call.args[0].uid, call.kwargs["trigger"]) for call in start.await_args_list
    ] == [(str(uid), TaskTriggerReason.TIMED)]


@pytest.mark.asyncio
async def test_change_abort_resumes_unstarted_startup_sign(scheduler, monkeypatch):
    clock = timer._MainTimer()
    monkeypatch.setattr(core, "MainTimer", clock)
    monkeypatch.setattr(timer, "Startup", StartupActivation(deferred=False))
    monkeypatch.setattr(
        core.Config,
        "ToolsConfig",
        SimpleNamespace(GameSign=SimpleNamespace(Enabled=True, RunOnStartup=True)),
    )
    signing = asyncio.Event()

    async def sign(*, source):
        assert source == "startup"
        signing.set()

    for name in (
        "timed_start",
        "wakeup_task",
        "hour_task",
        "calendar_task",
        "schedule_calendar_notifications",
        "sync_scheduled_wakeup",
    ):
        monkeypatch.setattr(clock, name, AsyncMock())
    run_sign = AsyncMock(side_effect=sign)
    monkeypatch.setattr(clock, "try_community_for_task", run_sign)
    ChangeGate.begin("upgrade", "wait")
    try:
        await clock.start()
        await clock.startup_task
        run_sign.assert_not_awaited()
        ChangeGate.abort("upgrade")
        await asyncio.wait_for(signing.wait(), 3)
        run_sign.assert_awaited_once_with(source="startup")
    finally:
        await clock.stop()


@pytest.mark.asyncio
async def test_partial_scan_retries_only_unaccepted_slots_and_startups(
    scheduler, monkeypatch
):
    _, _, queues, sid = scheduler
    now = datetime(2026, 12, 6, 12, 5).astimezone()
    previous = now - timedelta(minutes=4)
    monkeypatch.setattr(timer, "_local_now", lambda: now)
    first, _ = await make_queue(
        queues, sid, now=now, startup="Always", timed=True, cycle=False
    )
    second, _ = await make_queue(
        queues, sid, now=now, startup="Always", timed=True, cycle=False
    )
    clock = timer._MainTimer()
    clock._last_timed_check = previous
    monkeypatch.setattr(core, "MainTimer", clock)
    seen = []

    async def accept(node, *, trigger, require_desktop):
        if node.uid == str(second) and not seen.count((node.uid, "blocked")):
            ChangeGate.begin("update", "wait")
            seen.append((node.uid, "blocked"))
            raise TaskAdmissionClosed()
        seen.append((node.uid, trigger.value))

    monkeypatch.setattr(timer.DesktopSessionLifecycle, "start_configured_task", accept)
    await clock.timed_start(startup=True)
    assert clock._last_timed_check == previous
    assert ChangeGate.snapshot()["timedResumeFrom"] == previous.isoformat()
    assert {uid for uid, _, _ in clock._timed_fired} == {str(first)}
    await clock.timed_start()
    ChangeGate.abort("update")
    now += timedelta(minutes=1)
    await clock.timed_start()
    assert clock._last_timed_check == now
    await clock.timed_start()
    assert seen == [
        (str(first), "startup"),
        (str(first), "timed"),
        (str(second), "blocked"),
        (str(second), "startup"),
        (str(second), "timed"),
    ]


@pytest.mark.asyncio
async def test_undelivered_timed_login_survives_next_minute(scheduler, monkeypatch):
    _, _, queues, sid = scheduler
    now = datetime(2026, 12, 6, 12, 5, 30).astimezone()
    monkeypatch.setattr(timer, "_local_now", lambda: now)
    _, queue = await make_queue(queues, sid, now=now, timed=True, cycle=False)
    queue.Info.ExecutionSession = "desktop"
    await queue.commit()
    clock = timer._MainTimer()
    clock._last_timed_check = now - timedelta(minutes=1)
    monkeypatch.setattr(
        timer.DesktopSessionLifecycle,
        "start_configured_task",
        AsyncMock(side_effect=desktop_lifecycle.DesktopSessionDisconnected("未连接")),
    )
    send = core.Publisher.send
    send.reset_mock()
    send.return_value = False
    await clock.timed_start()
    notice = send.await_args
    assert notice.kwargs["type"] == protocol.DESKTOP_SESSION_LOGIN_NEEDED
    now += timedelta(minutes=1)
    await clock.timed_start()
    send.reset_mock()
    send.return_value = True
    await clock.send_pending_desktop_login()
    assert send.await_args_list == [notice]
    await clock.timed_start()
    await clock.send_pending_desktop_login()
    assert send.await_args_list == [notice]


@pytest.mark.asyncio
@pytest.mark.parametrize("confirm", [False, True])
async def test_desktop_reconnect_during_change_resumes_only_valid_confirmed_queues(
    scheduler, monkeypatch, confirm
):
    from app.core.desktop_session.lifecycle import DesktopSessionDisconnected
    from app.core.ws import protocol
    from app.models.config import QueueConfig
    from app.models.schema import WSEnvelope

    _, _, queues, _ = scheduler
    first, second = [
        queues.add(
            QueueConfig,
            payload={"Info": {"StartUpMode": "Always", "ExecutionSession": "desktop"}},
        )
        for _ in range(2)
    ]
    await queues.commit()
    clock = timer._MainTimer()
    start = AsyncMock(side_effect=DesktopSessionDisconnected("未连接"))
    monkeypatch.setattr(timer.DesktopSessionLifecycle, "start_configured_task", start)
    await clock.timed_start(startup=True)
    notices = [
        c
        for c in core.Publisher.send.await_args_list
        if c.kwargs["type"] == protocol.DESKTOP_SESSION_LOGIN_NEEDED
    ]
    assert len(notices) == 1
    reply = WSEnvelope(
        id=protocol.ID_MAIN,
        type=protocol.DESKTOP_SESSION_LOGIN_FINISHED,
        data={**notices[0].kwargs["data"], "retryStartup": confirm},
    )
    ChangeGate.begin("update", "wait")
    core.Publisher.send.reset_mock()
    await clock.send_pending_desktop_login()
    core.Publisher.send.assert_not_awaited()
    clock.finish_desktop_login(reply)
    queues[second].Info.StartUpMode = "Never"
    await queues[second].commit()
    start.reset_mock()
    start.side_effect = None
    await clock.timed_start()
    start.assert_not_awaited()
    ChangeGate.abort("update")
    await clock.timed_start()
    await clock.timed_start()
    assert [c.args[0].uid for c in start.await_args_list] == (
        [str(first)] if confirm else []
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("wakeup", [False, True])
async def test_resume_mid_minute_keeps_exact_left_boundary_and_wakeup_contract(
    scheduler, monkeypatch, wakeup
):
    _, _, queues, sid = scheduler
    now = datetime(2026, 12, 6, 0, 3, 50).astimezone()
    monkeypatch.setattr(timer, "_local_now", lambda: now)
    startup = StartupActivation(deferred=False)
    startup.prepare(
        deferred=False,
        start_reason="update_restart",
        timed_resume_from=now - timedelta(seconds=15),
    )
    monkeypatch.setattr(timer, "Startup", startup)
    if wakeup:
        monkeypatch.setenv("AUTO_MAS_SCHEDULED_WAKEUP", "1")
    uid, _ = await make_queue(
        queues, sid, now=now, startup="Always", timed=True, cycle=False
    )
    accept = AsyncMock()
    monkeypatch.setattr(timer.DesktopSessionLifecycle, "start_configured_task", accept)
    clock = timer._MainTimer()
    for _ in range(2):
        await clock.timed_start()
    assert [c.args[0].uid for c in accept.await_args_list] == (
        [str(uid)] if wakeup else []
    )


@pytest.mark.asyncio
async def test_snapshot_handoff_resumes_missed_timed_slot_once_across_restart(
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
    old_seen = []

    async def old_accept(node, *, trigger, require_desktop):
        old_seen.append((node.uid, trigger))

    monkeypatch.setattr(
        timer.DesktopSessionLifecycle, "start_configured_task", old_accept
    )
    await old_timer.timed_start()
    assert not old_seen

    app = FastAPI()
    app.include_router(core_api.router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 41000)),
        base_url="http://127.0.0.1:36164",
        headers=desktop_control_headers,
    ) as client:
        res = await client.post(
            "/api/core/change-drain/begin",
            json={"ownerId": "upgrade-0802", "policy": "wait"},
        )
        assert res.status_code == 200
        current = t_0803
        await old_timer.timed_start()
        assert not old_seen
        resume_from = (await client.get("/api/core/change-drain")).json()[
            "timedResumeFrom"
        ]
        assert resume_from == t_0802.isoformat()

    # 模拟新进程携带旧快照交接游标以 update_restart 启动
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

    async def new_accept(node, *, trigger, require_desktop):
        new_seen.append((node.uid, trigger))

    monkeypatch.setattr(
        timer.DesktopSessionLifecycle, "start_configured_task", new_accept
    )
    new_timer = timer._MainTimer()
    monkeypatch.setattr(core, "MainTimer", new_timer)
    ChangeGate.begin("upgrade-0804", "wait")
    assert ChangeGate.snapshot()["timedResumeFrom"] == resume_from
    ChangeGate.abort("upgrade-0804")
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
