"""校验当前用户包启动项，保留用户禁用和管理策略状态。"""

# 部分自启动抑制和恢复机制参考 batvbs/DesktopTwin 项目 https://github.com/batvbs/DesktopTwin
# 参考 v0.6.1 StartupSnoozeService.cs 中的包启动状态原值保护。

import ctypes as C
import re
import winreg
import xml.etree.ElementTree as ET
from ctypes import wintypes as W
from pathlib import Path
from typing import Any

from . import startup_sources
from .native import bind, kernel32

_ROOT = r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel\SystemAppData"
_FAMILY = r"[A-Za-z0-9.-]{3,50}_[a-z0-9]{13}"
_TASK = r"[\w.-]{1,128}"


def valid_row(row: dict[str, Any]) -> bool:
    return bool(
        row.get("hive") == "user"
        and row.get("name") == "State"
        and row.get("previous") == [winreg.REG_DWORD, 2]
        and row.get("applied") == [winreg.REG_DWORD, 0]
        and re.fullmatch(re.escape(_ROOT) + rf"\\{_FAMILY}\\{_TASK}", row["path"])
        and row["path"].split("\\")[-1] not in (".", "..")
        and not startup_sources._PROTECTED.search(row["path"][len(_ROOT) :])
    )


def _manifest(family: str) -> Path | None:
    """由当前用户的系统包登记反查清单，不能信任用户注册表提供的目录。"""
    find = bind(
        kernel32,
        "FindPackagesByPackageFamily",
        W.LONG,
        W.LPCWSTR,
        W.DWORD,
        C.POINTER(W.DWORD),
        C.POINTER(W.LPWSTR),
        C.POINTER(W.DWORD),
        W.LPWSTR,
        C.POINTER(W.DWORD),
    )
    count, chars = W.DWORD(), W.DWORD()
    # PACKAGE_FILTER_HEAD 只选已注册主包。升级期间多版本并存时不修改。
    result = find(family, 0x10, C.byref(count), None, C.byref(chars), None, None)
    if result != 122 or count.value != 1 or not 0 < chars.value <= 512:
        return None
    names = (W.LPWSTR * 1)()
    buffer = C.create_unicode_buffer(chars.value)
    if (
        find(family, 0x10, C.byref(count), names, C.byref(chars), buffer, None)
        or count.value != 1
    ):
        return None
    get_path = bind(
        kernel32,
        "GetPackagePathByFullName",
        W.LONG,
        W.LPCWSTR,
        C.POINTER(W.DWORD),
        W.LPWSTR,
    )
    size = W.DWORD(32768)
    path = C.create_unicode_buffer(size.value)
    if get_path(names[0], C.byref(size), path):
        return None
    folder = Path(path.value)
    # 忽略开发目录、稀疏外部位置、系统应用及重解析目录。
    if folder.parent.name.casefold() != "windowsapps" or folder.name != names[0]:
        return None
    manifest = folder / "AppxManifest.xml"
    return manifest if startup_sources.local_path(manifest) else None


def _startup_ids(family: str, manifest: Path) -> set[str]:
    with manifest.open("rb") as source:
        raw = source.read(2_097_153)
    if len(raw) > 2_097_152 or b"<!DOCTYPE" in raw.upper().replace(b"\x00", b""):
        return set()
    root = ET.fromstring(raw)
    identity = root.find("{*}Identity")
    if identity is None or identity.get("Name") != family.rsplit("_", 1)[0]:
        return set()
    fields = [identity.get("Publisher", ""), family]
    fields.extend(el.text or "" for el in root.findall("{*}Properties/*"))
    if startup_sources._PROTECTED.search(" ".join(fields)):
        return set()
    tasks = set()
    for app in root.findall("{*}Applications/{*}Application"):
        for extension in app.findall("{*}Extensions/{*}Extension"):
            if extension.get("Category") != "windows.startupTask":
                continue
            target = extension.get("Executable", app.get("Executable", ""))
            if not target or startup_sources._PROTECTED.search(target):
                continue
            for item in extension.findall("{*}StartupTask"):
                task = item.get("TaskId", "")
                if re.fullmatch(_TASK, task) and task not in (".", ".."):
                    tasks.add(task)
    return tasks


def collect() -> list[dict[str, Any]]:
    """仅对包清单已声明且当前启用的 StartupTask 操作，不新建状态键。"""
    access = winreg.KEY_READ | winreg.KEY_WOW64_64KEY
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _ROOT, 0, access) as root:
            families = [
                winreg.EnumKey(root, n) for n in range(winreg.QueryInfoKey(root)[0])
            ]
    except FileNotFoundError:
        return []
    rows = []
    for family in families:
        if not re.fullmatch(_FAMILY, family) or startup_sources._PROTECTED.search(
            family
        ):
            continue
        try:
            manifest = _manifest(family)
            if manifest is None:
                continue
            tasks = _startup_ids(family, manifest)
        except (OSError, ValueError, ET.ParseError):
            continue
        for task in sorted(tasks):
            path = "\\".join((_ROOT, family, task))
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, access) as key:
                    value, kind = winreg.QueryValueEx(key, "State")
            except OSError:
                continue
            # StartupTaskState.Enabled=2，临时设为 Disabled=0。用户拒绝、策略、未知值全部保留。
            row = dict(
                hive="user",
                path=path,
                name="State",
                previous=[kind, value],
                applied=[winreg.REG_DWORD, 0],
            )
            if valid_row(row):
                rows.append(row)
    return rows
