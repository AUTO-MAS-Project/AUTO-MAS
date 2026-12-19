"""分身登录只清理已经核验的 Windows Shell 弹窗。"""

import os
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.mark.skipif(os.name != "nt", reason="桌面分身仅在 Windows 使用 Win32 窗口")
def test_logon_cleanup_only_closes_known_dialog_in_current_session(monkeypatch):
    from app.execution_session.child_session import logon_dialog as dialogs

    windows = Path(os.environ["SystemRoot"])
    shell = windows / "System32" / "sihost.exe"
    title = str(
        windows
        / "SystemApps"
        / "MicrosoftWindows.Client.CBS_cw5n1h2txyewy"
        / "CrossDeviceResume.exe"
    )
    visible = {11, 12, 13, 14, 15}
    titles = {11: title, 12: title + " failed", 13: title, 14: title, 15: title}
    classes = {hwnd: "#32770" for hwnd in visible}
    classes[15] = "OtherWindow"
    monkeypatch.setattr(dialogs.win32gui, "IsWindowVisible", visible.__contains__)
    monkeypatch.setattr(dialogs.win32gui, "GetClassName", classes.__getitem__)
    monkeypatch.setattr(dialogs.win32gui, "GetWindowText", titles.__getitem__)
    monkeypatch.setattr(
        dialogs.win32gui,
        "EnumWindows",
        lambda callback, arg: [callback(hwnd, arg) for hwnd in tuple(visible)],
    )
    monkeypatch.setattr(
        dialogs.win32process, "GetWindowThreadProcessId", lambda hwnd: (1, hwnd)
    )
    monkeypatch.setattr(dialogs, "process_session", lambda pid: 1 if pid == 13 else 7)
    monkeypatch.setattr(
        dialogs.psutil,
        "Process",
        lambda pid: SimpleNamespace(
            exe=lambda: str(shell if pid != 14 else windows / "outside" / shell.name)
        ),
    )

    def close(hwnd, message, *_):
        assert message == 0x10
        visible.remove(hwnd)
        return 1

    monkeypatch.setattr(dialogs, "bind", lambda *_: close)

    assert dialogs.dismiss_cross_device_error(timeout=0)
    assert visible == {12, 13, 14, 15}
