"""只在 Windows 受信任的安装路径中识别内置进程。"""

from pathlib import PureWindowsPath

_WIDGETS = frozenset({"widgets.exe", "widgetservice.exe", "widgetboard.exe"})
_SYSTEM32 = frozenset(
    {"shellhost.exe", "systemsettingsbroker.exe", "useroobebroker.exe", "mobsync.exe"}
)
VERIFIED_INBOX_NAMES = (
    _WIDGETS
    | _SYSTEM32
    | {
        "chsime.exe",
        "defendersessionhelper.exe",
        "crossdeviceresume.exe",
        "searchapp.exe",
    }
)


_WEB_EXPERIENCE = ("microsoftwindows.client.webexperience_", "__cw5n1h2txyewy")
_WIDGETS_RUNTIME = ("microsoft.widgetsplatformruntime_", "__8wekyb3d8bbwe")


def _match_windows_app(
    path: PureWindowsPath,
    program_files: str | None,
    *,
    packages: tuple[tuple[str, str], ...],
    subdirs: frozenset[str],
) -> bool:
    if not program_files:
        return False
    apps_root = PureWindowsPath(program_files) / "WindowsApps"
    if path.parent.parent == apps_root:
        package_dir = path.parent
    elif (
        path.parent.name.casefold() in subdirs
        and path.parent.parent.parent == apps_root
    ):
        package_dir = path.parent.parent
    else:
        return False
    package = package_dir.name.casefold()
    return any(
        package.startswith(prefix) and package.endswith(suffix)
        for prefix, suffix in packages
    )


def verified_inbox_path(
    name: str,
    executable: str,
    *,
    system_root: str,
    program_files: str | None,
    program_data: str | None,
) -> bool:
    path = PureWindowsPath(executable)
    if not path.is_absolute() or ".." in path.parts or path.name.casefold() != name:
        return False

    windows = PureWindowsPath(system_root)
    match name:
        case "chsime.exe":
            return path.parent == windows / "System32/InputMethod/CHS"
        case "useroobebroker.exe":
            return path.parent in {
                windows / "System32/oobe",
                windows / "System32",
                windows / "SysWOW64",
            }
        case "defendersessionhelper.exe":
            if not program_data:
                return False
            platform = (
                PureWindowsPath(program_data) / "Microsoft/Windows Defender/Platform"
            )
            return path.is_relative_to(platform)
        case "crossdeviceresume.exe":
            return path.parent == (
                windows / "SystemApps/MicrosoftWindows.Client.CBS_cw5n1h2txyewy"
            )
        case "shellhost.exe" | "searchapp.exe":
            if path.is_relative_to(windows / "SystemApps"):
                return True
        case "widgetservice.exe":
            return _match_windows_app(
                path,
                program_files,
                packages=(_WIDGETS_RUNTIME, _WEB_EXPERIENCE),
                subdirs=frozenset({"widgetservice"}),
            )
        case "widgets.exe" | "widgetboard.exe":
            return _match_windows_app(
                path,
                program_files,
                packages=(_WEB_EXPERIENCE,),
                subdirs=frozenset({"dashboard"}),
            )

    if name in _SYSTEM32:
        return path.parent in {windows, windows / "System32", windows / "SysWOW64"}
    return False
