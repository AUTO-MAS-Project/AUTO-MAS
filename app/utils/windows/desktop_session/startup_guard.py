"""Recoverable, current-user-only shell startup controls for a fresh child login."""

from __future__ import annotations

import json
import re
import struct
import time
from contextlib import contextmanager
from pathlib import Path
from threading import Event, Thread

_GRACE = 180
_POLICY = r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer"
_CLICK = r"Software\Microsoft\Windows\Shell\ClickToDo"
_FOLDER = (
    r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\StartupFolder"
)
_JOURNAL = r"Software\AUTO-MAS\DesktopSession\StartupGuardBeta1"
_SWITCHES = {(_POLICY, "DisableCurrentUserRun"), (_CLICK, "DisableClickToDo")}
_FATAL_LOGON_ERRORS = frozenset(
    {
        0,
        1,
        -1,
        -1073741715,
        -1073741714,
        -1073741276,
        -1073741260,
    }
)
_DWORD = 4
_BINARY = 3
_SZ = 1


@contextmanager
def _user_lock():
    import win32event

    from .credentials import current_identity

    _, sid = current_identity()
    handle = win32event.CreateMutex(None, False, f"Local\\AUTO-MAS.StartupGuard.{sid}")
    acquired = False
    try:
        acquired = win32event.WaitForSingleObject(handle, 0) in (0, 0x80)
        yield acquired
    finally:
        try:
            if acquired:
                win32event.ReleaseMutex(handle)
        finally:
            handle.Close()


def _read(path, name):
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            value, kind = winreg.QueryValueEx(key, name)
    except FileNotFoundError:
        return None
    return [kind, value.hex() if kind == _BINARY else value]


def _write(path, name, data):
    import winreg

    # RegFlushKey 契约要求句柄具备 KEY_QUERY_VALUE 权限。
    access = (
        winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE
        if path == _JOURNAL
        else winreg.KEY_SET_VALUE
    )
    if data is None:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, access) as key:
                winreg.DeleteValue(key, name)
                if path == _JOURNAL:
                    winreg.FlushKey(key)
        except FileNotFoundError:
            pass
        return
    kind, value = data
    if kind == _BINARY:
        value = bytes.fromhex(value)
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, path, 0, access) as key:
        winreg.SetValueEx(key, name, 0, kind, value)
        if path == _JOURNAL:
            winreg.FlushKey(key)


def _primary_logon_age():
    import os

    import psutil

    from .native import process_session

    parent = process_session(os.getpid())
    seen = []
    for proc in psutil.process_iter(["name"]):
        try:
            if (
                proc.info["name"] or ""
            ).casefold() == "explorer.exe" and process_session(proc.pid) == parent:
                seen.append(proc.create_time())
        except (OSError, psutil.Error):
            continue
    return time.time() - min(seen) if seen else None


def _startup_entries():
    from win32com.shell import shell, shellcon

    path = Path(shell.SHGetFolderPath(0, shellcon.CSIDL_STARTUP, 0, 0))
    return [
        item.name
        for item in path.iterdir()
        if item.is_file() and item.name.casefold() != "desktop.ini"
    ]


def _valid_value(value, kind):
    if value is None:
        return True
    if not isinstance(value, list) or len(value) != 2 or value[0] != kind:
        return False
    payload = value[1]
    return (
        type(payload) is int and 0 <= payload <= 0xFFFFFFFF
        if kind == _DWORD
        else isinstance(payload, str)
        and re.fullmatch(r"[0-9a-f]{24}", payload) is not None
    )


def _valid_row(row):
    if not isinstance(row, list) or len(row) != 4:
        return False
    path, name, previous, applied = row
    if not isinstance(path, str) or not isinstance(name, str):
        return False
    if (path, name) in _SWITCHES:
        return applied == [_DWORD, 1] and previous in (None, [_DWORD, 0])
    return (
        path == _FOLDER
        and name not in ("", ".", "..")
        and not re.search(r"[\\/\x00]", name)
        and _valid_value(previous, _BINARY)
        and _valid_value(applied, _BINARY)
        and applied is not None
        and applied[1].startswith("03000000")
        and (previous is None or previous[1].startswith(("02000000", "06000000")))
    )


def _terminal_viewer_event(event, state, name, native_codes=None):
    if event == "fatal_error" or (event == "state" and state == "disconnected"):
        return True
    if event != "rdp_event":
        return False
    if name == "fatal_error":
        return True
    if name == "logon_error":
        return bool(native_codes) and native_codes[0] in _FATAL_LOGON_ERRORS
    return False


