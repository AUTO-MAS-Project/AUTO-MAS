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
from app.execution_session.types import (
    CloseResult,
    EnvironmentProbeResult,
    ReadySession,
)

child = ExecutionSessionSpec.resolve("child_session")
ready = ReadySession(child, 7, "test", 42)
windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows 会话")


def registered(policy="logoff", adopted=False):
    provider = ChildSessionProvider()
    provider.ensure_ready = AsyncMock(return_value=replace(ready, adopted=adopted))
    provider.request_close = AsyncMock(return_value=CloseResult(True))
    provider.probe_environment = lambda: EnvironmentProbeResult(True)
    manager = ExecutionSessionManager(grace=0.01, policy=lambda: policy)
    manager.register(provider)
    return manager, provider


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", ["logoff", "disconnect", "keep"])
async def test_idle_close_after_queue_reuse_and_preview_detach(policy):
    manager, provider = registered(policy)
    first = await manager.acquire_session_lease(child)
    first.release()
    second = await manager.acquire_session_lease(child)
    assert first.generation == second.generation
    await asyncio.sleep(0.03)
    provider.request_close.assert_not_awaited()
    async with await manager.acquire_session_lease(child, preview=True):
        manager.preview(child, True)
    second.release()
    await asyncio.sleep(0.03)
    provider.request_close.assert_not_awaited()
    assert not manager.in_use(child)
    manager.preview(child, False)
    await asyncio.sleep(0.04)
    if policy == "keep":
        provider.request_close.assert_not_awaited()
        await manager.shutdown()
    else:
        provider.request_close.assert_awaited_once_with(7, mode=policy, force=False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("manual", "adopted", "mode"),
    [(True, False, "logoff"), (False, True, "disconnect")],
)
async def test_pinned_and_adopted_survive_idle(manual, adopted, mode):
    manager, provider = registered(adopted=adopted)
    async with await manager.acquire_session_lease(child, preview=manual):
        pass
    await manager.settle_idle()
    await asyncio.sleep(0.03)
    provider.request_close.assert_not_awaited()
    await manager.shutdown()
    provider.request_close.assert_awaited_once_with(7, mode=mode, force=True)


@pytest.mark.asyncio
async def test_explicit_logoff_and_command_isolation(monkeypatch):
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
    await asyncio.gather(
        provider.preview_command("attach"),
        provider.preview_command("detach"),
        provider.request_close(7, mode="logoff", force=True),
    )
    assert [a for a, _ in sent] == ["attach", "detach", "close"]
    assert sent[-1][1]["logoff"] is True
    assert provider.events.empty()


@pytest.mark.asyncio
async def test_logoff_failed_event_does_not_invalidate_session(monkeypatch):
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
    result = await provider.request_close(7, mode="logoff", force=True)
    assert result == CloseResult(False, "logoff_failed")
    assert not lost
    assert provider.session is ready


@pytest.mark.asyncio
async def test_change_gate_waits_for_session_shutdown(monkeypatch):
    from app import execution_session
    from app.core import TaskManager, change_drain

    manager, provider = registered()
    monkeypatch.setattr(execution_session, "sessions", manager)
    gate = change_drain._ChangeGate()
    gate._active = change_drain.ActiveChange("test", "wait")
    monkeypatch.setattr(type(TaskManager), "idle", property(lambda self: True))
    monkeypatch.setattr(
        type(gate), "active_community_sign_count", property(lambda self: 0)
    )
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

    def write(hive, path, name, value):
        assert hive == "user"
        if value is None:
            registry.pop((path, name), None)
        else:
            registry[path, name] = value

    monkeypatch.setattr(g, "current_identity", lambda: ("fixture", "sid"))
    monkeypatch.setattr(g, "_write", write)
    monkeypatch.setattr(g, "_read", lambda hive, path, name: registry.get((path, name)))
    monkeypatch.setattr(g.shell, "SHGetFolderPath", lambda *_: str(tmp_path))
    monkeypatch.setattr(g, "login_time", g.time.time)
    log = []
    guard = g.StartupAppsLogonGuard(
        False, lambda event, **fields: log.append(fields["reason"])
    )
    guard.begin()
    assert not registry and log == ["primary_logon_grace"]
    monkeypatch.setattr(g, "login_time", lambda: 0)
    (tmp_path / "launch.lnk").touch()
    (tmp_path / "desktop.ini").touch()
    task = SimpleNamespace(Enabled=True)
    monkeypatch.setattr(g, "_tasks", lambda: {"fixture": task})
    guard.begin()
    assert not task.Enabled
    assert len(g.base64.b64decode(registry[g._FOLDER, "launch.lnk"][1])) == 12
    assert (g._FOLDER, "desktop.ini") not in registry
    registry[g._CLICK, "DisableClickToDo"] = [4, 0]
    g.StartupAppsLogonGuard(False, lambda *a, **kw: None).restore_pending()
    assert task.Enabled
    assert registry == {(g._CLICK, "DisableClickToDo"): [4, 0]}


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
async def test_unmanaged_apps_prevent_automatic_logoff(monkeypatch):
    provider = ChildSessionProvider()
    provider.session = ready
    monkeypatch.setattr(provider, "unmanaged", AsyncMock(return_value=("editor.exe",)))
    result = await provider.request_close(7)
    assert result == CloseResult(False, "close_blocked", ("editor.exe",))
    assert provider.session is ready


