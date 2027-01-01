"""用隔离的包登记及任务目录验证分身自启筛选、回写与外部修改保护。"""

import sys
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows 分身")
_SID = "S-1-5-21-1-2-3-1001"


def test_package_restore_only_applies_to_declared_enabled_task(monkeypatch, tmp_path):
    from app.execution_session.child_session import startup_guard as guard
    from app.execution_session.child_session import startup_packages as packages

    family = "Example.Notes_abcdefghijklm"
    root = packages._ROOT + "\\" + family + "\\"
    manifest = tmp_path / "AppxManifest.xml"
    manifest.write_text(
        """<Package xmlns="http://schemas.microsoft.com/appx/manifest/foundation/windows10" xmlns:uap="http://schemas.microsoft.com/appx/manifest/uap/windows10/5">
            <Identity Name="Example.Notes" Publisher="CN=Example" />
            <Applications><Application Executable="Notes.exe"><Extensions>
              <uap:Extension Category="windows.startupTask">
                <uap:StartupTask TaskId="Start"/>
                <uap:StartupTask TaskId="UserDisabled"/>
                <uap:StartupTask TaskId="Policy"/>
                <uap:StartupTask TaskId="Unknown"/>
                <uap:StartupTask TaskId="OtherType"/>
              </uap:Extension>
            </Extensions></Application></Applications>
        </Package>""",
        encoding="utf-8",
    )
    states = {
        root + key: (value, 4)
        for key, value in {
            "Start": 2,
            "UserDisabled": 1,
            "Policy": 4,
            "Unknown": 99,
            "NotDeclared": 2,
        }.items()
    }
    states[root + "OtherType"] = (2, 11)
    registry = SimpleNamespace(
        HKEY_CURRENT_USER=object(),
        KEY_READ=1,
        KEY_WOW64_64KEY=2,
        REG_DWORD=4,
        OpenKey=lambda hive, path, *args: nullcontext(path),
        QueryInfoKey=lambda k: (1, 0, 0),
        EnumKey=lambda k, i: family,
        QueryValueEx=lambda path, name: states[path],
    )
    monkeypatch.setattr(packages, "winreg", registry)
    monkeypatch.setattr(
        packages, "_manifest", lambda name: manifest if name == family else None
    )
    rows = packages.collect()
    path = root + "Start"
    assert rows == [
        dict(hive="user", path=path, name="State", previous=[4, 2], applied=[4, 0])
    ]
    monkeypatch.setattr(
        guard, "_read", lambda _, path, name: list(reversed(states[path]))
    )
    monkeypatch.setattr(
        guard,
        "_write",
        lambda _, path, name, data: states.__setitem__(path, tuple(reversed(data))),
    )
    states[path] = (0, 4)
    assert guard._restore(rows, _SID) and states[path] == (2, 4)
    states[path] = (1, 4)
    assert guard._restore(rows, _SID) and states[path] == (1, 4)
    for invalid in (
        dict(path=root + r"Start\Extra"),
        dict(hive="machine"),
        dict(previous=[4, 1]),
        dict(applied=[4, 1]),
    ):
        with pytest.raises(ValueError):
            guard._restore([rows[0] | invalid], _SID)


def test_task_replacement_or_untrusted_acl_must_not_reenable(monkeypatch, tmp_path):
    from app.execution_session.child_session import startup_extensions as tasks

    target = tmp_path / "Notes.exe"
    target.write_bytes(b"before")
    trigger = SimpleNamespace(
        Type=9,
        Enabled=True,
        UserId=_SID,
        Repetition=SimpleNamespace(Interval=""),
        Delay="PT15S",
    )
    action = SimpleNamespace(Type=0, Path=str(target), Arguments="--silent")
    definition = SimpleNamespace(
        Principal=SimpleNamespace(UserId=_SID, LogonType=3, RunLevel=0),
        Settings=SimpleNamespace(StartWhenAvailable=False, Hidden=False),
        Triggers=SimpleNamespace(Count=1, Item=lambda i: trigger),
        Actions=SimpleNamespace(Count=1, Item=lambda i: action),
        XmlText="example",
    )
    task = SimpleNamespace(
        Path=r"\Notes\Tray",
        Enabled=True,
        Definition=definition,
        GetSecurityDescriptor=lambda flags: "O:BAD:P(A;;FA;;;SY)(A;;FA;;;BA)",
    )
    untrusted = SimpleNamespace(
        **(
            vars(task)
            | dict(
                Path=r"\Notes\Other",
                GetSecurityDescriptor=lambda flags: "O:BAD:P(A;;FA;;;WD)",
            )
        )
    )
    disabled = SimpleNamespace(
        **(vars(task) | dict(Path=r"\Notes\Disabled", Enabled=False))
    )
    child = SimpleNamespace(
        Path=r"\Notes",
        GetTasks=lambda flags: [untrusted, disabled, task],
        GetFolders=lambda flags: [],
    )
    root = SimpleNamespace(
        GetTasks=lambda flags: [],
        GetFolders=lambda flags: [child],
        GetTask=lambda path: task,
    )
    monkeypatch.setattr(
        tasks.startup_recovery, "scheduler", lambda: nullcontext((None, root))
    )
    monkeypatch.setattr(
        tasks.startup_sources,
        "gui_allowed",
        lambda path, args: path == target and args == "--silent",
    )
    (row,) = tasks.collect(_SID)
    assert row["task"] == task.Path
    tasks.change(row, _SID, restore=False, mark=lambda: None)
    assert not task.Enabled and not disabled.Enabled and untrusted.Enabled
    target.write_bytes(b"after")
    with pytest.raises(ValueError):
        tasks.change(row, _SID, restore=True)
    assert not task.Enabled
    target.write_bytes(b"before")
    tasks.change(row, _SID, restore=True)
    assert task.Enabled and not disabled.Enabled
