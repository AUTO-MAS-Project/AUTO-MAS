"""桌面分身的自启更改应限定在短窗口内，且可从异常退出恢复。"""

import os
import subprocess
import sys
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.utils.windows.desktop_session import startup_guard as guard


@pytest.fixture
def sandbox(monkeypatch):
    store = {}
    writes = []
    clock = [1_000_000_000_000]
    acquired = [False]

    @contextmanager
    def lock():
        if acquired[0]:
            yield False
            return
        acquired[0] = True
        try:
            yield True
        finally:
            acquired[0] = False

    def write(path, name, data):
        writes.append((path, name, data))
        if data is None:
            store.pop((path, name), None)
        else:
            store[(path, name)] = data

    monkeypatch.setattr(guard, "_user_lock", lock)
    monkeypatch.setattr(guard, "_read", lambda path, name: store.get((path, name)))
    monkeypatch.setattr(guard, "_write", write)
    monkeypatch.setattr(guard, "_primary_logon_age", lambda: 900)
    monkeypatch.setattr(guard, "_startup_entries", lambda: ["tool.lnk"])
    monkeypatch.setattr(guard.time, "monotonic_ns", lambda: clock[0])
    return store, writes, clock, acquired


def test_journal_failure_never_touches_startup(sandbox, monkeypatch):
    store, writes, _, acquired = sandbox
    monkeypatch.setattr(guard.StartupGuard, "_save", Mock(side_effect=OSError))
    guard.StartupGuard(Mock()).begin_if_fresh(None, None)
    assert not store and not writes and not acquired[0]


@pytest.mark.parametrize(
    ("approved", "existing", "age"),
    [(None, None, 179), (None, None, None), (4, 4, 900), (None, 4, 900)],
)
def test_skip_primary_logon_or_existing_session(
    sandbox, monkeypatch, approved, existing, age
):
    _, writes, _, acquired = sandbox
    monkeypatch.setattr(guard, "_primary_logon_age", lambda: age)
    guard.StartupGuard(Mock()).begin_if_fresh(approved, existing)
    assert not writes and not acquired[0]


@pytest.mark.parametrize(
    "stop", ["cancel", "logon_error", "disconnected", "fatal_error", "timeout"]
)
def test_exit_restores_immediately_and_retry_does_not_extend_window(sandbox, stop):
    store, writes, clock, acquired = sandbox
    switch = guard._POLICY, "DisableCurrentUserRun"
    enabled = guard._FOLDER, "tool.lnk"
    already_disabled = guard._CLICK, "DisableClickToDo"
    store[switch] = [guard._DWORD, 0]
    store[already_disabled] = [guard._DWORD, 1]
    host = guard.StartupGuard(Mock())
    host.begin_if_fresh(None, None)
    assert writes[0][:2] == (guard._JOURNAL, "Recovery")
    assert store[switch] == [guard._DWORD, 1] and acquired[0]
    assert not any(write[:2] == already_disabled for write in writes)
    user_change = [guard._BINARY, "020000001100000000000000"]
    store[enabled] = user_change
    initial_deadline = host.deadline

    if stop == "cancel":
        host.restore()
    elif stop == "logon_error":
        host.viewer_event("rdp_event", name="logon_error", native_codes=(0,))
    elif stop == "timeout":
        clock[0] = initial_deadline
        host.tick()
    else:
        host.viewer_event(
            "state", stop
        ) if stop == "disconnected" else host.viewer_event(stop)
    assert not acquired[0] and host.deadline is None
    assert store[switch] == [guard._DWORD, 0]
    assert store[enabled] == user_change
    assert (guard._JOURNAL, "Recovery") not in store


def test_crash_recovery_does_not_race_active_host_and_is_idempotent(sandbox):
    store, writes, _, acquired = sandbox
    host = guard.StartupGuard(Mock())
    recovery = guard.StartupGuard(Mock())
    switch = guard._POLICY, "DisableCurrentUserRun"
    host.begin_if_fresh(None, None)
    recovery.recover_after_crash()
    assert store[switch] == [guard._DWORD, 1]
    # Simulate the OS releasing the lock when the Host is killed; registry remains.
    acquired[0] = False
    recovery.recover_after_crash()
    assert switch not in store
    writes.clear()
    recovery.recover_after_crash()
    assert not writes