class StartupGuard:
    """Hold a SID-scoped process lock from journal creation through restoration."""

    def __init__(self, log):
        self.log = log
        self.lock = None
        self.deadline = None

    def _warn(self, reason):
        self.log("startup_guard", level="warning", reason=reason)

    def _load(self):
        raw = _read(_JOURNAL, "Recovery")
        if raw is None:
            return None
        if raw[0] != _SZ:
            raise ValueError("invalid journal")
        rows = json.loads(raw[1])["rows"]
        if not isinstance(rows, list) or not all(_valid_row(row) for row in rows):
            raise ValueError("invalid journal")
        return rows

    @staticmethod
    def _save(rows):
        value = [_SZ, json.dumps({"rows": rows})] if rows else None
        _write(_JOURNAL, "Recovery", value)

    def _restore_locked(self):
        try:
            rows = self._load()
            if rows is None:
                return True
            remaining = []
            for path, name, previous, applied in rows:
                try:
                    if _read(path, name) == applied:
                        _write(path, name, previous)
                except Exception:
                    remaining.append([path, name, previous, applied])
                    self._warn("restore_incomplete")
            self._save(remaining)
            return not remaining
        except Exception:
            self._warn("journal_recovery_failed")
            return False

    def begin_if_fresh(self, approved: int | None, existing: int | None):
        if approved is None and existing is None:
            self.begin()

    def viewer_event(
        self,
        event: str,
        state: str | None = None,
        name: str | None = None,
        *,
        native_codes=None,
    ):
        if _terminal_viewer_event(event, state, name, native_codes):
            self.restore()

    def begin(self, cancelled: Event | None = None, *, budget=None):
        if self.lock is not None:
            return
        manager = _user_lock()
        try:
            if not manager.__enter__():
                manager.__exit__(None, None, None)
                return
            self.lock = manager
            age = _primary_logon_age() if self._restore_locked() else None
            if age is None or age < _GRACE:
                self.restore()
                return
            disabled = [
                _BINARY,
                struct.pack("<IQ", 3, int((time.time() + 11644473600) * 10**7)).hex(),
            ]
            candidates = [(path, name, [_DWORD, 1]) for path, name in sorted(_SWITCHES)]
            candidates.extend((_FOLDER, name, disabled) for name in _startup_entries())
            rows = []
            for path, name, applied in candidates:
                row = [path, name, _read(path, name), applied]
                if _valid_row(row):
                    rows.append(row)
            # Never change startup controls until their complete recovery record is durable.
            if cancelled is not None and cancelled.is_set():
                self.restore()
                return
            if not rows:
                self.restore()
                return
            now = time.monotonic_ns()
            self.deadline = budget(now) if budget else now + _GRACE * 10**9
            if self.deadline <= now:
                self.restore()
                return
            self._save(rows)
            for path, name, previous, applied in rows:
                if time.monotonic_ns() >= self.deadline or (
                    cancelled is not None and cancelled.is_set()
                ):
                    self.restore()
                    break
                if _read(path, name) == previous:
                    _write(path, name, applied)
        except Exception:
            self._warn("suppression_failed")
            self.restore()

    def tick(self):
        if self.deadline is not None and time.monotonic_ns() >= self.deadline:
            self.restore()

    def restore(self):
        if self.lock is None:
            return
        manager, self.lock = self.lock, None
        self.deadline = None
        try:
            self._restore_locked()
        finally:
            try:
                manager.__exit__(None, None, None)
            except Exception:
                self._warn("lock_release_failed")

    def recover_after_crash(self):
        try:
            if _read(_JOURNAL, "Recovery") is None:
                return
            with _user_lock() as acquired:
                if acquired:
                    self._restore_locked()
        except Exception:
            self._warn("journal_recovery_failed")


class StartupGuardWatchdog:
    """Own the registry lock and expiry on a thread independent of RDP/COM."""

    def __init__(self, log):
        self.log = log
        self.stop = Event()
        self.ready = Event()
        self.done = Event()
        self.done.set()
        self.deadline: int | None = None

    def begin_if_fresh(self, approved: int | None, existing):
        if (
            approved is not None
            or not self.done.is_set()
            or (self.deadline is not None and self.deadline <= time.monotonic_ns())
        ):
            return
        try:
            if existing() is not None:
                return
        except Exception:
            self.log("startup_guard", level="warning", reason="session_probe_failed")
            return
        self.stop = Event()
        self.ready = Event()
        self.done = Event()
        thread = Thread(target=self._run, name="desktop-startup-rollback", daemon=True)
        try:
            thread.start()
        except Exception:
            self.done.set()
            self.log("startup_guard", level="warning", reason="watchdog_start_failed")
            return
        # Absence of the optional guard must not hold the RDP login indefinitely.
        if not self.ready.wait(2):
            self.stop.set()
            self.log("startup_guard", level="warning", reason="suppression_unavailable")

    def _budget(self, now: int) -> int:
        if self.deadline is None:
            self.deadline = now + _GRACE * 10**9
        return self.deadline

    def _run(self):
        guard = StartupGuard(self.log)
        try:
            guard.begin(self.stop, budget=self._budget)
            self.ready.set()
            if guard.deadline is not None:
                seconds = (guard.deadline - time.monotonic_ns()) / 10**9
                self.stop.wait(max(0, seconds))
        finally:
            self.ready.set()
            try:
                guard.restore()
            finally:
                self.done.set()

    def viewer_event(
        self,
        event: str,
        state: str | None = None,
        name: str | None = None,
        *,
        native_codes=None,
    ):
        if _terminal_viewer_event(event, state, name, native_codes):
            self.restore()

    def restore(self, *, timeout: float = 0.25):
        if not self.done.is_set():
            self.stop.set()
            # Bound the wait; a stalled registry keeps its recovery record.
            if not self.done.wait(timeout) and timeout >= 2:
                self.log(
                    "startup_guard", level="warning", reason="restore_pending_at_exit"
                )


def recover_startup(log):
    StartupGuard(
        lambda _event, **fields: log.warning("自启恢复：{}", fields["reason"])
    ).recover_after_crash()


async def run_startup_recovery_monitor(log, *, interval: float = 15.0) -> None:
    """在主后端生命周期内周期巡检，确保 Host 异常退出后及时恢复自启设置。"""
    import asyncio

    while True:
        await asyncio.sleep(interval)
        await asyncio.to_thread(recover_startup, log)
