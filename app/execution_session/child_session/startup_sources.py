"""按启动来源审核共享策略。无法核实目标时只跳过，绝不改动源登记。"""

# 部分自启动抑制和恢复机制参考 batvbs/DesktopTwin 项目 https://github.com/batvbs/DesktopTwin
# 参考 v0.6.1 ExplorerRunPolicyStore.cs 的来源划分、StartupSnoozeService.cs 的排除原则。

import hashlib
import winreg
from pathlib import Path

import win32com.client

# 机器策略对所有账号生效，尚未通过多用户、断电和首次登录验收。
_MACHINE_ACCEPTED = False
# 经审核的非必要第三方程序。空集合不允许按文件名猜测程序身份。
_VERIFIED_APPS: frozenset[str] = frozenset()


def _verified(path: Path) -> bool:
    if not _VERIFIED_APPS or not path.is_absolute() or path.suffix.lower() != ".exe":
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() in _VERIFIED_APPS


def machine_policy_allowed(name: str) -> bool:
    if not _MACHINE_ACCEPTED:
        return False
    source = {"DisableLocalMachineRun": "Run", "DisableLocalMachineRunOnce": "RunOnce"}[
        name
    ]
    found = False
    for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
        try:
            key = winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"Software\Microsoft\Windows\CurrentVersion" + "\\" + source,
                0,
                winreg.KEY_READ | view,
            )
        except FileNotFoundError:
            continue
        with key:
            for index in range(winreg.QueryInfoKey(key)[1]):
                _, command, kind = winreg.EnumValue(key, index)
                if kind != winreg.REG_SZ or not command:
                    return False
                # 拒绝包装命令、相对路径和未审核程序。只读两个视图，不改 RunOnce 原值。
                executable = (
                    command.split('"')[1]
                    if command.startswith('"') and command.count('"') >= 2
                    else command.partition(" ")[0]
                )
                if not _verified(Path(executable)):
                    return False
                found = True
    return found


def folder_allowed(path: Path, machine: bool) -> bool:
    if (machine and not _MACHINE_ACCEPTED) or path.is_symlink() or not _VERIFIED_APPS:
        return False
    if path.suffix.lower() == ".lnk":
        shortcut = win32com.client.Dispatch("WScript.Shell").CreateShortcut(str(path))
        path = Path(shortcut.TargetPath)
    return _verified(path)
