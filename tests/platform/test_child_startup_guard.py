"""真实守卫生命周期，注册表、恢复助手、启动文件夹和时钟全部隔离。"""

import json
import sys
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows 分身")
_SID = "S-1-5-21-1-2-3-1001"


@pytest.fixture
def environment(monkeypatch, tmp_path):
    from app.execution_session.child_session import startup_guard as g
    from app.execution_session.child_session import startup_sources

    values = {}
    warnings = []
    state = SimpleNamespace(
        journal=None, ready=False, now=0, values=values, warnings=warnings, guard=g
    )

    def write(hive, path, name, value):
        if value is None:
            values.pop((hive, path, name), None)
        else:
            values[hive, path, name] = value

    def finish(operation):
        assert state.journal["id"] == operation
        state.journal = None
        state.ready = False

    monkeypatch.setattr(g.startup_packages, "collect", lambda: [])
    monkeypatch.setattr(
        g.recovery,
        "scheduler",
        lambda: nullcontext(
            (
                None,
                SimpleNamespace(GetTasks=lambda flags: [], GetFolders=lambda flags: []),
            )
        ),
    )
    monkeypatch.setattr(startup_sources, "exclusive_desktop", lambda: True)
    monkeypatch.setattr(g, "_read", lambda *key: values.get(key))
    monkeypatch.setattr(g, "_write", write)
    monkeypatch.setattr(g, "IS_ELEVATED", True)
    monkeypatch.setattr(g, "current_identity", lambda: ("unused", _SID))
    monkeypatch.setattr(g, "login_time", lambda: 0)
    monkeypatch.setattr(
        g, "time", SimpleNamespace(time=g.time.time, monotonic=lambda: state.now)
    )
    monkeypatch.setattr(g.shell, "SHGetFolderPath", lambda *_: str(tmp_path))
    state.folder_allowed = startup_sources.folder_allowed
    monkeypatch.setattr(startup_sources, "folder_allowed", lambda item, machine: True)
    monkeypatch.setattr(startup_sources, "machine_policy_allowed", lambda name: True)
    monkeypatch.setattr(g.recovery, "intent", lambda n: state.mask)
    monkeypatch.setattr(g.recovery, "mark", lambda mask: setattr(state, "mask", mask))
    monkeypatch.setattr(g.recovery, "serialized", nullcontext)
    monkeypatch.setattr(g.recovery, "load", lambda: state.journal)
    monkeypatch.setattr(
        g.recovery, "save", lambda data: setattr(state, "journal", data)
    )
    monkeypatch.setattr(g.recovery, "arm", lambda data: setattr(state, "ready", True))
    monkeypatch.setattr(g.recovery, "alive", lambda op: state.ready)
    monkeypatch.setattr(g.recovery, "shorten", lambda op, seconds: None)
    monkeypatch.setattr(g.recovery, "finish", finish)

    def create(shared=True):
        guard = g.StartupAppsLogonGuard(
            lambda _, **fields: warnings.append(fields["reason"])
        )
        guard.shared = shared
        return guard

    state.create = create
    return state


def test_guard_recovery_cas_and_login_grace(environment, monkeypatch, tmp_path):
    g = environment.guard
    registry = environment.values
    guard = environment.create()
    monkeypatch.setattr(g, "login_time", g.time.time)
    guard.begin()
    assert not registry and environment.warnings == ["primary_logon_grace"]
    monkeypatch.setattr(g, "login_time", lambda: 0)
    for item in ("launch.lnk", "desktop.ini", "disabled.lnk"):
        (tmp_path / item).touch()
    disabled = [3, g.base64.b64encode(bytes([3]) + bytes(11)).decode()]
    registry["user", g._FOLDER, "disabled.lnk"] = disabled
    registry["machine", g._POLICY, "DisableLocalMachineRunOnce"] = [4, 1]
    registry["user", g._POLICY, "DisableCurrentUserRunOnce"] = [4, 0]
    before = registry.copy()
    guard.begin()
    assert environment.ready
    assert all(registry[target] == [4, 1] for target in g._TARGETS)
    assert registry["user", g._FOLDER, "disabled.lnk"] == disabled
    for hive in ("user", "machine"):
        assert (hive, g._FOLDER, "desktop.ini") not in registry
        assert len(g.base64.b64decode(registry[hive, g._FOLDER, "launch.lnk"][1])) == 12
    registry["user", g._CLICK, "DisableClickToDo"] = [4, 0]
    guard.on_connected()
    environment.now = 29
    guard.tick()
    assert environment.ready
    environment.now = 30
    guard.tick()
    assert registry == before | {("user", g._CLICK, "DisableClickToDo"): [4, 0]}
    assert environment.journal is None


