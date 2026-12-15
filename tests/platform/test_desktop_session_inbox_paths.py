"""注销检查只可忽略受信任安装路径中的 Win11 系统组件。"""

import pytest

from app.utils.windows.desktop_session.windows_inbox import (
    VERIFIED_INBOX_NAMES,
    verified_inbox_path,
)

_ROOTS = {
    "system_root": r"C:\Windows",
    "program_files": r"C:\Program Files",
    "program_data": r"C:\ProgramData",
}
_WIDGET_PACKAGE = r"C:\Program Files\WindowsApps\MicrosoftWindows.Client.WebExperience_524.1.3.0_x64__cw5n1h2txyewy"
_WIDGET_RUNTIME = r"C:\Program Files\WindowsApps\Microsoft.WidgetsPlatformRuntime_1.6.1.0_x64__8wekyb3d8bbwe"


@pytest.mark.parametrize(
    ("name", "path"),
    [
        ("chsime.exe", r"C:\Windows\System32\InputMethod\CHS\ChsIME.exe"),
        (
            "defendersessionhelper.exe",
            r"C:\ProgramData\Microsoft\Windows Defender\Platform\4.18.25090.3007-0\DefenderSessionHelper.exe",
        ),
        ("widgets.exe", _WIDGET_PACKAGE + r"\Widgets.exe"),
        ("widgets.exe", _WIDGET_PACKAGE + r"\Dashboard\Widgets.exe"),
        ("widgetservice.exe", _WIDGET_PACKAGE + r"\WidgetService.exe"),
        ("widgetservice.exe", _WIDGET_RUNTIME + r"\WidgetService\WidgetService.exe"),
        ("widgetboard.exe", _WIDGET_PACKAGE + r"\WidgetBoard.exe"),
        ("widgetboard.exe", _WIDGET_PACKAGE + r"\Dashboard\WidgetBoard.exe"),
        (
            "crossdeviceresume.exe",
            r"C:\Windows\SystemApps\MicrosoftWindows.Client.CBS_cw5n1h2txyewy\CrossDeviceResume.exe",
        ),
        ("shellhost.exe", r"c:\WINDOWS\system32\ShellHost.exe"),
        ("systemsettingsbroker.exe", r"C:\Windows\System32\SystemSettingsBroker.exe"),
        ("useroobebroker.exe", r"C:\Windows\System32\UserOOBEBroker.exe"),
        ("useroobebroker.exe", r"C:\Windows\System32\oobe\UserOOBEBroker.exe"),
        (
            "searchapp.exe",
            r"C:\Windows\SystemApps\Microsoft.Windows.Search_cw5n1h2txyewy\SearchApp.exe",
        ),
        ("mobsync.exe", r"C:\Windows\SysWOW64\MobSync.exe"),
    ],
)
def test_installed_windows_baseline_processes_use_verified_paths(name, path):
    assert name in VERIFIED_INBOX_NAMES
    assert verified_inbox_path(name, path, **_ROOTS)


@pytest.mark.parametrize(
    ("name", "path"),
    [
        ("chsime.exe", r"C:\Windows\System32\ChsIME.exe"),
        (
            "defendersessionhelper.exe",
            r"C:\ProgramData\Microsoft\Windows Defender\Platform-other\DefenderSessionHelper.exe",
        ),
        ("widgets.exe", r"C:\Users\Alice\Downloads\Widgets.exe"),
        ("widgets.exe", _WIDGET_PACKAGE.rsplit("__", 1)[0] + r"__other\Widgets.exe"),
        ("widgets.exe", _WIDGET_PACKAGE + r"\Temp\Widgets.exe"),
        ("widgets.exe", _WIDGET_PACKAGE + r"\not-widgets.exe"),
        (
            "widgetservice.exe",
            _WIDGET_RUNTIME.rsplit("__", 1)[0]
            + r"__other\WidgetService\WidgetService.exe",
        ),
        ("widgetservice.exe", _WIDGET_RUNTIME + r"\Temp\WidgetService.exe"),
        ("crossdeviceresume.exe", r"C:\Windows\SystemApps\other\CrossDeviceResume.exe"),
        ("searchapp.exe", r"C:\Windows\SystemApps\..\Temp\SearchApp.exe"),
        ("shellhost.exe", r"Windows\System32\ShellHost.exe"),
        ("systemsettingsbroker.exe", r"C:\Users\Alice\SystemSettingsBroker.exe"),
        ("useroobebroker.exe", r"C:\Windows\System32-temp\UserOOBEBroker.exe"),
        ("useroobebroker.exe", r"C:\Windows\System32\oobe-other\UserOOBEBroker.exe"),
        ("mobsync.exe", r"C:\Users\Alice\MobSync.exe"),
    ],
)
def test_system_process_names_are_not_trusted_outside_install_paths(name, path):
    assert not verified_inbox_path(name, path, **_ROOTS)


def test_added_inbox_name_does_not_bypass_inventory_check_with_system_sid(monkeypatch):
    pytest.importorskip("win32ts")
    from types import SimpleNamespace

    from app.utils.windows.desktop_session import inventory

    monkeypatch.setenv("SystemRoot", _ROOTS["system_root"])
    monkeypatch.setattr(
        inventory.win32ts,
        "WTSEnumerateProcesses",
        lambda *args: [(7, 21, "ShellHost.exe", object())],
    )
    monkeypatch.setattr(inventory, "supervised_processes", lambda _: set())
    monkeypatch.setattr(inventory, "desktop_task_processes", lambda _: set())
    monkeypatch.setattr(inventory, "process_session", lambda _: 7)
    monkeypatch.setattr(
        inventory.win32security, "ConvertSidToStringSid", lambda _: "S-1-5-18"
    )
    executable = r"C:\Windows\System32\ShellHost.exe"
    monkeypatch.setattr(
        inventory.psutil,
        "Process",
        lambda _: SimpleNamespace(exe=lambda: executable, is_running=lambda: True),
    )
    assert inventory.has_unmanaged_processes(7) is False

    executable = r"C:\Users\Alice\Downloads\ShellHost.exe"
    assert inventory.has_unmanaged_processes(7) is True
