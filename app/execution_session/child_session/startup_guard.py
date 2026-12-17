"""分身登录期间临时抑制自启。只恢复本次写入且仍未改变的值。"""

import base64
import json
import os
import struct
import time
import winreg
from pathlib import Path
from typing import Any

import psutil
import pythoncom
import pywintypes
import win32com.client
import win32security
from win32com.shell import shell, shellcon

from .credentials import current_identity
from .native import process_session

_GRACE = 180
_POLICY = r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer"
_CLICK = r"Software\Microsoft\Windows\Shell\ClickToDo"
_FOLDER = (
    r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\StartupFolder"
)
_JOURNAL = r"Software\AUTO-MAS\DesktopSession\StartupGuard"
_HIVES = {"user": winreg.HKEY_CURRENT_USER, "machine": winreg.HKEY_LOCAL_MACHINE}


def login_time() -> float:
    session = process_session(os.getpid())
    times = []
    for proc in psutil.process_iter(["name"]):
        if (proc.info["name"] or "").lower() == "explorer.exe":
            try:
                if process_session(proc.pid) == session:
                    times.append(proc.create_time())
            except (OSError, psutil.Error):
                continue
    return min(times) if times else psutil.boot_time()


def _sid(account: str) -> str:
    if account.startswith("S-1-"):
        return account
    return win32security.ConvertSidToStringSid(
        win32security.LookupAccountName(None, account)[0]
    )


def _tasks() -> dict[str, Any]:
    sid = current_identity()[1]
    scheduler = win32com.client.Dispatch("Schedule.Service")
    scheduler.Connect()
    folders = [scheduler.GetFolder("\\")]
    tasks = {}
    while folders:
        folder = folders.pop()
        try:
            folders.extend(
                item
                for item in folder.GetFolders(0)
                if item.Path.lower() != "\\microsoft"
                and not item.Path.lower().startswith("\\microsoft\\")
            )
            for task in folder.GetTasks(0):
                try:
                    if "auto-mas" in task.Path.lower():
                        continue
                    definition = task.Definition
                    principal = definition.Principal.UserId
                    if not principal or _sid(principal) != sid:
                        continue
                    if any(
                        trigger.Enabled
                        and (
                            trigger.Type == 9
                            or (
                                trigger.Type == 11
                                and getattr(trigger, "StateChange", None) in (1, 3)
                            )
                        )
                        and (
                            not getattr(trigger, "UserId", None)
                            or _sid(trigger.UserId) == sid
                        )
                        for trigger in definition.Triggers
                    ):
                        tasks[task.Path] = task
                except (pythoncom.com_error, pywintypes.error, OSError, AttributeError):
                    continue
        except (pythoncom.com_error, pywintypes.error):
            continue
    return tasks


def _read(hive: str, path: str, name: str) -> list[Any] | None:
    try:
        with winreg.OpenKey(_HIVES[hive], path) as key:
            value, kind = winreg.QueryValueEx(key, name)
    except FileNotFoundError:
        return None
    if kind == winreg.REG_BINARY:
        value = base64.b64encode(value).decode("ascii")
    return [kind, value]


def _write(hive: str, path: str, name: str, data: list[Any] | None) -> None:
    with winreg.CreateKeyEx(_HIVES[hive], path, 0, winreg.KEY_SET_VALUE) as key:
        if data is None:
            try:
                winreg.DeleteValue(key, name)
            except FileNotFoundError:
                pass
        else:
            kind, value = data
            if kind == winreg.REG_BINARY:
                value = base64.b64decode(value, validate=True)
            winreg.SetValueEx(key, name, 0, kind, value)


