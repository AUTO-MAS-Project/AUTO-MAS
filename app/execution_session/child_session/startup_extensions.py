"""仅处理已核实来源的第三方登录任务，未知或用户禁用的启动项均保持原状。"""

# 部分自启动抑制和恢复机制参考 batvbs/DesktopTwin 项目 https://github.com/batvbs/DesktopTwin
# 参考 v0.6.1 StartupSnoozeJournal.cs 的任务触发器、主体和定义身份检查。

import hashlib
import re
import winreg
from collections.abc import Callable
from pathlib import Path
from typing import Any

import win32security

from . import startup_recovery, startup_sources

# 安全验收前没有可操作的项目。这里仅接受经审核的根目录任务，不遍历其它任务。
# 包启动项缺少跨应用还原用户授权的公共接口，仅允许在审核过的具体包中检查状态。
_TASKS: frozenset[str] = frozenset()
_PACKAGES: frozenset[tuple[str, str]] = frozenset()
_PACKAGE_ROOT = r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel\SystemAppData"
_ADMINS = {"S-1-5-18", "S-1-5-32-544"}


def _protected(sddl: str) -> bool:
    descriptor = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
        sddl, 1
    )
    owner = win32security.ConvertSidToStringSid(descriptor.GetSecurityDescriptorOwner())
    acl = descriptor.GetSecurityDescriptorDacl()
    if owner not in _ADMINS or acl is None:
        return False
    for index in range(acl.GetAceCount()):
        (kind, _), mask, sid = acl.GetAce(index)
        if kind != win32security.ACCESS_ALLOWED_ACE_TYPE:
            return False
        if win32security.ConvertSidToStringSid(sid) not in _ADMINS and mask & ~0x1200A9:
            return False
    return True


def _identity(task: Any, sid: str) -> str:
    # 在本地定义副本中归一化 Enabled，用完整定义和所有者/权限共同识别同名替换。
    definition = task.Definition
    if (
        definition.Principal.UserId != sid
        or definition.Principal.LogonType != 3
        or definition.Principal.RunLevel != 0
        or definition.Settings.StartWhenAvailable
        or definition.Triggers.Count != 1
        or definition.Actions.Count != 1
    ):
        raise ValueError
    trigger = definition.Triggers.Item(1)
    if (
        not trigger.Enabled
        or trigger.UserId not in ("", sid)
        or trigger.Repetition.Interval
        or not (
            trigger.Type == 9 or trigger.Type == 11 and trigger.StateChange in (1, 3)
        )
    ):
        raise ValueError
    action = definition.Actions.Item(1)
    if (
        action.Type != 0
        or action.Arguments
        or not Path(action.Path).is_absolute()
        or not re.fullmatch(r"[A-Za-z]:", Path(action.Path).drive)
        or Path(action.Path).suffix.lower() != ".exe"
    ):
        raise ValueError
    security = task.GetSecurityDescriptor(5)
    if not _protected(security):
        raise ValueError
    definition.Settings.Enabled = True
    with Path(action.Path).open("rb") as stream:
        binary = hashlib.file_digest(stream, "sha256").hexdigest()
    if binary not in startup_sources._VERIFIED_APPS:
        raise ValueError
    return hashlib.sha256(
        (definition.XmlText + security + binary).encode("utf-8")
    ).hexdigest()


def _known(path: str) -> bool:
    return bool(
        path in _TASKS
        and re.fullmatch(r"\\[\w .-]{1,128}", path)
        and "auto-mas" not in path.casefold()
    )


def validate(row: dict[str, Any]) -> None:
    if (
        set(row) != {"task", "identity"}
        or not _known(row["task"])
        or not re.fullmatch("[a-f0-9]{64}", row["identity"])
    ):
        raise ValueError


@startup_recovery.apartment()
def collect(sid: str) -> list[dict[str, Any]]:
    rows = []
    if _TASKS:
        with startup_recovery.scheduler() as (_, folder):
            for path in _TASKS:
                if not _known(path):
                    continue
                task = folder.GetTask(path)
                if task.Enabled and task.Path == path:
                    rows.append(dict(task=path, identity=_identity(task, sid)))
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
        if task.Path != row["task"] or _identity(task, sid) != row["identity"]:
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


def has_unmanaged_package() -> bool:
    # 只按包明确披露的 State 语义识别。DisabledByUser 与策略禁用不尝试改回。
    for package, task in _PACKAGES:
        if not all(re.fullmatch(r"[\w.-]+", item) for item in (package, task)):
            raise ValueError
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, "\\".join((_PACKAGE_ROOT, package, task))
            ) as key:
                value, kind = winreg.QueryValueEx(key, "State")
                if kind != winreg.REG_DWORD or value not in (0, 1, 3):
                    return True
        except FileNotFoundError:
            continue
    return False