@pytest.mark.parametrize("failure", ["save", "arm"])
def test_startup_guard_does_not_write_without_backup(environment, monkeypatch, failure):
    def denied(*args):
        raise PermissionError

    monkeypatch.setattr(environment.guard.recovery, failure, denied)
    environment.create().begin()
    assert not environment.values and environment.journal is None
    assert environment.warnings


def test_other_host_and_late_connect_do_not_reset_deadline(environment):
    first = environment.create()
    first.begin()
    owner = environment.journal["id"]
    second = environment.create()
    second.begin()
    second.restore_pending()
    assert environment.journal["id"] == owner and environment.warnings == ["guard_busy"]
    environment.now = 170
    first.on_connected()
    environment.now = 180
    first.tick()
    assert not environment.values and environment.journal is None


def test_helper_failure_causes_immediate_restore(environment):
    guard = environment.create()
    guard.begin()
    assert environment.values
    environment.ready = False
    guard.tick()
    assert not environment.values and environment.journal is None
    assert "recovery_unavailable" in environment.warnings


@pytest.mark.parametrize(
    "raw",
    [
        "{",
        json.dumps([{"task": "forged"}]),
        json.dumps([{"name": "forged", "path": "other"}]),
    ],
)
def test_untrusted_legacy_records_never_get_overwritten(environment, raw):
    key = "user", environment.guard._JOURNAL, _SID
    environment.values[key] = [1, raw]
    environment.create().begin()
    assert environment.values == {key: [1, raw]} and environment.journal is None
    assert "journal_unavailable" in environment.warnings


def test_unprivileged_host_rejects_connect_before_probe(tmp_path, monkeypatch):
    from app.execution_session.child_session import host

    instance = host.Host(tmp_path)
    reports = []
    instance.report = lambda event, **kw: reports.append((event, kw))
    monkeypatch.setattr(host, "IS_ELEVATED", False)
    monkeypatch.setattr(host, "probe", lambda: pytest.fail("should not probe"))
    instance.command({"action": "connect", "suppressStartup": True})
    assert reports == [("state", {"state": "idle", "code": "child_admin_required"})]


def test_external_change_before_write_is_not_reverted(environment, monkeypatch):
    g = environment.guard
    key = "user", g._POLICY, "DisableCurrentUserRunOnce"

    def competing_write(data):
        environment.values[key] = [4, 1]
        environment.ready = True

    monkeypatch.setattr(g.recovery, "arm", competing_write)
    guard = environment.create()
    guard.begin()
    assert environment.ready and "suppression_incomplete" in environment.warnings
    assert guard.restore_pending()
    assert environment.values == {key: [4, 1]}


def test_incomplete_restore_retries_after_permission_returns(environment, monkeypatch):
    guard = environment.create()
    guard.begin()
    g = environment.guard
    write = g._write
    key = "user", g._POLICY, "DisableCurrentUserRun"

    def denied(hive, path, name, value):
        if (hive, path, name) == key:
            raise PermissionError
        write(hive, path, name, value)

    monkeypatch.setattr(g, "_write", denied)
    assert not guard.restore_pending()
    assert environment.values == {key: [4, 1]} and environment.journal
    monkeypatch.setattr(g, "_write", write)
    environment.now = 3
    guard.tick()
    assert not environment.values and environment.journal is None


@pytest.mark.parametrize("trigger_type,state", [(9, None), (11, 1), (11, 3)])
def test_only_reviewed_single_purpose_tasks_are_restored(
    environment, monkeypatch, tmp_path, trigger_type, state
):

    g = environment.guard
    ext = g.startup_extensions
    exe = tmp_path / "approved.exe"
    exe.write_bytes(b"fake app")
    monkeypatch.setattr(
        ext.startup_sources, "gui_allowed", lambda path, arguments: True
    )
    trigger = SimpleNamespace(
        Type=trigger_type,
        StateChange=state,
        Enabled=True,
        Repetition=SimpleNamespace(Interval=""),
        UserId=_SID,
        Delay="PT5S",
    )
    action = SimpleNamespace(Path=str(exe), Type=0, Arguments="")
    definition = SimpleNamespace(
        Principal=SimpleNamespace(UserId=_SID, LogonType=3, RunLevel=0),
        Settings=SimpleNamespace(StartWhenAvailable=False, Hidden=False),
        Triggers=SimpleNamespace(Count=1, Item=lambda i: trigger),
        Actions=SimpleNamespace(Count=1, Item=lambda i: action),
        XmlText="reviewed",
    )
    task = SimpleNamespace(
        Definition=definition,
        Path=r"\Example",
        Enabled=True,
        GetSecurityDescriptor=lambda flags: "O:BAD:P(A;;FA;;;SY)(A;;FA;;;BA)",
    )

    monkeypatch.setattr(
        g.recovery,
        "scheduler",
        lambda: nullcontext(
            (
                None,
                SimpleNamespace(
                    GetTask=lambda path: task,
                    GetTasks=lambda flags: [task],
                    GetFolders=lambda flags: [],
                ),
            )
        ),
    )
    guard = environment.create()
    guard.begin()
    assert not task.Enabled
    definition.XmlText = "replaced"
    assert not guard.restore_pending() and not task.Enabled
    definition.XmlText = "reviewed"
    assert guard.restore_pending() and task.Enabled
    definition.Triggers.Count = 2
    guard.begin()
    assert task.Enabled
    assert guard.restore_pending()
    definition.Triggers.Count = 1
    definition.Principal.UserId = "S-1-5-18"
    guard.begin()
    assert task.Enabled
    assert guard.restore_pending()


