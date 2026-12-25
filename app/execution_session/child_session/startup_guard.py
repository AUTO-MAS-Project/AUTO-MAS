"""分身登录期间临时抑制开机自启动项，并在退出或下次启动时恢复。"""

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
_ENABLED = [winreg.REG_DWORD, 1]
_POLICY = r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer"
_CLICK = r"Software\Microsoft\Windows\Shell\ClickToDo"
_FOLDER = (
    r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\StartupFolder"
)
_JOURNAL = r"Software\AUTO-MAS\DesktopSession\StartupGuard"
_HIVES = {"user": winreg.HKEY_CURRENT_USER, "machine": winreg.HKEY_LOCAL_MACHINE}


def login_time() -> float:
    """返回当前会话的登录时间，以同一会话最早启动的 Explorer 为准。"""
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
    """返回当前用户由登录/解锁触发的计划任务，跳过 AUTO-MAS 自己的任务。"""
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
            return
        kind, value = data
        if kind == winreg.REG_BINARY:
            value = base64.b64decode(value, validate=True)
        winreg.SetValueEx(key, name, 0, kind, value)


def _row(
    hive: str, path: str, name: str, previous: Any, applied: Any
) -> dict[str, Any]:
    return dict(hive=hive, path=path, name=name, previous=previous, applied=applied)


def _is_folder_enabled(value: list[Any]) -> bool:
    """StartupApproved 二进制值首字节为 2 或 6 时，启动项当前是启用的。"""
    return value[0] == winreg.REG_BINARY and base64.b64decode(value[1])[:1] in (
        b"\x02",
        b"\x06",
    )


class StartupAppsLogonGuard:
    """分身登录期间临时关停开机自启，退出或超时后恢复原状。

    每次抑制都是一次事务：先收集要改的项并记录原值 → 一次写入恢复日志 → 逐项应用。
    日志写不进去就一个值都不改；恢复失败的行留在日志里，下次启动继续。
    """

    def __init__(self, elevated: bool, log: Any):
        self.elevated = elevated
        self.hive = "machine" if elevated else "user"
        self.log = log
        self.deadline: float | None = None
        self.pending: list[dict[str, Any]] = []

    def _warn(self, reason: str) -> None:
        self.log("startup_guard", level="warning", reason=reason)

    def _save_journal(self, hive: str, rows: list[dict[str, Any]]) -> None:
        sid = current_identity()[1]
        if not sid.startswith("S-1-"):
            raise ValueError("invalid_sid")
        data = [winreg.REG_SZ, json.dumps(rows)] if rows else None
        _write(hive, _JOURNAL, sid, data)

    def _collect(self) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """只读收集需要修改的注册表值、启动文件夹审批项和计划任务。"""
        changes: list[dict[str, Any]] = []
        targets = [
            ("user", _POLICY, "DisableCurrentUserRun"),
            ("user", _CLICK, "DisableClickToDo"),
        ]
        if self.elevated:
            targets.append(("machine", _POLICY, "DisableLocalMachineRun"))
        for hive, path, name in targets:
            before = _read(hive, path, name)
            if before != _ENABLED:
                changes.append(_row(hive, path, name, before, _ENABLED))

        folders = [("user", shellcon.CSIDL_STARTUP)]
        if self.elevated:
            folders.append(("machine", shellcon.CSIDL_COMMON_STARTUP))
        stamp = int((time.time() + 11644473600) * 10_000_000)
        approved = [
            winreg.REG_BINARY,
            base64.b64encode(struct.pack("<IQ", 3, stamp)).decode(),
        ]
        for hive, folder in folders:
            try:
                path = Path(shell.SHGetFolderPath(0, folder, 0, 0))
                for item in path.iterdir():
                    if item.name.lower() == "desktop.ini" or not item.is_file():
                        continue
                    before = _read(hive, _FOLDER, item.name)
                    if before is not None and not _is_folder_enabled(before):
                        continue
                    if before != approved:
                        changes.append(_row(hive, _FOLDER, item.name, before, approved))
            except Exception:
                self._warn("startup_folder_unavailable")

        tasks: dict[str, Any] = {}
        try:
            tasks = _tasks()
        except Exception:
            self._warn("task_enumeration_failed")
        for name, task in tasks.items():
            try:
                if task.Enabled:
                    changes.append(dict(task=name, previous=True, applied=False))
            except Exception:
                continue
        return changes, tasks

    def _apply(self, changes: list[dict[str, Any]], tasks: dict[str, Any]) -> None:
        for change in changes:
            try:
                if "task" in change:
                    tasks[change["task"]].Enabled = False
                else:
                    _write(
                        change["hive"],
                        change["path"],
                        change["name"],
                        change["applied"],
                    )
            except Exception:
                self._warn(
                    "task_disable_failed"
                    if "task" in change
                    else "registry_write_failed"
                )

    def begin(self) -> None:
        if not self.restore_pending():
            return
        try:
            if time.time() - login_time() < _GRACE:
                self._warn("primary_logon_grace")
                return
            changes, tasks = self._collect()
        except Exception:
            self._warn("suppression_incomplete")
            return
        if not changes:
            return
        try:
            # 先把原值写进日志，再动系统；日志写不进去就一个值都不改。
            self._save_journal(self.hive, changes)
        except Exception:
            self._warn("suppression_incomplete")
            return
        self.pending = changes
        self.deadline = time.monotonic() + _GRACE
        self._apply(changes, tasks)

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
                            self._warn("task_missing")
                            continue
                        if bool(task.Enabled) == row["applied"]:
                            task.Enabled = row["previous"]
                    else:
                        hive, path, name = row["hive"], row["path"], row["name"]
                        # 非提权写的 HKCU 日志，绝不能在提权恢复时写 HKLM。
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
            self._save_journal(journal_hive, remaining)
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
        else:
            try:
                if _read("machine", _JOURNAL, current_identity()[1]):
                    self._warn("machine_journal_requires_elevation")
                    ok = False
            except Exception:
                pass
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
