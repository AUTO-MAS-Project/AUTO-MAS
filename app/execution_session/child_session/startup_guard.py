"""新建同账号分身时临时关停自启，超时、失败或取消时按原值恢复。"""

# 部分自启动抑制和恢复机制参考 batvbs/DesktopTwin 项目 https://github.com/batvbs/DesktopTwin
# 参考 v0.6.1 StartupSnoozeService.cs、ExplorerRunPolicyStore.cs 的时序与四项策略。
# 只修改策略及启动批准状态，不移动启动目录文件，不删除 RunOnce 登记。
import base64
import json
import os
import re
import struct
import time
import winreg
from functools import partial
from pathlib import Path
from typing import Any
from uuid import uuid4

import psutil
from win32com.shell import shell, shellcon

from app.utils.windows.host import IS_ELEVATED

from . import startup_extensions, startup_packages, startup_sources
from . import startup_recovery as recovery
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
_TARGETS = (
    ("user", _POLICY, "DisableCurrentUserRun"),
    ("user", _POLICY, "DisableCurrentUserRunOnce"),
    ("user", _CLICK, "DisableClickToDo"),
    ("machine", _POLICY, "DisableLocalMachineRun"),
    ("machine", _POLICY, "DisableLocalMachineRunOnce"),
)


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
    return min(times) if times else time.time()


def _read(hive: str, path: str, name: str) -> list[Any] | None:
    try:
        with winreg.OpenKey(
            _HIVES[hive], path, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY
        ) as key:
            value, kind = winreg.QueryValueEx(key, name)
    except FileNotFoundError:
        return None
    if kind == winreg.REG_BINARY:
        value = base64.b64encode(value).decode("ascii")
    return [kind, value]


def _write(hive: str, path: str, name: str, data: list[Any] | None) -> None:
    opener = winreg.OpenKey if name == "State" else winreg.CreateKeyEx
    with opener(
        _HIVES[hive],
        path,
        0,
        winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY,
    ) as key:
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
        winreg.FlushKey(key)
    if _read(hive, path, name) != data:
        raise OSError("registry verification failed")


def _approval(value: Any, states: tuple[int, ...]) -> bool:
    if (
        not isinstance(value, list)
        or len(value) != 2
        or value[0] != winreg.REG_BINARY
        or not isinstance(value[1], str)
    ):
        return False
    raw = base64.b64decode(value[1], validate=True)
    return len(raw) == 12 and struct.unpack_from("<I", raw)[0] in states


def _validate(rows: Any) -> None:
    if not isinstance(rows, list) or not rows:
        raise ValueError
    seen = set()
    for row in rows:
        if "task" in row:
            startup_extensions.validate(row)
            continue
        if set(row) != {"hive", "path", "name", "applied", "previous"}:
            raise ValueError
        hive, path, name = row["hive"], row["path"], row["name"]
        before, after = row["previous"], row["applied"]
        target = (hive, path, name)
        if hive not in _HIVES or target in seen:
            raise ValueError
        seen.add(target)
        if name == "State":
            if not startup_packages.valid_row(row):
                raise ValueError
        elif path == _FOLDER:
            if (
                not isinstance(name, str)
                or not name
                or len(name) > 255
                or any(c in name for c in (chr(0), chr(92), "/", ":"))
            ):
                raise ValueError
            if (
                not _approval(after, (3,))
                or before is not None
                and not _approval(before, (2, 6))
            ):
                raise ValueError
        elif (
            target not in _TARGETS
            or after != _ENABLED
            or before not in (None, [winreg.REG_DWORD, 0])
        ):
            raise ValueError


def _restore(rows: list[dict[str, Any]], sid: str) -> bool:
    _validate(rows)
    complete = True
    for row in rows:
        try:
            if "task" in row:
                startup_extensions.change(row, sid, restore=True)
                continue
            key = row["hive"], row["path"], row["name"]
            if _read(*key) == row["applied"]:
                _write(*key, row["previous"])
        except Exception:
            complete = False
    return complete