@pytest.mark.parametrize("name", ["Pending", _SID])
def test_verified_legacy_user_entries_restore_only_unchanged_values(
    environment, monkeypatch, name
):
    g = environment.guard
    previous = [4, 0]
    rows = [
        dict(
            path=g._POLICY,
            name="DisableCurrentUserRun",
            previous=previous,
            applied=[4, 1],
        ),
        dict(path=g._CLICK, name="DisableClickToDo", previous=None, applied=[4, 1]),
    ]
    if name == _SID:
        for row in rows:
            row["hive"] = "user"
    registry = environment.values
    registry["user", g._JOURNAL, name] = [1, json.dumps(rows)]
    registry["user", g._POLICY, "DisableCurrentUserRun"] = [4, 1]
    registry["user", g._CLICK, "DisableClickToDo"] = [4, 0]
    monkeypatch.setattr(g, "login_time", g.time.time)
    environment.create().begin()
    assert registry == {
        ("user", g._POLICY, "DisableCurrentUserRun"): previous,
        ("user", g._CLICK, "DisableClickToDo"): [4, 0],
    }
    assert environment.journal is None


def test_abandoned_transaction_recovers_before_new_login_and_ignores_late_owner(
    environment, monkeypatch
):
    first = environment.create()
    first.begin()
    environment.journal["started"] -= 1000
    second = environment.create()
    second.begin()
    assert second.operation and first.operation != second.operation
    assert not first.restore_pending()
    assert environment.journal["id"] == second.operation
    assert second.restore_pending()
    assert not environment.values


def test_personal_shortcut_guard_round_trip(environment, tmp_path, monkeypatch):
    """只在隔离目录解析真实 .lnk；不写系统启动目录或计划任务。"""
    import shutil
    from pathlib import Path

    import pythoncom
    from win32com.shell import shell

    from app.execution_session.child_session import startup_sources as sources

    monkeypatch.setattr(sources, "folder_allowed", environment.folder_allowed)

    exe = tmp_path / "Notes.exe"
    shutil.copyfile(Path(sys.executable).with_name("pythonw.exe"), exe)
    monkeypatch.setattr(
        sources.win32api,
        "GetFileVersionInfo",
        lambda path, key: (
            [(1033, 1200)] if key.endswith("Translation") else "Example Notes"
        ),
    )

    def create(name, arguments=""):
        link = pythoncom.CoCreateInstance(
            shell.CLSID_ShellLink,
            None,
            pythoncom.CLSCTX_INPROC_SERVER,
            shell.IID_IShellLink,
        )
        link.SetPath(str(exe))
        link.SetArguments(arguments)
        link.QueryInterface(pythoncom.IID_IPersistFile).Save(str(tmp_path / name), 1)

    create("Notes.lnk")
    create("Quiet.lnk", "--autostart --silent")
    create("Disabled.lnk")
    create("Blocked.lnk", "--script")
    create("Security Center.lnk")
    (tmp_path / "broken.lnk").write_bytes(b"not a shortcut")
    g = environment.guard
    registry = environment.values
    disabled = ("user", g._FOLDER, "Disabled.lnk")
    registry[disabled] = [3, g.base64.b64encode(bytes([3]) + bytes(11)).decode()]
    before = registry.copy()
    guard = environment.create(shared=False)
    guard.begin()
    target = ("user", g._FOLDER, "Notes.lnk")
    assert {key for key in registry if key[1] == g._FOLDER} == {
        target,
        disabled,
        ("user", g._FOLDER, "Quiet.lnk"),
    }
    assert registry[disabled] == before[disabled]
    assert guard.restore_pending()
    assert registry == before
    guard.begin()
    registry[target] = [3, g.base64.b64encode(bytes([6]) + bytes(11)).decode()]
    after = registry[target]
    assert guard.restore_pending()
    assert registry == before | {target: after}

    for metadata in ("Endpoint Protection", "Device Driver", "AUTO-MAS", "unknown", ""):
        monkeypatch.setattr(
            sources.win32api,
            "GetFileVersionInfo",
            lambda path, key, m=metadata: (
                [(1033, 1200)] if key.endswith("Translation") else m
            ),
        )
        assert not sources.folder_allowed(tmp_path / "Notes.lnk", False)


