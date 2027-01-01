"""只抑制当前账户、单一用途的普通第三方登录或连接任务。"""

# 部分自启动抑制和恢复机制参考 batvbs/DesktopTwin 项目 https://github.com/batvbs/DesktopTwin
# 参考 v0.6.1 StartupSnoozeJournal.cs 的任务触发器、主体和定义身份检查。

import hashlib
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pythoncom
import win32api
import win32security

from . import startup_recovery, startup_sources

_ADMINS = {"S-1-5-18", "S-1-5-32-544"}


def _protected(sddl: str, sid: str) -> bool:
    descriptor = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
        sddl, 1
    )
    owner = win32security.ConvertSidToStringSid(descriptor.GetSecurityDescriptorOwner())
    acl = descriptor.GetSecurityDescriptorDacl()
    allowed = _ADMINS | {sid}
    if owner not in allowed or acl is None:
        return False
    for index in range(acl.GetAceCount()):
        (kind, _), mask, trustee = acl.GetAce(index)
        if kind != win32security.ACCESS_ALLOWED_ACE_TYPE:
            return False
        if (
            win32security.ConvertSidToStringSid(trustee) not in allowed
            and mask & ~0x1200A9
        ):
            return False
    return True


def _matches(user: str, sid: str) -> bool:
    # 调度器可能返回 SID、用户名或域限定名。仅比较当前令牌，不解析外部域账户。
    return user == sid or bool(
        user
        and user.casefold()
        in (win32api.GetUserNameEx(2).casefold(), win32api.GetUserName().casefold())
    )


def _identity(task: Any, sid: str) -> dict[str, str]:
    definition = task.Definition
    if (
        not _matches(definition.Principal.UserId, sid)
        or definition.Principal.LogonType != 3
        or definition.Principal.RunLevel != 0
        or definition.Settings.StartWhenAvailable
        or definition.Settings.Hidden
        or definition.Triggers.Count != 1
        or definition.Actions.Count != 1
    ):
        raise ValueError
    trigger = definition.Triggers.Item(1)
    if (
        not trigger.Enabled
        or not (
            trigger.Type == 9 or trigger.Type == 11 and trigger.StateChange in (1, 3)
        )
        or trigger.UserId
        and not _matches(trigger.UserId, sid)
        or trigger.Repetition.Interval
    ):
        raise ValueError
    action = definition.Actions.Item(1)
    if action.Type != 0 or not startup_sources.gui_allowed(
        Path(action.Path), action.Arguments or ""
    ):
        raise ValueError
    security = task.GetSecurityDescriptor(5)
    if not _protected(security, sid):
        raise ValueError
    # 本地副本归一化 Enabled。恢复助手先检查定义和 DACL，再读映像核验是否同名替换。
    definition.Settings.Enabled = True
    source = definition.XmlText + security
    with Path(action.Path).open("rb") as stream:
        binary = hashlib.file_digest(stream, "sha256").hexdigest()
    return dict(
        task=task.Path,
        definition=hashlib.sha256(source.encode()).hexdigest(),
        identity=hashlib.sha256((source + binary).encode()).hexdigest(),
    )


def _known(path: str) -> bool:
    return bool(
        re.fullmatch(r"(?:\\[\w .()-]{1,128}){1,8}", path)
        and not any(not part.strip(" .") for part in path[1:].split("\\"))
        and not startup_sources._PROTECTED.search(path)
    )


def validate(row: dict[str, Any]) -> None:
    if (
        set(row) != {"task", "identity", "definition"}
        or not _known(row["task"])
        or not all(
            re.fullmatch("[a-f0-9]{64}", row[k]) for k in ("identity", "definition")
        )
    ):
        raise ValueError


def _tasks(folder: Any) -> Iterator[Any]:
    try:
        yield from folder.GetTasks(0)
        for child in folder.GetFolders(0):
            if _known(child.Path):
                yield from _tasks(child)
    except pythoncom.com_error:
        return  # 不可读的任务目录跳过，不影响同级其他目录。


@startup_recovery.apartment()
def collect(sid: str) -> list[dict[str, Any]]:
    rows = []
    with startup_recovery.scheduler() as (_, folder):
        for task in _tasks(folder):
            try:
                if task.Enabled and _known(task.Path):
                    rows.append(_identity(task, sid))
            except (
                ValueError,
                OSError,
                AttributeError,
                TypeError,
                pythoncom.com_error,
                win32api.error,
            ):
                continue
    return rows


@startup_recovery.apartment()
def change(
    row: dict[str, Any],
    sid: str,
    *,
    restore: bool,
    mark: Callable[[], None] | None = None,
) -> None:
    validate(row)
    with startup_recovery.scheduler() as (_, folder):
        task = folder.GetTask(row["task"])
        if _identity(task, sid) != row:
            raise ValueError
        if bool(task.Enabled) == restore:
            if not restore:
                raise ValueError
            return
        if not restore:
            if mark is None:
                raise ValueError
            mark()
        task.Enabled = restore
        if bool(task.Enabled) != restore:
            raise OSError("task state verification failed")
