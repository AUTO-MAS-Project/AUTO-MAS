"""会话自动收尾、登录保护与 Windows 执行器资源归属。"""

import asyncio
import sys
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.execution_session import (
    ChildSessionProvider,
    ExecutionSessionManager,
    ExecutionSessionSpec,
)
from app.execution_session.errors import SessionUnavailable
from app.execution_session.types import (
    CloseResult,
    EnvironmentProbeResult,
    ReadySession,
)

child = ExecutionSessionSpec.resolve("child_session")
ready = ReadySession(child, 7, "test", 42)
windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows 会话")


@windows
@pytest.mark.parametrize("completion", ["event", "connected", "com_error", "timeout"])
def test_viewer_timer_closes_outside_wndproc_and_waits_for_activex(
    monkeypatch, completion
):
    import itertools
    import queue

    from comtypes import COMError

    from app.execution_session.child_session import viewer as module

    viewer = object.__new__(module.RdpViewer)
    viewer.preview, viewer.host, viewer.instance = 1, 2, 3
    viewer.thread_timer = 7
    viewer.closing = viewer._tick_due = viewer._disconnect_seen = False
    viewer.active_object = None
    viewer.event_queue = queue.SimpleQueue()
    reports, calls = [], []
    viewer.report = lambda event, **data: reports.append((event, data))
    inside = False
    done = False
    state = {"complete": False, "peek": 0}

    class Rdp:
        @property
        def Connected(self):
            if state["complete"] and completion == "com_error":
                raise COMError(-1, "disconnected", None)
            return int(not state["complete"] or completion in ("event", "timeout"))

        def Disconnect(self):
            assert not inside
            calls.append("disconnect")

    viewer.rdp = Rdp()

    def detach_events():
        assert state["complete"] or completion == "timeout"
        assert viewer.rdp is not None
        calls.append("events_disconnect")

    viewer.events = SimpleNamespace(disconnect=detach_events)

    def get_message(pointer, *args):
        pointer._obj.message = module.WM_TIMER
        pointer._obj.wParam = viewer.thread_timer
        return 1

    def peek_message(pointer, *args):
        state["peek"] += 1
        if state["peek"] == 1 or completion == "timeout":
            return 0
        pointer._obj.message = 123
        return 1

    def dispatch(pointer):
        nonlocal inside
        inside = True
        try:
            if pointer._obj.message == module.WM_TIMER:
                assert (
                    not pointer._obj.hWnd
                )  # real thread timer survives HWND destruction
                assert calls == []  # timer handler never invokes tick/close
            else:
                calls.append("disconnect_callback")
                state["complete"] = True
                if completion == "event":
                    module.RdpEvents(viewer).OnDisconnected(0)
                    assert viewer._disconnect_seen
        finally:
            inside = False
        return 0

    def destroy(hwnd):
        assert not inside
        assert viewer.rdp is viewer.events is viewer.active_object is None
        calls.append("destroy")
        return 1

    functions = {
        "GetMessageW": get_message,
        "PeekMessageW": peek_message,
        "DispatchMessageW": dispatch,
        "TranslateMessage": lambda *args: 1,
        "KillTimer": lambda *args: calls.append("kill_timer"),
        "DestroyWindow": destroy,
        "UnregisterClassW": lambda *args: calls.append("unregister"),
    }
    monkeypatch.setattr(
        module,
        "bind",
        lambda library, name, *args: functions.get(name, lambda *args: 0),
    )
    monkeypatch.setattr(module.time, "sleep", lambda delay: calls.append("sleep"))
    if completion == "timeout":
        monkeypatch.setattr(module.time, "monotonic", lambda: next(clock))
        clock = itertools.count()

    def tick():
        nonlocal done
        assert not inside
        viewer.close()
        done = True

    viewer.tick = tick
    viewer.pump_until(lambda: done)
    assert calls[:3] == ["kill_timer", "disconnect", "sleep"]
    assert calls[-3:] == ["events_disconnect", "destroy", "unregister"]
    assert calls.count("sleep") <= 5
    assert viewer.event_queue.empty()
    assert [data["step"] for event, data in reports if event == "viewer_step"] == [
        "close_start",
        "close_disconnect_start",
        "close_disconnect_returned",
        "close_wait_disconnected",
        "close_events_disconnect",
        "close_destroy_window",
        "close_done",
    ]
    assert not any(event == "state" for event, _ in reports)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [TimeoutError, SessionUnavailable, OSError])