@windows
def test_startup_guard_does_not_write_without_backup(monkeypatch, tmp_path):
    from app.execution_session.child_session import startup_guard as guard

    monkeypatch.setattr(guard, "login_time", lambda: 0)
    monkeypatch.setattr(guard, "current_identity", lambda: ("fixture", "sid"))
    monkeypatch.setattr(guard.shell, "SHGetFolderPath", lambda *_: str(tmp_path))
    monkeypatch.setattr(guard, "_read", lambda *args: None)
    paths = []

    def denied(hive, path, *args):
        paths.append((hive, path))
        raise PermissionError

    monkeypatch.setattr(guard, "_write", denied)
    g = guard.StartupAppsLogonGuard(True, lambda *a, **kw: None)
    g.begin()
    assert set(paths) == {("machine", guard._JOURNAL)}


@windows
def test_attach_restores_owner_on_failure():
    from unittest.mock import Mock

    from app.execution_session.child_session.viewer import RdpViewer

    viewer = object.__new__(RdpViewer)
    viewer.owner = None
    viewer.bounds = (1, 2, 3, 4)
    viewer.window_state = "hidden"
    viewer.set_window_state = Mock(side_effect=OSError)
    with pytest.raises(OSError):
        viewer.attach(10, (0, 0, 5, 6))
    assert viewer.owner is None
    assert viewer.bounds == (1, 2, 3, 4)


@windows
def test_host_abort_logs_off_in_flight_owned_session_but_keeps_adopted(monkeypatch):
    from unittest.mock import Mock

    from app.execution_session.child_session import host as host_mod

    logged_off = []
    monkeypatch.setattr(host_mod, "child_session", lambda: 9)
    monkeypatch.setattr(host_mod, "logoff_child", lambda sid: logged_off.append(sid))

    def run_abort(adopt_session_id):
        h = host_mod.Host.__new__(host_mod.Host)
        h.startup_guard = None
        h.session_id = None
        h.rdp_logon = None
        h.log = Mock()
        h.report = Mock()
        h.viewer = SimpleNamespace(
            adopt_session_id=adopt_session_id,
            login_complete=False,
            connect_started=True,
            close=Mock(),
        )
        logged_off.clear()
        # 模拟注销成功后 child_session() 返回 None。
        calls = iter([9, 9, None])
        monkeypatch.setattr(host_mod, "child_session", lambda: next(calls, None))
        h.command({"action": "abort"})
        return list(logged_off)

    assert run_abort(None) == [9]
    assert run_abort(9) == []


@windows
def test_startup_guard_elevated_recovers_user_journal_safely_and_drops_missing_task(
    monkeypatch,
):
    import json

    from app.execution_session.child_session import startup_guard as g

    registry = {
        ("user", g._POLICY, "DisableCurrentUserRun"): [4, 1],
        ("machine", g._POLICY, "DisableLocalMachineRun"): [4, 1],
        ("user", g._JOURNAL, "sid"): [
            1,
            json.dumps(
                [
                    {
                        "hive": "user",
                        "path": g._POLICY,
                        "name": "DisableCurrentUserRun",
                        "previous": None,
                        "applied": [4, 1],
                    },
                    # 模拟非提权 HKCU 日志被篡改企图改写 HKLM：必须被拒绝。
                    {
                        "hive": "machine",
                        "path": g._POLICY,
                        "name": "DisableLocalMachineRun",
                        "previous": None,
                        "applied": [4, 1],
                    },
                    # 已卸载的计划任务不再无限阻塞恢复。
                    {"task": r"\RemovedApp", "previous": True, "applied": False},
                ]
            ),
        ],
    }

    def write(hive, path, name, value):
        if value is None:
            registry.pop((hive, path, name), None)
        else:
            registry[hive, path, name] = value

    monkeypatch.setattr(g, "current_identity", lambda: ("fixture", "sid"))
    monkeypatch.setattr(g, "_write", write)
    monkeypatch.setattr(
        g, "_read", lambda hive, path, name: registry.get((hive, path, name))
    )
    monkeypatch.setattr(g, "_tasks", lambda: {})
    warnings = []
    guard = g.StartupAppsLogonGuard(
        True, lambda event, **fields: warnings.append(fields["reason"])
    )
    assert guard.restore_pending() is False
    # 合法的 HKCU 项已恢复，被篡改的 HKLM 项未被写入，缺失任务已丢弃。
    assert ("user", g._POLICY, "DisableCurrentUserRun") not in registry
    assert registry["machine", g._POLICY, "DisableLocalMachineRun"] == [4, 1]
    assert "task_missing" in warnings
    assert "restore_incomplete" in warnings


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