@pytest.mark.skipif(os.name != "nt", reason="需要 Windows SID 命名互斥体")
def test_named_mutex_serializes_processes():
    code = (
        "from app.utils.windows.desktop_session.startup_guard import _user_lock\n"
        "with _user_lock() as acquired:\n"
        "    print(acquired)"
    )
    with guard._user_lock() as acquired:
        assert acquired
        process = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            check=True,
            timeout=15,
        )
        assert process.stdout.strip().splitlines()[-1] == "False"


def test_watchdog_restores_while_host_does_not_tick(sandbox, monkeypatch):
    store, _, _, acquired = sandbox
    monkeypatch.setattr(guard, "_GRACE", 1)
    host = guard.StartupGuardWatchdog(Mock())
    switch = guard._POLICY, "DisableCurrentUserRun"
    host.begin_if_fresh(None, lambda: None)
    assert store[switch] == [guard._DWORD, 1]
    assert host.done.wait(2)
    assert switch not in store and not acquired[0]


def test_actual_fatal_event_and_retry_budget(sandbox):
    store, _, clock, _ = sandbox
    host = guard.StartupGuardWatchdog(Mock())
    switch = guard._POLICY, "DisableCurrentUserRun"
    host.begin_if_fresh(None, lambda: None)
    original_deadline = host.deadline
    assert switch in store
    for event, codes in (("fatal_error", None), ("logon_error", (-1073741715,))):
        host.viewer_event("rdp_event", name=event, native_codes=codes)
        assert host.done.wait(1) and switch not in store
        assert (guard._JOURNAL, "Recovery") not in store
        clock[0] += 45 * 10**9
        host.begin_if_fresh(None, lambda: None)
        assert switch in store and host.deadline == original_deadline
    host.restore()
    clock[0] = original_deadline
    host.begin_if_fresh(None, lambda: None)
    assert host.done.wait(1) and switch not in store
    assert (guard._JOURNAL, "Recovery") not in store


def test_optional_probe_failure_does_not_start_watchdog(sandbox):
    _, writes, _, _ = sandbox
    host = guard.StartupGuardWatchdog(Mock())
    host.begin_if_fresh(None, Mock(side_effect=OSError))
    assert not writes and host.deadline is None and host.done.is_set()


def test_unrecognized_recovery_path_is_never_replayed(sandbox):
    store, writes, _, _ = sandbox
    path = r"Software\Other"
    store[path, "Unrelated"] = [guard._DWORD, 1]
    guard.StartupGuard._save([[path, "Unrelated", None, [guard._DWORD, 1]]])
    writes.clear()
    host = guard.StartupGuardWatchdog(Mock())
    host.begin_if_fresh(None, lambda: None)
    assert host.done.wait(1)
    assert not writes
    assert store[path, "Unrelated"] == [guard._DWORD, 1]
    assert (guard._JOURNAL, "Recovery") in store


def test_restore_failure_preserves_record_for_later_recovery(sandbox, monkeypatch):
    store, _, _, _ = sandbox
    switch = guard._POLICY, "DisableCurrentUserRun"
    host = guard.StartupGuardWatchdog(Mock())
    host.begin_if_fresh(None, lambda: None)
    previous = guard._write

    def blocked(path, name, data):
        if (path, name) == switch:
            raise PermissionError
        previous(path, name, data)

    monkeypatch.setattr(guard, "_write", blocked)
    host.restore()
    assert host.done.wait(1)
    assert store[switch] == [guard._DWORD, 1]
    assert "DisableCurrentUserRun" in store[guard._JOURNAL, "Recovery"][1]
    monkeypatch.setattr(guard, "_write", previous)
    guard.StartupGuard(Mock()).recover_after_crash()
    assert switch not in store


def test_mutex_native_calls_use_parent_session_namespace(monkeypatch):
    handle = Mock()
    create = Mock(return_value=handle)
    wait = Mock(side_effect=[0, 258])
    release = Mock()
    monkeypatch.setitem(
        sys.modules,
        "win32event",
        SimpleNamespace(
            CreateMutex=create, WaitForSingleObject=wait, ReleaseMutex=release
        ),
    )
    monkeypatch.setitem(
        sys.modules,
        "app.utils.windows.desktop_session.credentials",
        SimpleNamespace(current_identity=lambda: ("user", "S-1-test")),
    )
    with guard._user_lock() as acquired:
        assert acquired
    with guard._user_lock() as acquired:
        assert not acquired
    assert all(
        call.args == (None, False, r"Local\AUTO-MAS.StartupGuard.S-1-test")
        for call in create.call_args_list
    )
    release.assert_called_once_with(handle)
    assert handle.Close.call_count == 2


