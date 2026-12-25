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


def _read(path: str, name: str) -> list[Any] | None:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            value, kind = winreg.QueryValueEx(key, name)
    except FileNotFoundError:
        return None
    if kind == winreg.REG_BINARY:
        value = base64.b64encode(value).decode("ascii")
    return [kind, value]


def _write(path: str, name: str, data: list[Any] | None) -> None:
    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE
    ) as key:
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


class StartupAppsLogonGuard:
    """分身登录期间临时关停当前用户开机自启，退出、超时或下次启动时恢复原状。

    只写入 HKCU 并使用固定值名记录原值，不依赖管理员权限或 SID，避免崩溃后锁死整机自启。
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

    def restore_pending(self) -> bool:
        self.deadline = None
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


def recover_startup() -> None:
    from app.utils import get_logger

    logger = get_logger("桌面分身")
    StartupAppsLogonGuard(
        lambda event, **fields: logger.warning("自启恢复：{}", fields["reason"]),
    ).restore_pending()