@pytest.mark.parametrize(
    "target",
    [
        r"\\server\share\editor.exe",
        r"C:\Programs\..\editor.exe",
        r"%APPDATA%\editor.exe",
        r"C:\example.exe:other.exe",
    ],
)
def test_uncertain_shortcut_targets_skip_without_io(target, monkeypatch):
    from pathlib import Path

    from app.execution_session.child_session import startup_sources as sources

    monkeypatch.setattr(
        sources.win32file,
        "GetDriveType",
        lambda path: pytest.fail("must not contact a drive"),
    )
    assert not sources.local_path(Path(target))


@pytest.mark.parametrize("shared,exclusive", [(False, True), (True, False)])
def test_other_logins_and_default_never_change_shared_sources(
    environment, monkeypatch, tmp_path, shared, exclusive
):
    g = environment.guard
    monkeypatch.setattr(g.startup_sources, "exclusive_desktop", lambda: exclusive)
    monkeypatch.setattr(
        g.startup_extensions, "collect", lambda sid: pytest.fail("task scan")
    )
    (tmp_path / "app.lnk").touch()
    guard = environment.create(shared=shared)
    guard.begin()
    assert environment.values and {k[0] for k in environment.values} == {"user"}
    assert guard.restore_pending() and not environment.values


@pytest.mark.parametrize(
    "source", ["DisableLocalMachineRun", "DisableLocalMachineRunOnce"]
)
def test_machine_policy_preserves_whole_group_if_other_view_has_protected_entry(
    monkeypatch, source
):
    from app.execution_session.child_session import startup_sources as sources

    reg = sources.winreg
    values = {
        reg.KEY_WOW64_64KEY: [
            ("Notes", r'"C:\Local Apps\Notes.exe" --silent', reg.REG_SZ)
        ],
        reg.KEY_WOW64_32KEY: [],
    }
    with monkeypatch.context() as patch:
        patch.setattr(
            sources,
            "gui_allowed",
            lambda path, args: path.name == "Notes.exe" and args == "--silent",
        )
        patch.setattr(
            reg,
            "OpenKey",
            lambda root, path, reserved, access: nullcontext(
                values[access & ~reg.KEY_READ]
            ),
        )
        patch.setattr(reg, "QueryInfoKey", lambda key: (0, len(key.enter_result), 0))
        patch.setattr(reg, "EnumValue", lambda key, i: key.enter_result[i])
        assert sources.machine_policy_allowed(source)
        values[reg.KEY_WOW64_32KEY].append(
            ("Device Driver", r"C:\Windows\driver.exe", reg.REG_SZ)
        )
        assert not sources.machine_policy_allowed(source)


@pytest.mark.asyncio
async def test_ocr_wait_is_limited_to_the_observation_period(monkeypatch):
    from app.execution_session.child_session import startup_observer as observer
    from app.utils.common.process import manager

    target = manager.ProcessInfo(pid=1)
    monkeypatch.setattr(observer, "_observing", lambda: False)
    monkeypatch.setattr(
        manager, "_find_ready_window", lambda target: pytest.fail("manual desktop")
    )
    assert await observer.wait_game_visible(target)
    monkeypatch.setattr(observer, "_observing", lambda: True)
    monkeypatch.setattr(manager, "_find_ready_window", lambda target: 27)
    times = iter([0, 1, 2, 3])
    monkeypatch.setattr(
        observer, "time", SimpleNamespace(monotonic=lambda: next(times))
    )
    monkeypatch.setattr(observer, "_clear", lambda hwnd: False)
    assert not await observer.wait_game_visible(target)
    monkeypatch.setattr(observer, "time", SimpleNamespace(monotonic=lambda: 0))
    state = iter([False, True, True])
    monkeypatch.setattr(observer, "_clear", lambda hwnd: next(state))
    assert await observer.wait_game_visible(target)