@pytest.mark.parametrize("outcome", ["gone", "logoff", "remains", "disconnect"])
async def test_failed_close_command_stops_host_and_confirms_logoff(
    monkeypatch, failure, outcome
):
    from app.execution_session.child_session import preview, session_identity

    provider = ChildSessionProvider()
    provider.session = ready
    provider.unmanaged = AsyncMock(return_value=())
    provider._command = AsyncMock(side_effect=failure("host stuck"))
    monkeypatch.setattr(provider, "is_active", lambda: True)
    monkeypatch.setattr(preview, "stop_previews", AsyncMock())
    calls = []
    current = None if outcome == "gone" else 7

    async def shutdown():
        calls.append("shutdown")
        provider.session = None

    def read_login(session):
        assert calls[0] == "shutdown"
        calls.append("query")
        return (
            None if current is None else session_identity._Login(session, "test", 42, 4)
        )

    def read_session_info(session):
        assert calls[-1] == "logoff"
        calls.append("confirm")
        return None if current is None else (session, 42, 4)

    def logoff(session_id):
        nonlocal current
        assert session_id == 7 and calls[0] == "shutdown"
        calls.append("logoff")
        if outcome == "logoff":
            current = None

    provider._shutdown = AsyncMock(side_effect=shutdown)
    monkeypatch.setattr(session_identity, "_context", lambda: (1, current, "test"))
    monkeypatch.setattr(session_identity, "_read_login", read_login)
    monkeypatch.setattr(session_identity, "_logoff", logoff)
    monkeypatch.setattr(session_identity, "_read_session_info", read_session_info)
    monkeypatch.setattr(session_identity, "_LOGOFF_CONFIRM_SECONDS", 0)
    result = await provider.request_close(
        ready, mode="disconnect" if outcome == "disconnect" else "logoff"
    )
    provider._shutdown.assert_awaited_once()
    assert result == (
        CloseResult(False, "logoff_unconfirmed")
        if outcome == "remains"
        else CloseResult(True)
    )
    if outcome == "disconnect":
        assert calls == ["shutdown"]
    else:
        provider.unmanaged.assert_awaited_once()
        assert calls == ["shutdown", "query"] + (
            ["logoff", "confirm"] if outcome in ("logoff", "remains") else []
        )


def registered(adopted=False):
    provider = ChildSessionProvider()
    provider.ensure_ready = AsyncMock(return_value=replace(ready, adopted=adopted))
    provider.request_close = AsyncMock(return_value=CloseResult(True))
    provider.probe_environment = lambda: EnvironmentProbeResult(True)
    manager = ExecutionSessionManager(grace=0.01)
    manager.register(provider)
    return manager, provider


@pytest.mark.asyncio
async def test_no_logoff_while_admitted_queue_has_more_desktop_work():
    manager, provider = registered()
    release_queue = manager.reserve_work([child, child])
    first = await manager.acquire_session_lease(child)
    first.release()
    await manager.settle_idle()
    provider.request_close.assert_not_awaited()
    second = await manager.acquire_session_lease(child)
    assert first.generation == second.generation
    await asyncio.sleep(0.03)
    provider.request_close.assert_not_awaited()
    async with await manager.acquire_session_lease(child, preview=True):
        manager.preview(child, True)
    second.release()
    assert not manager.in_use(child)
    await manager.settle_idle()
    provider.request_close.assert_not_awaited()
    release_queue()
    await manager.settle_idle()
    provider.request_close.assert_awaited_once_with(ready, mode="logoff", force=True)


