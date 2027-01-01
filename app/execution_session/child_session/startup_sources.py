"""按启动来源审核共享策略。无法核实目标时只跳过，绝不改动源登记。"""

# 部分自启动抑制和恢复机制参考 batvbs/DesktopTwin 项目 https://github.com/batvbs/DesktopTwin
# 参考 v0.6.1 ExplorerRunPolicyStore.cs 的来源划分、StartupSnoozeService.cs 的排除原则。

import os
import re
import stat
import winreg
from pathlib import Path

import pythoncom
import win32api
import win32file
import win32ts
from win32com.shell import shell

from .startup_recovery import apartment


def exclusive_desktop() -> bool:
    """断开的其他登录也需要保留，只有一个交互用户时才允许机级策略。"""
    own = win32ts.ProcessIdToSessionId(os.getpid())
    return own == win32ts.WTSGetActiveConsoleSessionId() and all(
        entry["SessionId"] in (0, own)
        or entry["State"] in (win32ts.WTSListen, win32ts.WTSDown)
        for entry in win32ts.WTSEnumerateSessions(None, 1, 0)
    )


def machine_policy_allowed(name: str) -> bool:
    # 两个视图内有任何不能确认的登记，都保留整组。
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
            count, stamp = winreg.QueryInfoKey(key)[1:]
            for index in range(count):
                label, command, kind = winreg.EnumValue(key, index)
                if kind != winreg.REG_SZ or not command or _PROTECTED.search(label):
                    return False
                # 拒绝包装命令、相对路径和未审核程序。只读两个视图，不改 RunOnce 原值。
                match = re.fullmatch(
                    r'(?:(?:"([^"\r\n]+)")|([^"\s]+))(?:[ \t]+(.*))?', command.strip()
                )
                if not match or not gui_allowed(
                    Path(match[1] or match[2]), match[3] or ""
                ):
                    return False
                found = True
            if winreg.QueryInfoKey(key)[1:] != (count, stamp):
                return False
    return found


# 仅对本机普通 GUI 快捷方式开放。下列系统组件、驱动、辅助服务、
# 安全软件及本项目入口，即使具有完整的 GUI 元数据也不得纳入。
_PROTECTED = re.compile(
    r"auto[ _-]?mas|microsoft|windows|system32|syswow64|driver|firmware|service|runtime|"
    r"nvidia|amd |intel|realtek|vmware|synaptics|logitech|razer|hp inc|lenovo|dell|asus|"
    r"security|antivirus|anti[ -]?malware|firewall|defender|endpoint|protection|anticheat|"
    r"sophos|eset|kaspersky|mcafee|avast|bitdefender|crowdstrike|symantec|norton|huorong|"
    r"360|vpn|credential|password|updater|installer|setup|安全|杀毒|管家|驱动|防护|火绒|卫士",
    re.IGNORECASE,
)


def local_path(path: Path) -> bool:
    """先检查盘符，再逐级检查重解析点，不能跟随重定向到远程共享的启动目录或链接。"""
    if (
        not path.is_absolute()
        or not re.fullmatch(r"[a-zA-Z]:", path.drive)
        or ".." in path.parts
        or ":" in str(path)[2:]
        or "%" in str(path)
        or path.is_reserved()
        or win32file.GetDriveType(path.anchor) != win32file.DRIVE_FIXED
    ):
        return False
    for item in (*reversed(path.parents), path):
        if item.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return False
    return True


@apartment()
def _target(path: Path) -> tuple[Path, str] | None:
    # 使用原始路径，绝不调用 Resolve 或执行快捷方式。参数可能指向脚本或不同程序。
    link = pythoncom.CoCreateInstance(
        shell.CLSID_ShellLink,
        None,
        pythoncom.CLSCTX_INPROC_SERVER,
        shell.IID_IShellLink,
    )
    link.QueryInterface(pythoncom.IID_IPersistFile).Load(str(path))
    target = link.GetPath(shell.SLGP_RAWPATH)[0]
    return (Path(target), link.GetArguments() or "") if target else None


def _gui_metadata(path: Path) -> str | None:
    # 只读 PE 文件，要求 GUI 子系统和完整版本资源。不要通过加载映像来判断类型。
    with path.open("rb") as stream:
        header = stream.read(64)
        if len(header) != 64 or header[:2] != b"MZ":
            return None
        stream.seek(int.from_bytes(header[60:64], "little"))
        pe = stream.read(94)
        if (
            len(pe) != 94
            or pe[:4] != b"PE\0\0"
            or int.from_bytes(pe[20:22], "little") < 70
            or int.from_bytes(pe[22:24], "little") & 0x2000
            or int.from_bytes(pe[24:26], "little") not in (0x10B, 0x20B)
            or int.from_bytes(pe[92:94], "little") != 2
        ):
            return None
    language, codepage = win32api.GetFileVersionInfo(
        str(path), r"\VarFileInfo\Translation"
    )[0]
    info = []
    for field in ("CompanyName", "ProductName", "FileDescription"):
        value = win32api.GetFileVersionInfo(
            str(path), rf"\StringFileInfo\{language:04x}{codepage:04x}\{field}"
        )
        if (
            not isinstance(value, str)
            or not value.strip()
            or value.strip().lower() in ("unknown", "none", "n/a", "default")
        ):
            return None
        info.append(value)
    return " ".join(info)


# 只接受普通 GUI 应用的独立自启动标志，不接受脚本、URL 或其它程序路径。
_START_FLAG = re.compile(
    r"(?:--?|/)(?:auto-?start(?:up)?|start(?:up)?|launch-at-login|silent|quiet|minimi[sz]ed?|background|hide|hidden|tray|start-?minimi[sz]ed|no-?splash)",
    re.I,
)


def gui_allowed(path: Path, arguments: str) -> bool:
    if arguments and not all(_START_FLAG.fullmatch(arg) for arg in arguments.split()):
        return False
    if (
        path.suffix.lower() != ".exe"
        or not local_path(path)
        or not path.is_file()
        or path.is_relative_to(Path(win32api.GetWindowsDirectory()))
        or _PROTECTED.search(str(path))
    ):
        return False
    metadata = _gui_metadata(path)
    return bool(metadata and not _PROTECTED.search(metadata))


def folder_allowed(path: Path, machine: bool) -> bool:
    try:
        if (
            path.suffix.lower() != ".lnk"
            or not local_path(path)
            or not path.is_file()
            or _PROTECTED.search(path.name)
        ):
            return False
        target = _target(path)
        return bool(target and gui_allowed(*target))
    except (
        OSError,
        ValueError,
        IndexError,
        TypeError,
        pythoncom.com_error,
        win32api.error,
    ):
        # 单一损坏/不可访问的快捷方式不得妨碍其它启动项的判定。
        return False
