"""分身登录期间临时抑制当前用户（HKCU）自启，并在退出、超时或下次启动时恢复。"""

import base64
import json
import os
import struct
import time
import winreg
from pathlib import Path
from typing import Any

import psutil
from win32com.shell import shell, shellcon

from .native import process_session

_GRACE = 180
_ENABLED = [winreg.REG_DWORD, 1]
_POLICY = r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer"
_CLICK = r"Software\Microsoft\Windows\Shell\ClickToDo"
_FOLDER = (
    r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\StartupFolder"
)
_JOURNAL = r"Software\AUTO-MAS\DesktopSession\StartupGuard"
_JOURNAL_VALUE = "Pending"
_HIVES = {"user": winreg.HKEY_CURRENT_USER, "machine": winreg.HKEY_LOCAL_MACHINE}
_TASK_MISSING_HRESULTS = frozenset({-2147024894, -2147024893})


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


def _read(path: str, name: str, hive: str = "user") -> list[Any] | None:
    try:
        with winreg.OpenKey(_HIVES[hive], path) as key:
            value, kind = winreg.QueryValueEx(key, name)
    except FileNotFoundError:
        return None
    if kind == winreg.REG_BINARY:
        value = base64.b64encode(value).decode("ascii")
    return [kind, value]


def _write(path: str, name: str, data: list[Any] | None, hive: str = "user") -> None:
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


def _is_folder_enabled(value: list[Any]) -> bool:
    """StartupApproved 二进制值首字节为 2 或 6 时，启动项当前是启用的。"""
    return value[0] == winreg.REG_BINARY and base64.b64decode(value[1])[:1] in (
        b"\x02",
        b"\x06",
    )


def _legacy_identity() -> str:
    from .credentials import current_identity

    return current_identity()[1]


def _is_elevated() -> bool:
    from app.utils.windows.host import IS_ELEVATED

    return IS_ELEVATED


def _legacy_task(task_path: str) -> Any | None:
    """按旧日志记录的任务路径直接打开计划任务；不存在时返回 None。"""
    import pywintypes
    import win32com.client

    scheduler = win32com.client.Dispatch("Schedule.Service")
    scheduler.Connect()
    try:
        return scheduler.GetFolder("\\").GetTask(task_path)
    except pywintypes.com_error as exc:
        info = exc.excepinfo
        if info and info[5] in _TASK_MISSING_HRESULTS:
            return None
        raise


def _restore_legacy_journal(
    journal_hive: str, sid: str, elevated: bool, warn: Any
) -> bool:
    """一次性恢复旧版按 SID 写入的 HKCU/HKLM 恢复日志；无权限或失败时保留原日志。"""
    try:
        raw = _read(_JOURNAL, sid, journal_hive)
        if not raw:
            return True
    except OSError:
        warn("legacy_journal_unavailable")
        return False
    if journal_hive == "machine" and not elevated:
        warn("legacy_machine_journal_requires_elevation")
        return False
    try:
        rows = json.loads(raw[1])
        if not isinstance(rows, list):
            raise ValueError
    except Exception:
        warn("legacy_journal_unavailable")
        return False

    has_tasks = any(isinstance(row, dict) and "task" in row for row in rows)
    com_ready = False
    if has_tasks:
        import pythoncom

        pythoncom.CoInitialize()
        com_ready = True

    remaining: list[dict[str, Any]] = []
    try:
        for row in rows:
            try:
                if not isinstance(row, dict):
                    raise ValueError
                if "task" in row:
                    task = _legacy_task(row["task"])
                    if task is None:
                        warn("task_missing")
                        continue
                    if bool(task.Enabled) == row["applied"]:
                        task.Enabled = row["previous"]
                else:
                    hive, path, name = row["hive"], row["path"], row["name"]
                    # 旧 HKCU 日志只允许恢复 user 键，避免伪造记录跨 hive 改写 HKLM。
                    if hive != "user" and (journal_hive != "machine" or not elevated):
                        raise ValueError
                    if hive not in _HIVES or path not in (_POLICY, _CLICK, _FOLDER):
                        raise ValueError
                    if _read(path, name, hive) == row["applied"]:
                        _write(path, name, row["previous"], hive)
            except Exception:
                remaining.append(row)
                warn("legacy_restore_incomplete")
    finally:
        if com_ready:
            pythoncom.CoUninitialize()

    try:
        data = [winreg.REG_SZ, json.dumps(remaining)] if remaining else None
        _write(_JOURNAL, sid, data, journal_hive)
    except Exception:
        warn("legacy_restore_incomplete")
        return False
    return not remaining