@pytest.mark.asyncio
async def test_admitted_successor_can_claim_session_before_idle_close_starts():
    manager, provider = registered()
    first = await manager.acquire_session_lease(child)
    first.release()
    # 已排定收尾但平台尚未行动，新一轮可继续复用同一登录。
    release_next = manager.reserve_work([child])
    second = await manager.acquire_session_lease(child)
    assert second.generation == first.generation
    provider.request_close.assert_not_awaited()
    second.release()
    release_next()
    await manager.settle_idle()
    provider.request_close.assert_awaited_once_with(ready, mode="logoff", force=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("manual", [False, True])
async def test_cancelled_reuse_does_not_close_existing_session_or_queued_work(manual):
    manager, provider = registered()
    view = await manager.acquire_session_lease(child, preview=True, for_task=not manual)
    manager.preview(child, True)
    view.release()
    manager.preview(child, False)
    release_queued_work = manager.reserve_work([child])

    waiting = asyncio.create_task(manager.acquire_session_lease(child))
    await asyncio.sleep(0)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    await manager.settle_idle()
    provider.request_close.assert_not_awaited()

    task = await manager.acquire_session_lease(child)
    assert task.generation == view.generation
    task.release()
    release_queued_work()
    await manager.settle_idle()
    if manual:
        provider.request_close.assert_not_awaited()
        await manager.shutdown()
        provider.request_close.assert_awaited_once_with(
            ready, mode="disconnect", force=True
        )
    else:
        provider.request_close.assert_awaited_once_with(
            ready, mode="logoff", force=True
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("manual", "adopted", "mode"),
    [(True, False, "disconnect"), (False, True, "disconnect")],
)
async def test_pinned_and_adopted_survive_idle(manual, adopted, mode):
    manager, provider = registered(adopted=adopted)
    async with await manager.acquire_session_lease(child, preview=manual):
        pass
    await manager.settle_idle()
    await asyncio.sleep(0.03)
    provider.request_close.assert_not_awaited()
    await manager.shutdown()
    provider.request_close.assert_awaited_once_with(
        replace(ready, adopted=adopted), mode=mode, force=True
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("manual", [False, True])
@pytest.mark.parametrize("adopted", [False, True])
async def test_shutdown_waits_for_ready_and_preserves_session_origin(manual, adopted):
    manager, provider = registered()
    started, stopping, complete = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def connect(target, *, cancel_event, control_mode):
        started.set()
        await cancel_event.wait()
        stopping.set()
        await complete.wait()
        return replace(ready, adopted=adopted)

    provider.ensure_ready = connect
    acquiring = asyncio.create_task(
        manager.acquire_session_lease(child, preview=manual)
    )
    async with asyncio.timeout(3):
        await started.wait()
        closing = asyncio.create_task(manager.shutdown())
        await stopping.wait()
        from app.execution_session.errors import SessionConflict

        with pytest.raises(SessionConflict):
            await manager.acquire_session_lease(child)
        complete.set()
        lease = await acquiring
        lease.release()
        await closing
    provider.request_close.assert_awaited_once_with(
        replace(ready, adopted=adopted),
        mode="disconnect" if manual or adopted else "logoff",
        force=True,
    )
    assert not manager.active


@pytest.mark.asyncio
async def test_explicit_logoff_and_command_isolation(monkeypatch):
    from unittest.mock import Mock

    from app.execution_session.child_session import provider as provider_module

    provider = ChildSessionProvider()
    provider.session = replace(ready, adopted=True)
    provider.adopted = True
    sent = []

    async def send(action, **options):
        sent.append((action, options))
        # 历史超时命令的 command_error 必须被丢弃，不能污染后续命令。
        provider._dispatch_event(
            dict(event="command_error", code="command_failed", requestId="expired")
        )
        await asyncio.sleep(0)
        provider._dispatch_event(
            dict(
                event="state" if action == "close" else "view_ok",
                state="idle",
                requestId=options["requestId"],
            )
        )

    monkeypatch.setattr(provider, "send", send)
    monkeypatch.setattr(provider, "is_active", lambda: True)
    logoff = Mock(return_value=CloseResult(True))
    monkeypatch.setattr(provider_module, "logoff_ready_session", logoff)
    _, _, result = await asyncio.gather(
        provider.preview_command("attach"),
        provider.preview_command("detach"),
        provider.request_close(provider.session, mode="logoff", force=True),
    )
    assert result.closed
    assert [a for a, _ in sent] == ["attach", "detach", "close"]
    assert "logoff" not in sent[-1][1]
    logoff.assert_called_once_with(replace(ready, adopted=True))
    assert provider.events.empty()


@pytest.mark.asyncio
async def test_logoff_failed_event_recovers_without_disconnected_invalidation(
    monkeypatch,
):
    from unittest.mock import Mock

    from app.execution_session.child_session import provider as provider_module

    provider = ChildSessionProvider()
    provider.session = ready
    lost = []
    monkeypatch.setattr(provider, "_lost", lambda: lost.append(True))

    async def send(action, **options):
        req_id = options["requestId"]
        provider._dispatch_event(
            dict(
                event="command_error",
                action="close",
                code="logoff_failed",
                requestId=req_id,
            )
        )
        provider._dispatch_event(
            dict(
                event="state",
                state="disconnected",
                code="logoff_failed",
                requestId=req_id,
            )
        )

    monkeypatch.setattr(provider, "send", send)
    monkeypatch.setattr(provider, "is_active", lambda: True)
    logoff = Mock(return_value=CloseResult(False, "logoff_unconfirmed"))
    monkeypatch.setattr(provider_module, "logoff_ready_session", logoff)
    result = await provider.request_close(ready, mode="logoff", force=True)
    assert result == CloseResult(False, "logoff_unconfirmed")
    assert not lost
    assert provider.session is None
    logoff.assert_called_once_with(ready)


@pytest.mark.asyncio
async def test_change_gate_waits_for_session_shutdown(monkeypatch):
    from app import execution_session
    from app.core import TaskManager, change_drain

    manager, provider = registered()
    monkeypatch.setattr(execution_session, "sessions", manager)
    gate = change_drain._ChangeGate()
    gate._active = change_drain.ActiveChange("test", "wait")
    monkeypatch.setattr(type(TaskManager), "idle", property(lambda self: True))
    async with await manager.acquire_session_lease(child, preview=True):
        pass
    assert not gate.is_drained
    await gate._draining_sessions
    assert gate.is_drained
    provider.request_close.assert_awaited_once()


@windows
@pytest.mark.asyncio
async def test_worker_cancelled_wait_retains_job_and_terminates_descendants(
    monkeypatch,
):
    monkeypatch.setattr(
        "app.execution_session.child_session.worker.PipeStream", lambda pipe: pipe
    )
    import psutil

    from app.execution_session.child_session.worker import Worker, supervised_workers

    exe = getattr(sys, "_base_executable", sys.executable)
    code = "import sys,subprocess,time;input();p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(20)']);print(p.pid,flush=True);time.sleep(20)"
    proc = await asyncio.create_subprocess_exec(exe, "-c", code, stdin=-1, stdout=-1)
    worker = None
    try:
        worker = Worker(ready, proc.pid, None)
        proc.stdin.write(b"start\n")
        await proc.stdin.drain()
        pid = int(await asyncio.wait_for(proc.stdout.readline(), 5))
        assert {pid, proc.pid} <= supervised_workers(ready.session_id)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(worker.wait(), 0.02)
        await worker.terminate()
        assert await asyncio.wait_for(worker.wait(), 5) == 1
        assert await worker.wait() == 1
        assert not supervised_workers(ready.session_id)
        for _ in range(100):
            if not psutil.pid_exists(pid):
                break
            await asyncio.sleep(0.02)
        assert not psutil.pid_exists(pid)
    finally:
        if worker is not None:
            await worker.terminate()
            await asyncio.wait_for(worker.wait(), 5)
        if proc.returncode is None:
            proc.kill()
        await proc.wait()


@windows
def test_inventory_excludes_login_and_supervised_processes(monkeypatch):
    from app.execution_session.child_session import inventory, worker

    rows = [
        (7, 11, "worker.exe", None),
        (7, 12, "tray.exe", None),
        (7, 13, r"C:\personal\Editor.EXE", None),
    ]
    monkeypatch.setattr(inventory.win32ts, "WTSEnumerateProcesses", lambda *_: rows)
    monkeypatch.setattr(inventory, "supervised_processes", lambda _: set())
    monkeypatch.setattr(worker, "supervised_workers", lambda _: {11})
    monkeypatch.setattr(inventory, "process_session", lambda pid: 7)
    monkeypatch.setattr(
        inventory.psutil, "Process", lambda pid: SimpleNamespace(create_time=lambda: 42)
    )
    assert inventory.unmanaged_processes(7, {12: 42, 13: 41}) == ("editor.exe",)


@windows
def test_guard_recovery_cas_and_login_grace(monkeypatch, tmp_path):
    from app.execution_session.child_session import startup_guard as g

    registry = {}

    def write(path, name, value, hive="user"):
        assert hive == "user"
        if value is None:
            registry.pop((path, name), None)
        else:
            registry[path, name] = value

    monkeypatch.setattr(g, "_write", write)
    monkeypatch.setattr(
        g, "_read", lambda path, name, hive="user": registry.get((path, name))
    )
    monkeypatch.setattr(g, "_legacy_identity", lambda: "S-1-5-21-fixture")
    monkeypatch.setattr(g, "_is_elevated", lambda: False)
    monkeypatch.setattr(g.shell, "SHGetFolderPath", lambda *_: str(tmp_path))
    monkeypatch.setattr(g, "login_time", g.time.time)
    log = []
    guard = g.StartupAppsLogonGuard(
        lambda event, **fields: log.append(fields["reason"])
    )
    guard.begin()
    assert not registry and log == ["primary_logon_grace"]
    monkeypatch.setattr(g, "login_time", lambda: 0)
    (tmp_path / "launch.lnk").touch()
    (tmp_path / "disabled.lnk").touch()
    (tmp_path / "desktop.ini").touch()
    disabled_value = [3, g.base64.b64encode(b"\x03" + b"\x00" * 11).decode()]
    registry[g._FOLDER, "disabled.lnk"] = disabled_value
    guard.begin()
    assert len(g.base64.b64decode(registry[g._FOLDER, "launch.lnk"][1])) == 12
    assert registry[g._FOLDER, "disabled.lnk"] == disabled_value
    assert (g._FOLDER, "desktop.ini") not in registry
    registry[g._CLICK, "DisableClickToDo"] = [4, 0]
    g.StartupAppsLogonGuard(lambda *a, **kw: None).restore_pending()
    assert registry == {
        (g._CLICK, "DisableClickToDo"): [4, 0],
        (g._FOLDER, "disabled.lnk"): disabled_value,
    }


@pytest.mark.asyncio
async def test_seal_stops_whole_mixed_queue_before_first_script(monkeypatch):
    from app.core.task_manager import _TaskManager
    from app.execution_session.errors import SessionConflict

    manager, _ = registered()
    task_manager = _TaskManager()

    def task(*targets):
        return SimpleNamespace(
            task_info=SimpleNamespace(
                current_index=-1,
                script_list=[
                    SimpleNamespace(info=SimpleNamespace(execution_session=target))
                    for target in targets
                ],
            )
        )

    main = ExecutionSessionSpec()
    task_manager._running.update({"mixed": task(main, child), "local": task(main)})
    stop = AsyncMock()
    monkeypatch.setattr(task_manager, "stop", stop)
    with manager.seal(child):
        await task_manager.stop_session(child)
        with pytest.raises(SessionConflict):
            await manager.acquire_session_lease(child)
    stop.assert_awaited_once_with("mixed")


@pytest.mark.asyncio
async def test_mas_logs_off_after_last_task_even_with_unmanaged_apps(monkeypatch):
    from unittest.mock import Mock

    from app.execution_session.child_session import provider as provider_module

    provider = ChildSessionProvider()
    provider.session = ready
    monkeypatch.setattr(
        provider, "probe_environment", lambda: EnvironmentProbeResult(True)
    )
    monkeypatch.setattr(provider, "ensure_ready", AsyncMock(return_value=ready))
    monkeypatch.setattr(provider, "unmanaged", AsyncMock(return_value=("editor.exe",)))
    monkeypatch.setattr(provider, "is_active", lambda: True)
    close = AsyncMock(return_value={"state": "idle"})
    monkeypatch.setattr(provider, "_command", close)
    monkeypatch.setattr(provider, "_shutdown", AsyncMock())
    logoff = Mock(return_value=CloseResult(True))
    monkeypatch.setattr(provider_module, "logoff_ready_session", logoff)
    manager = ExecutionSessionManager()
    manager.register(provider)

    async with await manager.acquire_session_lease(child):
        async with await manager.acquire_session_lease(child):
            assert manager.control_mode(child) == "mas"
        await manager.settle_idle()
        close.assert_not_awaited()

    await manager.settle_idle()
    close.assert_awaited_once_with("close", "state")
    logoff.assert_called_once_with(ready)
    provider.unmanaged.assert_not_awaited()
    assert not manager.active


@pytest.mark.asyncio
async def test_unmanaged_apps_prevent_non_forced_logoff(monkeypatch):
    provider = ChildSessionProvider()
    provider.session = ready
    monkeypatch.setattr(provider, "unmanaged", AsyncMock(return_value=("editor.exe",)))
    result = await provider.request_close(ready)
    assert result == CloseResult(False, "close_blocked", ("editor.exe",))
    assert provider.session is ready


@pytest.mark.asyncio
async def test_explicit_logoff_requires_force_for_unmanaged_apps(monkeypatch):
    from unittest.mock import Mock

    from app.execution_session.child_session import provider as provider_module

    provider = ChildSessionProvider()
    provider.session = ready
    manager = ExecutionSessionManager()
    manager.register(provider)
    monkeypatch.setattr(
        provider, "probe_environment", lambda: EnvironmentProbeResult(True)
    )
    monkeypatch.setattr(provider, "ensure_ready", AsyncMock(return_value=ready))
    monkeypatch.setattr(provider, "unmanaged", AsyncMock(return_value=("editor.exe",)))
    monkeypatch.setattr(provider, "is_active", lambda: True)
    close = AsyncMock(return_value={"state": "idle"})
    monkeypatch.setattr(provider, "_command", close)
    monkeypatch.setattr(provider, "_shutdown", AsyncMock())
    logoff = Mock(return_value=CloseResult(True))
    monkeypatch.setattr(provider_module, "logoff_ready_session", logoff)
    async with await manager.acquire_session_lease(child, preview=True):
        pass
    assert await manager.request_close(
        child, mode="logoff", force=False
    ) == CloseResult(False, "close_blocked", ("editor.exe",))
    close.assert_not_awaited()
    assert manager.active
    assert (await manager.request_close(child, mode="logoff", force=True)).closed
    close.assert_awaited_once_with("close", "state")
    logoff.assert_called_once_with(ready)
    assert not manager.active


@windows
def test_startup_guard_does_not_write_without_backup(monkeypatch, tmp_path):
    from app.execution_session.child_session import startup_guard as guard

    monkeypatch.setattr(guard, "login_time", lambda: 0)
    monkeypatch.setattr(guard.shell, "SHGetFolderPath", lambda *_: str(tmp_path))
    monkeypatch.setattr(guard, "_read", lambda *args: None)
    paths = []

    def denied(path, *args, **kwargs):
        paths.append(path)
        raise PermissionError

    monkeypatch.setattr(guard, "_write", denied)
    monkeypatch.setattr(guard, "_legacy_identity", lambda: "S-1-5-21-fixture")
    monkeypatch.setattr(guard, "_is_elevated", lambda: False)
    g = guard.StartupAppsLogonGuard(lambda *a, **kw: None)
    g.begin()
    assert paths == [guard._JOURNAL]


@windows
def test_startup_guard_recovers_legacy_sid_journals_safely(monkeypatch, tmp_path):
    import json

    from app.execution_session.child_session import startup_guard as g

    sid = "S-1-5-21-legacy"
    user_task = SimpleNamespace(Enabled=False)
    machine_task = SimpleNamespace(Enabled=False)
    tasks = {r"\UserApp": user_task, r"\MachineApp": machine_task}
    registry = {
        ("user", g._POLICY, "DisableCurrentUserRun"): [4, 1],
        ("user", g._CLICK, "DisableClickToDo"): [4, 0],  # 用户已自行改动，不能覆盖。
        ("machine", g._POLICY, "DisableLocalMachineRun"): [4, 1],
        ("user", g._JOURNAL, sid): [
            1,
            json.dumps(
                [
                    {
                        "hive": "user",
                        "path": g._POLICY,
                        "name": "DisableCurrentUserRun",
                        "previous": [4, 0],
                        "applied": [4, 1],
                    },
                    {
                        "hive": "user",
                        "path": g._CLICK,
                        "name": "DisableClickToDo",
                        "previous": None,
                        "applied": [4, 1],
                    },
                    # 模拟旧 HKCU 日志被篡改企图改写 HKLM：必须被拒绝。
                    {
                        "hive": "machine",
                        "path": g._POLICY,
                        "name": "DisableLocalMachineRun",
                        "previous": [4, 0],
                        "applied": [4, 1],
                    },
                    {"task": r"\UserApp", "previous": True, "applied": False},
                    {"task": r"\RemovedApp", "previous": True, "applied": False},
                ]
            ),
        ],
        ("machine", g._JOURNAL, sid): [
            1,
            json.dumps(
                [
                    {
                        "hive": "machine",
                        "path": g._POLICY,
                        "name": "DisableLocalMachineRun",
                        "previous": [4, 0],
                        "applied": [4, 1],
                    },
                    {"task": r"\MachineApp", "previous": True, "applied": False},
                ]
            ),
        ],
    }

    def write(path, name, value, hive="user"):
        if value is None:
            registry.pop((hive, path, name), None)
        else:
            registry[hive, path, name] = value

    monkeypatch.setattr(
        g, "_read", lambda path, name, hive="user": registry.get((hive, path, name))
    )
    monkeypatch.setattr(g, "_write", write)
    monkeypatch.setattr(g, "_legacy_identity", lambda: sid)
    monkeypatch.setattr(g, "_legacy_task", lambda path: tasks.get(path))
    monkeypatch.setattr(g.shell, "SHGetFolderPath", lambda *_: str(tmp_path))
    monkeypatch.setattr(g, "login_time", lambda: 0)

    # 非提权启动：旧 HKCU 合法项与计划任务恢复，篡改 HKLM 行被拒绝，旧 HKLM 日志原样保留并告警，
    # 且 begin() 不会把旧临时值当成原值写入新 Pending。
    warnings = []
    monkeypatch.setattr(g, "_is_elevated", lambda: False)
    guard = g.StartupAppsLogonGuard(
        lambda event, **fields: warnings.append(fields["reason"])
    )
    guard.begin()
    assert registry["user", g._POLICY, "DisableCurrentUserRun"] == [4, 0]
    assert registry["user", g._CLICK, "DisableClickToDo"] == [4, 0]
    assert user_task.Enabled is True
    assert registry["machine", g._POLICY, "DisableLocalMachineRun"] == [4, 1]
    assert machine_task.Enabled is False
    assert ("machine", g._JOURNAL, sid) in registry
    assert ("user", g._JOURNAL, g._JOURNAL_VALUE) not in registry
    assert "task_missing" in warnings
    assert "legacy_restore_incomplete" in warnings
    assert "legacy_machine_journal_requires_elevation" in warnings

    # 提权启动：旧 HKLM 日志中的注册表项和计划任务均恢复，旧 HKLM 日志被清理。
    warnings.clear()
    monkeypatch.setattr(g, "_is_elevated", lambda: True)
    guard = g.StartupAppsLogonGuard(
        lambda event, **fields: warnings.append(fields["reason"])
    )
    assert guard.restore_pending() is False  # 旧 HKCU 中被篡改的 HKLM 行仍保留告警。
    assert registry["machine", g._POLICY, "DisableLocalMachineRun"] == [4, 0]
    assert machine_task.Enabled is True
    assert ("machine", g._JOURNAL, sid) not in registry
    assert ("user", g._JOURNAL, sid) in registry


@windows
def test_attach_restores_owner_on_failure(monkeypatch):
    from unittest.mock import Mock

    from app.execution_session.child_session.viewer import RdpViewer

    viewer = object.__new__(RdpViewer)
    viewer.owner = viewer.owner_process = None
    monkeypatch.setattr(
        "app.execution_session.child_session.viewer._preview_owner", lambda _: Mock()
    )
    viewer.bounds = (1, 2, 3, 4)
    viewer.window_state = "hidden"
    viewer._embed = Mock()
    viewer._park = Mock()
    viewer.set_window_state = Mock(side_effect=OSError)
    with pytest.raises(OSError):
        viewer.attach(10, (0, 0, 5, 6))
    assert viewer.owner is None
    assert viewer.bounds == (1, 2, 3, 4)


@windows
@pytest.mark.parametrize(
    "rollback", ["ok", "refused", "wrong_parent", "old_owner_exited"]
)
def test_failed_reparent_restores_actual_hwnd_before_acknowledging_stale_detach(
    monkeypatch, rollback
):
    from unittest.mock import Mock

    from app.execution_session.child_session import host
    from app.execution_session.child_session import viewer as module

    viewer = object.__new__(module.RdpViewer)
    old, new = Mock(), Mock()
    viewer.owner, viewer.owner_process, viewer.attachment_id = 10, old, "A"
    viewer.bounds, viewer.window_state, viewer.embedded = (1, 2, 3, 4), "visible", True
    viewer.preview, viewer.iconic, viewer.show, viewer.report = (
        30,
        lambda _: False,
        Mock(),
        Mock(),
    )
    original_bounds = viewer.bounds
    parent = 10
    changes = []
    blocked = True

    def set_parent(hwnd, target):
        nonlocal parent
        assert hwnd == viewer.preview
        previous = parent
        changes.append(target)
        if target == 10 and blocked:
            if rollback in {"refused", "old_owner_exited"}:
                raise OSError("fixture rollback refused")
            if rollback == "wrong_parent":
                return previous  # simulate an unconfirmed result; the native parent remains B
        parent = target
        return previous

    def move(hwnd, _, *args):
        if parent == 20:
            raise OSError("fixture positioning B failed after SetParent(B)")
        assert parent == 10 and tuple(args[:4]) == original_bounds
        return True

    def native(_dll, name, *_signature):
        return {
            "SetParent": set_parent,
            "GetParent": lambda _: parent,
            "SetWindowLongW": lambda *_: 1,
            "IsWindow": lambda _: True,
        }[name]

    viewer.move = move
    viewer._park = lambda: viewer._embed(False)  # replace monitor geometry only
    monkeypatch.setattr(module, "bind", native)
    monkeypatch.setattr(module, "_preview_owner", lambda _: new)
    wait = Mock(return_value=258)
    monkeypatch.setattr(module.win32event, "WaitForSingleObject", wait)
    h = object.__new__(host.Host)
    h.viewer = viewer
    h.report = Mock()
    attach = {
        "action": "attach",
        "owner": 20,
        "bounds": [2, 3, 4, 5],
        "attachmentId": "B",
    }
    detach_b = {"action": "detach", "attachmentId": "B"}
    if rollback == "ok":
        with pytest.raises(OSError, match="positioning B"):
            h.command(attach)
    else:
        with pytest.raises(module.PreviewReparentUnconfirmed):
            h.command(attach)
        assert parent == 20
        with pytest.raises(module.PreviewReparentUnconfirmed):
            h.command(detach_b)
        h.report.assert_not_called()
        new.Close.assert_not_called()
        # A alone cannot authorize closing B's uncertain native transport.
        wait.side_effect = lambda process, _: 0 if process is old else 258
        assert not viewer.owner_exited()
        if rollback != "old_owner_exited":
            wait.side_effect = None
        blocked = False
    h.command(detach_b)
    h.report.assert_called_once_with("view_ok", applied=False)
    assert changes[:3] == [None, 20, 10]
    new.Close.assert_called_once()
    old.Close.assert_not_called()
    if rollback == "old_owner_exited":
        assert parent is None and viewer.owner_process is None
        assert viewer.window_state == "hidden" and viewer.attachment_id is None
        assert not viewer.owner_exited()  # parked task carrier stays alive
        return
    assert parent == 10
    assert (viewer.owner, viewer.bounds, viewer.window_state, viewer.attachment_id) == (
        10,
        original_bounds,
        "visible",
        "A",
    )
    wait.return_value = module.win32event.WAIT_OBJECT_0
    assert viewer.owner_exited()
    wait.assert_called_with(old, 0)


@windows
def test_host_abort_requires_a_verified_owned_login(monkeypatch):
    from unittest.mock import Mock

    from app.execution_session.child_session import host as host_mod

    monkeypatch.setattr(host_mod, "child_session", lambda: 9)
    logoff = Mock(return_value=CloseResult(True))
    monkeypatch.setattr(host_mod, "logoff_ready_session", logoff)

    def run_abort(adopt_session_id, owned_login=None):
        h = host_mod.Host.__new__(host_mod.Host)
        h.startup_guard = None
        h.session_id = None
        h.rdp_logon = None
        h._owned_login = owned_login
        h._unverified_login = False
        h.log = Mock()
        h.report = Mock()
        h.viewer = SimpleNamespace(
            adopt_session_id=adopt_session_id,
            login_complete=False,
            connect_started=True,
            close=Mock(),
        )
        h.command({"action": "abort", "logoff": True})

    with pytest.raises(SessionUnavailable, match="close_unverified"):
        run_abort(None)
    run_abort(9)
    logoff.assert_not_called()
    run_abort(None, ready)
    logoff.assert_called_once_with(ready)


@windows
def test_host_eof_releases_viewer_without_logging_off(monkeypatch):
    from unittest.mock import Mock

    from app.execution_session.child_session import host as host_mod

    instance = host_mod.Host.__new__(host_mod.Host)
    viewer = SimpleNamespace(close=Mock(), pump_until=Mock())
    instance.viewer = viewer
    instance.session_id = ready.session_id
    instance._owned_login = ready
    instance.dead = False
    instance.log = Mock()
    instance.report = Mock()
    instance.tick = lambda: instance.command({"action": "eof"})
    logoff = Mock()
    monkeypatch.setattr(host_mod, "logoff_ready_session", logoff)
    monkeypatch.setattr(host_mod, "threading", SimpleNamespace(Thread=Mock()))

    instance.run()

    viewer.close.assert_called_once()
    logoff.assert_not_called()
    assert instance.viewer is None and instance.session_id is None
    instance.report.assert_called_with("state", state="idle")


@windows
def test_inventory_checks_baseline_before_windows_shell_access(monkeypatch):
    from app.execution_session.child_session import inventory, worker

    rows = [(7, 12, "protected.exe", None), (7, 13, "notepad.exe", None)]
    monkeypatch.setattr(inventory.win32ts, "WTSEnumerateProcesses", lambda *_: rows)
    monkeypatch.setattr(inventory, "supervised_processes", lambda _: set())
    monkeypatch.setattr(worker, "supervised_workers", lambda _: set())
    monkeypatch.setattr(inventory, "process_session", lambda pid: 7)
    monkeypatch.setattr(
        inventory.psutil, "Process", lambda pid: SimpleNamespace(create_time=lambda: 99)
    )

    def shell_check(pid, name, token):
        if pid == 12:
            raise inventory.psutil.AccessDenied(pid)
        return False

    monkeypatch.setattr(inventory, "_windows_shell", shell_check)
    assert inventory.unmanaged_processes(7, {12: 99}) == ("notepad.exe",)
