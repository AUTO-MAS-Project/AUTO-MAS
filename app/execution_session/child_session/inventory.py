"""检查分身会话中注销会影响的外部进程。"""

import os
from pathlib import Path

import psutil
import win32security
import win32ts
from pywintypes import error as Win32Error

from .native import process_session
from .process_runner import supervised_processes

_WINDOWS_SESSION_PROCESSES = frozenset(
    {
        "applicationframehost.exe",
        "backgroundtaskhost.exe",
        "conhost.exe",
        "csrss.exe",
        "ctfmon.exe",
        "dllhost.exe",
        "dwm.exe",
        "explorer.exe",
        "fontdrvhost.exe",
        "mobsync.exe",
        "rdpclip.exe",
        "runtimebroker.exe",
        "securityhealthsystray.exe",
        "shellhost.exe",
        "sihost.exe",
        "smartscreen.exe",
        "svchost.exe",
        "systemsettingsbroker.exe",
        "taskhostw.exe",
        "userinit.exe",
        "useroobebroker.exe",
        "winlogon.exe",
    }
)
_WINDOWS_SHELL_APPS = frozenset(
    {
        "crossdeviceresume.exe",
        "lockapp.exe",
        "searchapp.exe",
        "searchhost.exe",
        "shellexperiencehost.exe",
        "shellhost.exe",
        "startmenuexperiencehost.exe",
        "textinputhost.exe",
    }
)
_SYSTEM_IDENTITIES = frozenset({"S-1-5-18", "S-1-5-19", "S-1-5-20"})


def _windows_shell(pid: int, name: str, token) -> bool:
    # 输入法、小组件和 Defender 辅助进程可能在登录基线采集后才启动，限定系统安装目录，不能只匹配文件名。
    if name in {
        "chsime.exe",
        "defendersessionhelper.exe",
        "widgetboard.exe",
        "widgets.exe",
        "widgetservice.exe",
    }:
        executable = Path(psutil.Process(pid).exe())
        if name == "chsime.exe":
            return (
                executable
                == Path(os.environ["SystemRoot"])
                / "System32/InputMethod/CHS/ChsIME.exe"
            )
        if name == "defendersessionhelper.exe":
            program_data = os.environ.get("ProgramData")
            return bool(
                program_data
                and executable.name.lower() == name
                and executable.is_relative_to(
                    Path(program_data) / "Microsoft" / "Windows Defender" / "Platform"
                )
            )
        return (
            executable.name.lower() == name
            and executable.parent.parent
            == Path(os.environ["ProgramFiles"]) / "WindowsApps"
            and executable.parent.name.startswith(
                "MicrosoftWindows.Client.WebExperience_"
            )
            and executable.parent.name.endswith("__cw5n1h2txyewy")
        )
    if name not in _WINDOWS_SESSION_PROCESSES and name not in _WINDOWS_SHELL_APPS:
        return False
    if token is not None:
        sid = win32security.ConvertSidToStringSid(token)
        if name in _WINDOWS_SESSION_PROCESSES and (
            sid in _SYSTEM_IDENTITIES or sid.startswith(("S-1-5-90-", "S-1-5-96-"))
        ):
            return True
    process = psutil.Process(pid)
    executable = Path(process.exe())
    windows = Path(os.environ["SystemRoot"])
    if not process.is_running():
        raise psutil.NoSuchProcess(pid)
    if name in _WINDOWS_SHELL_APPS and (
        executable.name.lower() == name
        and executable.is_relative_to(windows / "SystemApps")
    ):
        return True
    if name in _WINDOWS_SESSION_PROCESSES:
        return executable.name.lower() == name and executable.parent in {
            windows,
            windows / "System32",
            windows / "SysWOW64",
        }
    return False


def login_baseline(session_id: int) -> dict[int, float]:
    baseline = {}
    try:
        for session, pid, _, _ in win32ts.WTSEnumerateProcesses(
            win32ts.WTS_CURRENT_SERVER_HANDLE, 1, 0
        ):
            if session == session_id:
                try:
                    baseline[pid] = psutil.Process(pid).create_time()
                except (psutil.Error, OSError):
                    continue
    except Win32Error:
        return {}
    return baseline


def unmanaged_processes(
    session_id: int,
    baseline: dict[int, float] | None = None,
    *,
    instances: set[tuple[int, float]] | None = None,
) -> tuple[str, ...] | None:
    """只看目标会话。未知时交给用户确认，不能据此自动注销。"""
    from .worker import supervised_workers

    try:
        rows = [
            (pid, name.lower(), token)
            for session, pid, name, token in win32ts.WTSEnumerateProcesses(
                win32ts.WTS_CURRENT_SERVER_HANDLE, 1, 0
            )
            if session == session_id
        ]
        if not rows:
            return None
        supervised = supervised_processes(session_id) | supervised_workers(session_id)
        names: set[str] = set()
        unknown = False
        for pid, name, token in rows:
            if pid in supervised:
                continue
            try:
                if (
                    baseline
                    and pid in baseline
                    and process_session(pid) == session_id
                    and psutil.Process(pid).create_time() == baseline[pid]
                ):
                    continue
                if (
                    not _windows_shell(pid, name, token)
                    and process_session(pid) == session_id
                ):
                    # 仅手动注销需要复核进程实例。普通状态查询仍只收集名称。
                    if instances is not None:
                        instances.add((pid, psutil.Process(pid).create_time()))
                    names.add(Path(name).name)
            except psutil.NoSuchProcess:
                continue
            except (OSError, Win32Error, psutil.AccessDenied):
                if psutil.pid_exists(pid):
                    unknown = True
        if unknown and (instances is not None or not names):
            return None
        return tuple(sorted(names))
    except (OSError, Win32Error):
        return None


def has_unmanaged_processes(session_id: int) -> bool | None:
    names = unmanaged_processes(session_id)
    return None if names is None else bool(names)