class StartupAppsLogonGuard:
    def __init__(self, elevated: bool, log: Any):
        self.elevated = elevated
        self.hive = "machine" if elevated else "user"
        self.log = log
        self.deadline: float | None = None
        self.pending: list[dict[str, Any]] = []

    def _warn(self, reason: str) -> None:
        self.log("startup_guard", level="warning", reason=reason)

    def _save(self) -> None:
        data = [winreg.REG_SZ, json.dumps(self.pending)] if self.pending else None
        _write(self.hive, _JOURNAL, current_identity()[1], data)

    def _backup(self, item: dict[str, Any]) -> None:
        self.pending.append(item)
        try:
            self._save()
        except Exception:
            self.pending.pop()
            raise

    def _apply(self, hive: str, path: str, name: str, applied: list[Any]) -> None:
        try:
            previous = _read(hive, path, name)
            if previous == applied:
                return
            if path == _FOLDER and previous:
                if previous[0] != winreg.REG_BINARY or base64.b64decode(previous[1])[
                    :1
                ] not in (b"\x02", b"\x06"):
                    return
            self._backup(
                dict(
                    hive=hive, path=path, name=name, previous=previous, applied=applied
                )
            )
            _write(hive, path, name, applied)
        except Exception:
            self._warn("registry_write_failed")

    def _folders(self, hive: str, folder: int) -> None:
        try:
            path = Path(shell.SHGetFolderPath(0, folder, 0, 0))
            stamp = int((time.time() + 11644473600) * 10_000_000)
            data = base64.b64encode(struct.pack("<IQ", 3, stamp)).decode()
            for item in path.iterdir():
                if item.name.lower() != "desktop.ini" and item.is_file():
                    self._apply(hive, _FOLDER, item.name, [winreg.REG_BINARY, data])
        except Exception:
            self._warn("startup_folder_unavailable")

    def begin(self) -> None:
        if not self.restore_pending():
            return
        if self.pending:
            return
        try:
            if time.time() - login_time() < _GRACE:
                self._warn("primary_logon_grace")
                return
            self.deadline = time.monotonic() + _GRACE
            on = [winreg.REG_DWORD, 1]
            self._apply("user", _POLICY, "DisableCurrentUserRun", on)
            self._apply("user", _CLICK, "DisableClickToDo", on)
            self._folders("user", shellcon.CSIDL_STARTUP)
            if self.elevated:
                self._apply("machine", _POLICY, "DisableLocalMachineRun", on)
                self._folders("machine", shellcon.CSIDL_COMMON_STARTUP)
            for name, task in _tasks().items():
                if task.Enabled:
                    try:
                        self._backup(dict(task=name, previous=True, applied=False))
                        task.Enabled = False
                    except Exception:
                        self._warn("task_disable_failed")
        except Exception:
            self._warn("suppression_incomplete")

    def tick(self) -> None:
        if self.deadline is not None and time.monotonic() >= self.deadline:
            self.restore_pending()

    def _restore_journal(self, journal_hive: str) -> tuple[bool, list[dict[str, Any]]]:
        try:
            raw = _read(journal_hive, _JOURNAL, current_identity()[1])
            if not raw:
                return True, []
            rows = json.loads(raw[1])
            if not isinstance(rows, list):
                raise ValueError
            remaining: list[dict[str, Any]] = []
            tasks = None
            for row in rows:
                try:
                    if "task" in row:
                        if tasks is None:
                            tasks = _tasks()
                        task = tasks.get(row["task"])
                        if task is None:
                            # 计划任务已被卸载或删除，记录告警后不再阻塞后续恢复。
                            self._warn("task_missing")
                            continue
                        if bool(task.Enabled) == row["applied"]:
                            task.Enabled = row["previous"]
                    else:
                        hive, path, name = row["hive"], row["path"], row["name"]
                        # 非提权备份的 HKCU 日志绝不允许在提权恢复时写 HKLM。
                        if hive != "user" and (
                            journal_hive != "machine" or not self.elevated
                        ):
                            raise ValueError
                        if path not in (_POLICY, _CLICK, _FOLDER):
                            raise ValueError
                        if _read(hive, path, name) == row["applied"]:
                            _write(hive, path, name, row["previous"])
                except Exception:
                    remaining.append(row)
                    self._warn("restore_incomplete")
            data = [winreg.REG_SZ, json.dumps(remaining)] if remaining else None
            _write(journal_hive, _JOURNAL, current_identity()[1], data)
            return not remaining, remaining
        except Exception:
            self._warn("journal_unavailable")
            return False, []

    def restore_pending(self) -> bool:
        self.deadline = None
        ok, remaining = self._restore_journal(self.hive)
        self.pending = remaining
        if self.elevated:
            user_ok, _ = self._restore_journal("user")
            ok = ok and user_ok
        return ok


def recover_startup() -> None:
    from app.utils import get_logger
    from app.utils.windows.host import IS_ELEVATED

    logger = get_logger("桌面分身")
    pythoncom.CoInitialize()
    try:
        StartupAppsLogonGuard(
            IS_ELEVATED,
            lambda event, **fields: logger.warning("自启恢复：{}", fields["reason"]),
        ).restore_pending()
    finally:
        pythoncom.CoUninitialize()