def test_exit_wait_for_replay_is_bounded(monkeypatch):
    host = guard.StartupGuardWatchdog(Mock())
    host.done = Mock()
    host.done.is_set.return_value = False
    host.done.wait.return_value = False
    host.restore(timeout=2.5)
    assert host.stop.is_set()
    host.done.wait.assert_called_once_with(2.5)
    host.log.assert_called_once_with(
        "startup_guard", level="warning", reason="restore_pending_at_exit"
    )


def test_journal_delete_is_flushed(monkeypatch):
    from contextlib import nullcontext

    handle = object()
    calls = []
    opened_access = []
    monkeypatch.setitem(
        sys.modules,
        "winreg",
        SimpleNamespace(
            HKEY_CURRENT_USER=object(),
            KEY_SET_VALUE=2,
            KEY_QUERY_VALUE=1,
            OpenKey=lambda _root, _path, _res, access: (
                opened_access.append(access) or nullcontext(handle)
            ),
            DeleteValue=lambda key, name: calls.append(("delete", key, name)),
            FlushKey=lambda key: calls.append(("flush", key)),
        ),
    )
    guard._write(guard._JOURNAL, "Recovery", None)
    assert opened_access == [3]
    assert calls == [("delete", handle, "Recovery"), ("flush", handle)]


@pytest.mark.parametrize("code", [-2, 2, 3])
def test_non_fatal_logon_error_codes_keep_suppression_active(sandbox, code):
    store, _, _, acquired = sandbox
    switch = guard._POLICY, "DisableCurrentUserRun"
    host = guard.StartupGuardWatchdog(Mock())
    host.begin_if_fresh(None, lambda: None)
    assert store[switch] == [guard._DWORD, 1] and acquired[0]
    host.viewer_event("rdp_event", name="logon_error", native_codes=(code,))
    assert not host.done.is_set()
    assert store[switch] == [guard._DWORD, 1]
    host.restore()
    assert host.done.wait(1) and switch not in store


@pytest.mark.asyncio
async def test_recovery_monitor_restores_after_host_crash_without_backend_restart(
    sandbox,
):
    import asyncio

    store, _, _, acquired = sandbox
    switch = guard._POLICY, "DisableCurrentUserRun"
    host = guard.StartupGuard(Mock())
    host.begin_if_fresh(None, None)
    assert store[switch] == [guard._DWORD, 1] and acquired[0]

    monitor = asyncio.create_task(
        guard.run_startup_recovery_monitor(Mock(), interval=0.02)
    )
    try:
        # Host 仍持锁时，后台巡检不得提前还原。
        await asyncio.sleep(0.06)
        assert store[switch] == [guard._DWORD, 1]
        # 模拟 Host 崩溃、OS 释放互斥体但注册表残留。
        acquired[0] = False
        for _ in range(25):
            if switch not in store and (guard._JOURNAL, "Recovery") not in store:
                break
            await asyncio.sleep(0.02)
        assert switch not in store
        assert (guard._JOURNAL, "Recovery") not in store
    finally:
        monitor.cancel()
        with pytest.raises(asyncio.CancelledError):
            await monitor


@pytest.mark.skipif(os.name != "nt", reason="需要真实 Windows HKCU 注册表")
def test_journal_write_flush_and_delete_on_temporary_hkcu_key(monkeypatch):
    import uuid
    import winreg

    temp_journal = (
        rf"Software\AUTO-MAS\DesktopSession\StartupGuardTest-{uuid.uuid4().hex}"
    )
    monkeypatch.setattr(guard, "_JOURNAL", temp_journal)
    try:
        guard._write(temp_journal, "Recovery", [guard._SZ, '{"rows": []}'])
        assert guard._read(temp_journal, "Recovery") == [guard._SZ, '{"rows": []}']
        guard._write(temp_journal, "Recovery", None)
        assert guard._read(temp_journal, "Recovery") is None
    finally:
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, temp_journal)
        except FileNotFoundError:
            pass


def test_grace_skip_does_not_start_retry_budget(sandbox, monkeypatch):
    store, _, clock, _ = sandbox
    age = [179]
    monkeypatch.setattr(guard, "_primary_logon_age", lambda: age[0])
    host = guard.StartupGuardWatchdog(Mock())
    host.begin_if_fresh(None, lambda: None)
    assert host.done.wait(1) and host.deadline is None and not store
    clock[0] += 10**9
    age[0] = 180
    host.begin_if_fresh(None, lambda: None)
    assert host.deadline == clock[0] + 180 * 10**9
    host.restore()
    assert host.done.wait(1) and not store