class StartupAppsLogonGuard:
    """分身登录期间临时关停当前用户开机自启，退出、超时或下次启动时恢复原状。

    新抑制只写入 HKCU 并使用固定值名记录原值；启动恢复时顺带检查并尝试清理旧版按 SID
    留下的 HKCU/HKLM 恢复日志，无权限时保留原日志并告警，不强行解锁或覆写旧临时值。
    """

    def __init__(self, log: Any):
        self.log = log
        self.deadline: float | None = None
        self.pending: list[dict[str, Any]] = []

    def _warn(self, reason: str) -> None:
        self.log("startup_guard", level="warning", reason=reason)

    def _save_journal(self, rows: list[dict[str, Any]]) -> None:
        data = [winreg.REG_SZ, json.dumps(rows)] if rows else None
        _write(_JOURNAL, _JOURNAL_VALUE, data)

    def _collect(self) -> list[dict[str, Any]]:
        changes: list[dict[str, Any]] = []
        for path, name in (
            (_POLICY, "DisableCurrentUserRun"),
            (_CLICK, "DisableClickToDo"),
        ):
            before = _read(path, name)
            if before != _ENABLED:
                changes.append(
                    dict(path=path, name=name, previous=before, applied=_ENABLED)
                )

        stamp = int((time.time() + 11644473600) * 10_000_000)
        approved = [
            winreg.REG_BINARY,
            base64.b64encode(struct.pack("<IQ", 3, stamp)).decode(),
        ]
        try:
            folder = Path(shell.SHGetFolderPath(0, shellcon.CSIDL_STARTUP, 0, 0))
            for item in folder.iterdir():
                if item.name.lower() == "desktop.ini" or not item.is_file():
                    continue
                before = _read(_FOLDER, item.name)
                if before is not None and not _is_folder_enabled(before):
                    continue
                if before != approved:
                    changes.append(
                        dict(
                            path=_FOLDER,
                            name=item.name,
                            previous=before,
                            applied=approved,
                        )
                    )
        except Exception:
            self._warn("startup_folder_unavailable")
        return changes

    def begin(self) -> None:
        if not self.restore_pending():
            return
        try:
            if time.time() - login_time() < _GRACE:
                self._warn("primary_logon_grace")
                return
            changes = self._collect()
        except Exception:
            self._warn("suppression_incomplete")
            return
        if not changes:
            return
        try:
            # 先把原值写进日志，再动系统；日志写不进去就一个值都不改。
            self._save_journal(changes)
        except Exception:
            self._warn("suppression_incomplete")
            return
        self.pending = changes
        self.deadline = time.monotonic() + _GRACE
        for change in changes:
            try:
                _write(change["path"], change["name"], change["applied"])
            except Exception:
                self._warn("registry_write_failed")

    def tick(self) -> None:
        if self.deadline is not None and time.monotonic() >= self.deadline:
            self.restore_pending()

    def _restore_pending_user(self) -> bool:
        try:
            raw = _read(_JOURNAL, _JOURNAL_VALUE)
            if not raw:
                self.pending = []
                return True
            rows = json.loads(raw[1])
            if not isinstance(rows, list):
                raise ValueError
            remaining: list[dict[str, Any]] = []
            for row in rows:
                try:
                    path, name = row["path"], row["name"]
                    if path not in (_POLICY, _CLICK, _FOLDER):
                        raise ValueError
                    if _read(path, name) == row["applied"]:
                        _write(path, name, row["previous"])
                except Exception:
                    remaining.append(row)
                    self._warn("restore_incomplete")
            self._save_journal(remaining)
            self.pending = remaining
            return not remaining
        except Exception:
            self._warn("journal_unavailable")
            return False

    def _restore_legacy(self) -> bool:
        try:
            sid = _legacy_identity()
            elevated = _is_elevated()
        except Exception:
            self._warn("legacy_journal_unavailable")
            return False
        user_ok = _restore_legacy_journal("user", sid, elevated, self._warn)
        machine_ok = _restore_legacy_journal("machine", sid, elevated, self._warn)
        return user_ok and machine_ok

    def restore_pending(self) -> bool:
        self.deadline = None
        pending_ok = self._restore_pending_user()
        legacy_ok = self._restore_legacy()
        return pending_ok and legacy_ok


def recover_startup() -> None:
    from app.utils import get_logger

    logger = get_logger("桌面分身")
    StartupAppsLogonGuard(
        lambda event, **fields: logger.warning("自启恢复：{}", fields["reason"]),
    ).restore_pending()