def _legacy(sid: str, *, repair: bool) -> bool:
    """旧版没有保护任务身份和机器级记录，绝不根据旧日志执行任意高权限写入。"""
    if _read("machine", _JOURNAL, sid) is not None:
        raise ValueError("legacy machine journal needs review")
    for name in ("Pending", sid):
        raw = _read("user", _JOURNAL, name)
        if raw is None:
            continue
        if raw[0] != winreg.REG_SZ or len(raw[1]) > 262144:
            raise ValueError
        rows = json.loads(raw[1])
        if not isinstance(rows, list):
            raise ValueError
        for row in rows:
            if name == "Pending" and "hive" not in row:
                row["hive"] = "user"
            if (
                row.get("hive") != "user"
                or "task" in row
                or row.get("name") in ("DisableCurrentUserRunOnce", "State")
            ):
                raise ValueError("unverified legacy target")
        _validate(rows)
        if (
            not repair
            or not _restore(rows, sid)
            or _read("user", _JOURNAL, name) != raw
        ):
            return False
        _write("user", _JOURNAL, name, None)
    return True


def _active(data: dict[str, Any]) -> bool:
    if any(
        type(data[key]) is not int or data[key] <= 0
        for key in ("pid", "started", "until")
    ):
        raise ValueError
    if not re.fullmatch(r"S-1-5-21-(?:[0-9]+-){3}[0-9]+", data["sid"]):
        raise ValueError
    _validate(data["rows"])
    try:
        process = psutil.Process(data["pid"])
        return (
            time.time() * 1000 < data["until"]
            and int(process.create_time() * 1000) == data["started"]
        )
    except psutil.NoSuchProcess:
        return False


def _recover(sid: str, *, repair: bool, owner: str | None = None) -> str:
    data = recovery.load()
    if data is not None:
        live = _active(data)
        if (owner or live) and data["id"] != owner:
            return "active"
        if data["sid"] != sid or not IS_ELEVATED:
            return "blocked"
        rows = data["rows"]
        mask = recovery.intent(len(rows))
        pending = [row for row, marked in zip(rows, mask, strict=True) if marked == "1"]
        if not repair or pending and not _restore(pending, sid):
            return "pending"
        recovery.finish(data["id"])
    if owner is None and not _legacy(sid, repair=repair):
        return "pending"
    return "idle"


def startup_status() -> str:
    try:
        return _recover(current_identity()[1], repair=False)
    except Exception:
        return "blocked"


def recover_startup() -> str:
    from app.utils import get_logger

    try:
        with recovery.serialized():
            status = _recover(current_identity()[1], repair=True)
    except TimeoutError:
        status = "active"
    except Exception:
        status = "blocked"
    if status in ("pending", "blocked"):
        get_logger("桌面分身").warning("自启恢复未完成：{}", status)
    return status


