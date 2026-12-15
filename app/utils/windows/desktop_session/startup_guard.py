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
_DWORD = 4
_BINARY = 3
_SZ = 1


@contextmanager
def _user_lock():
    import win32event

    from .credentials import current_identity

    _, sid = current_identity()
    handle = win32event.CreateMutex(None, False, f"Global\\AUTO-MAS.StartupGuard.{sid}")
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

    if data is None:
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE
            ) as key:
                winreg.DeleteValue(key, name)
        except FileNotFoundError:
            pass
        return
    kind, value = data
    if kind == _BINARY:
        value = bytes.fromhex(value)
    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE
    ) as key:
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


def _terminal_viewer_event(event, state, name):
    return (
        event == "fatal_error"
        or (event == "state" and state == "disconnected")
        or (event == "rdp_event" and name in {"logon_error", "fatal_error"})
    )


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
            return [], 0
        if raw[0] != _SZ:
            raise ValueError("invalid journal")
        data = json.loads(raw[1])
        rows, deadline = data["rows"], data["deadline"]
        if (
            not isinstance(rows, list)
            or not all(_valid_row(row) for row in rows)
            or type(deadline) is not int
            or deadline < 0
        ):
            raise ValueError("invalid journal")
        return rows, deadline

    @staticmethod
    def _save(rows, deadline):
        value = [_SZ, json.dumps({"rows": rows, "deadline": deadline})]
        _write(
            _JOURNAL,
            "Recovery",
            value if rows or deadline > time.monotonic_ns() else None,
        )

    def _restore_locked(self):
        try:
            rows, deadline = self._load()
            remaining = []
            for path, name, previous, applied in rows:
                try:
                    if _read(path, name) == applied:
                        _write(path, name, previous)
                except Exception:
                    remaining.append([path, name, previous, applied])
                    self._warn("restore_incomplete")
            if rows or (deadline and deadline <= time.monotonic_ns()):
                self._save(remaining, deadline)
            return not remaining, deadline
        except Exception:
            self._warn("journal_recovery_failed")
            return False, 0

    def begin_if_fresh(self, approved: int | None, existing: int | None):
        if approved is None and existing is None:
            self.begin()

    def viewer_event(
        self, event: str, state: str | None = None, name: str | None = None
    ):
        if _terminal_viewer_event(event, state, name):
            self.restore()

    def begin(self, cancelled: Event | None = None):
        if self.lock is not None:
            return
        manager = _user_lock()
        try:
            if not manager.__enter__():
                manager.__exit__(None, None, None)
                return
            self.lock = manager
            ok, previous_deadline = self._restore_locked()
            now = time.monotonic_ns()
            age = _primary_logon_age() if ok else None
            if (
                not ok
                or age is None
                or age < _GRACE
                or 0 < previous_deadline - now <= _GRACE * 10**9
            ):
                self.restore()
                return
            self.deadline = now + _GRACE * 10**9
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
            self._save(rows, self.deadline)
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
        self.attempted = False

    def begin_if_fresh(self, approved: int | None, existing):
        if approved is not None or self.attempted:
            return
        try:
            if existing() is not None:
                return
        except Exception:
            self.log("startup_guard", level="warning", reason="session_probe_failed")
            return
        self.attempted = True
        thread = Thread(target=self._run, name="desktop-startup-rollback", daemon=True)
        try:
            thread.start()
        except Exception:
            self.log("startup_guard", level="warning", reason="watchdog_start_failed")
            return
        # Absence of the optional guard must not hold the RDP login indefinitely.
        if not self.ready.wait(2):
            self.stop.set()
            self.log("startup_guard", level="warning", reason="suppression_unavailable")

    def _run(self):
        guard = StartupGuard(self.log)
        try:
            guard.begin(self.stop)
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
        self, event: str, state: str | None = None, name: str | None = None
    ):
        if _terminal_viewer_event(event, state, name):
            self.restore()

    def restore(self):
        if self.attempted:
            self.stop.set()
            # Start recovery immediately, but never stall Host teardown on registry I/O.
            self.done.wait(0.25)


def recover_startup(log):
    StartupGuard(
        lambda _event, **fields: log.warning("自启恢复：{}", fields["reason"])
    ).recover_after_crash()