class StartupAppsLogonGuard:
    def __init__(self, log: Any):
        self.log = log
        self.deadline: float | None = None
        self.operation: str | None = None
        self.next_check = 0.0
        self.sid = ""
        self.shared = False

    def _warn(self, reason: str) -> None:
        self.log("startup_guard", level="warning", reason=reason)

    def _collect(self) -> list[dict[str, Any]]:
        from .startup_sources import folder_allowed, local_path, machine_policy_allowed

        shared = False
        if self.shared:
            try:
                shared = startup_sources.exclusive_desktop()
            except Exception:
                pass
            if not shared:
                self._warn("suppression_incomplete")
        changes = []
        for hive, path, name in _TARGETS:
            try:
                if hive == "machine" and (
                    not shared or not machine_policy_allowed(name)
                ):
                    continue
                before = _read(hive, path, name)
                if before in (None, [winreg.REG_DWORD, 0]):
                    changes.append(
                        dict(
                            hive=hive,
                            path=path,
                            name=name,
                            previous=before,
                            applied=_ENABLED,
                        )
                    )
                elif before != _ENABLED:
                    self._warn("suppression_incomplete")
            except Exception:
                self._warn("suppression_incomplete")
        stamp = int((time.time() + 11644473600) * 10_000_000)
        approved = [
            winreg.REG_BINARY,
            base64.b64encode(struct.pack("<IQ", 3, stamp)).decode(),
        ]
        for hive, source in (
            ("user", shellcon.CSIDL_STARTUP),
            ("machine", shellcon.CSIDL_COMMON_STARTUP),
        ):
            if hive == "machine" and not shared:
                continue
            try:
                folder = Path(shell.SHGetFolderPath(0, source, 0, 0))
                if not local_path(folder):
                    self._warn("startup_folder_unavailable")
                    continue
                for item in folder.iterdir():
                    if item.name.lower() == "desktop.ini" or not folder_allowed(
                        item, hive == "machine"
                    ):
                        continue
                    before = _read(hive, _FOLDER, item.name)
                    if before is None or _approval(before, (2, 6)):
                        changes.append(
                            dict(
                                hive=hive,
                                path=_FOLDER,
                                name=item.name,
                                previous=before,
                                applied=approved,
                            )
                        )
            except Exception:
                self._warn("startup_folder_unavailable")
        if shared:
            try:
                changes.extend(startup_extensions.collect(self.sid))
            except Exception:
                self._warn("suppression_incomplete")
            try:
                changes.extend(startup_packages.collect())
            except Exception:
                self._warn("suppression_incomplete")
        return changes

    def begin(self) -> None:
        if self.operation is not None:
            return
        if not IS_ELEVATED:
            self._warn("recovery_unavailable")
            return
        try:
            self.sid = current_identity()[1]
            with recovery.serialized():
                status = _recover(self.sid, repair=True)
                if status != "idle":
                    self._warn(
                        "guard_busy" if status == "active" else "restore_incomplete"
                    )
                    return
                if time.time() - login_time() < _GRACE:
                    self._warn("primary_logon_grace")
                    return
                changes = self._collect()
                if not changes:
                    return
                self.deadline = time.monotonic() + _GRACE
                data: dict[str, Any] = dict(
                    id=uuid4().hex,
                    sid=self.sid,
                    pid=os.getpid(),
                    started=int(psutil.Process().create_time() * 1000),
                    until=int((time.time() + _GRACE) * 1000),
                    rows=changes,
                )
                if not _active(data):
                    raise ValueError
                # 必须先落盘并确认独立助手已就绪。助手或任务注册失败时不动任何启动项。
                recovery.save(data)
                self.operation = data["id"]
                try:
                    recovery.arm(data)
                except Exception:
                    recovery.finish(data["id"])
                    self.operation = None
                    self._warn("recovery_unavailable")
                    return
                mask = "0" * len(changes)
                for index, row in enumerate(changes):
                    if time.monotonic() >= self.deadline:
                        raise TimeoutError
                    intended = mask[:index] + "1" + mask[index + 1 :]
                    if "task" in row or row["hive"] == "machine":
                        try:
                            if not startup_sources.exclusive_desktop() or (
                                row.get("path") == _POLICY
                                and not startup_sources.machine_policy_allowed(
                                    row["name"]
                                )
                            ):
                                self._warn("suppression_incomplete")
                                continue
                        except Exception:
                            self._warn("suppression_incomplete")
                            continue
                    if "task" in row:
                        try:
                            startup_extensions.change(
                                row,
                                self.sid,
                                restore=False,
                                mark=partial(recovery.mark, intended),
                            )
                        except Exception:
                            self._warn("suppression_incomplete")
                        mask = recovery.intent(len(changes))
                        continue
                    key = row["hive"], row["path"], row["name"]
                    try:
                        if _read(*key) != row["previous"]:
                            self._warn("suppression_incomplete")
                            continue
                    except OSError:
                        self._warn("suppression_incomplete")
                        continue
                    recovery.mark(intended)
                    mask = intended
                    try:
                        _write(*key, row["applied"])
                    except OSError:
                        self._warn("registry_write_failed")
        except TimeoutError:
            self._warn("guard_busy")
            self.restore_pending()
        except Exception:
            self._warn(
                "journal_unavailable"
                if self.operation is None
                else "suppression_incomplete"
            )
            self.restore_pending()

    def on_connected(self) -> None:
        if self.operation and self.deadline is not None:
            self.deadline = min(self.deadline, time.monotonic() + 30)
            try:
                recovery.shorten(
                    self.operation, max(0, self.deadline - time.monotonic())
                )
            except Exception:
                self._warn("recovery_unavailable")
                self.restore_pending()

    def tick(self) -> None:
        if self.operation and self.deadline is not None:
            now = time.monotonic()
            if now >= self.deadline:
                self.restore_pending()
            elif now >= self.next_check:
                self.next_check = now + 2
                try:
                    if recovery.alive(self.operation):
                        return
                except Exception:
                    pass
                self._warn("recovery_unavailable")
                self.restore_pending()

    def restore_pending(self) -> bool:
        if not self.operation:
            return True
        try:
            with recovery.serialized():
                if _recover(self.sid, repair=True, owner=self.operation) == "idle":
                    self.operation = None
                    self.deadline = None
                    return True
        except Exception:
            pass
        self.deadline = time.monotonic() + 2
        self._warn("restore_incomplete")
        return False
