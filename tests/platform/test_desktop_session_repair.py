"""分身连接取消或写入失败时恢复已更改的 Windows 设置。"""

import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, nullcontext
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="需要 Windows 事件")


@pytest.mark.parametrize(
    ("result", "disabled", "home"),
    [
        ("cancel", True, True),
        ("concurrent", True, True),
        ("cancel_during_write", True, True),
        ("failure", True, False),
        ("commit", True, False),
        ("commit", False, False),
    ],
)
def test_repair_restores_configuration_when_connection_is_not_confirmed(
    monkeypatch, result, disabled, home
):
    from app.execution_session.child_session import repair

    events = repair.win32event
    name = rf"Local\AUTO-MAS-repair-test-{uuid4().hex}"
    rdp = {repair.RDP_DENY: (1, repair.winreg.REG_DWORD)}
    child_enabled = False
    service = repair.win32service
    original_start_type = (
        service.SERVICE_DISABLED if disabled else service.SERVICE_AUTO_START
    )
    service_start_type = original_start_type
    service_state = service.SERVICE_STOPPED
    change_log = []
    opened = []
    closed = []

    def write_rdp(_key, value_name, _reserved, kind, value):
        rdp[value_name] = value, kind
        change_log.append(("rdp", value))
        if value == 0 and result == "cancel_during_write":
            events.SetEvent(cancel)

    def set_child(*, enabled):
        nonlocal child_enabled
        if enabled and result == "failure":
            raise OSError("child session enable failed")
        child_enabled = enabled
        change_log.append(("child", enabled))

    def set_start_type(_service, _service_type, start_type, *_):
        nonlocal service_start_type
        assert disabled
        service_start_type = start_type

    def start_service(*_):
        nonlocal service_state
        assert service_start_type == (
            service.SERVICE_DEMAND_START if disabled else original_start_type
        )
        service_state = service.SERVICE_RUNNING
        change_log.append(("start",))

    listener_probes = []
    listener_ready = False

    def listening(port):
        nonlocal listener_ready
        # 服务已运行，端口要再过两次探测才开始监听。
        assert service_state == service.SERVICE_RUNNING
        listener_probes.append(port)
        listener_ready = len(listener_probes) >= 3
        return listener_ready

    def stop_service(_service, control):
        nonlocal service_state
        assert control == service.SERVICE_CONTROL_STOP
        service_state = service.SERVICE_STOPPED

    changes = frozenset(
        {
            "rdp_local_disabled",
            "child_enabled",
            "term_service_disabled" if disabled else "term_service_stopped",
        }
    )
    checks = [{"code": code, "ok": False, "required": True} for code in changes] + [
        {"code": "rdp_listener", "ok": False, "required": not home}
    ]
    monkeypatch.setattr(repair, "IS_ELEVATED", True)
    monkeypatch.setattr(
        repair,
        "probe",
        lambda **_: (
            [
                {**row, "ok": True}
                if service_state == service.SERVICE_RUNNING
                and child_enabled
                and listener_ready
                else row
                for row in checks
            ],
            3389,
        ),
    )
    monkeypatch.setattr(repair.pending_reboot, "load_record", lambda: None)
    monkeypatch.setattr(service, "OpenSCManager", lambda *_: opened.append(1) or 1)
    monkeypatch.setattr(service, "OpenService", lambda *_: opened.append(2) or 2)
    monkeypatch.setattr(service, "CloseServiceHandle", closed.append)
    monkeypatch.setattr(
        service, "QueryServiceConfig", lambda _: (0, service_start_type)
    )
    monkeypatch.setattr(service, "QueryServiceStatus", lambda _: (0, service_state))
    monkeypatch.setattr(service, "ChangeServiceConfig", set_start_type)
    monkeypatch.setattr(service, "StartService", start_service)
    # 此用例只关心配置/取消；单独的跨平台事务用例验证服务实例取证。
    identity = {"servicePid": 10, "serviceCreatedUs": 20}
    monkeypatch.setattr(
        repair,
        "_ServiceStart",
        lambda *_: SimpleNamespace(instance=identity, observe=lambda: None),
    )
    monkeypatch.setattr(repair, "_service_instance", lambda _: identity)
    monkeypatch.setattr(service, "ControlService", stop_service)
    monkeypatch.setattr(repair, "_rdp_listening", listening)
    monkeypatch.setattr(repair.winreg, "OpenKey", lambda *_: nullcontext(rdp))
    monkeypatch.setattr(repair.winreg, "QueryValueEx", lambda key, value: key[value])
    monkeypatch.setattr(repair.winreg, "SetValueEx", write_rdp)
    monkeypatch.setattr(repair, "child_sessions_enabled", lambda: child_enabled)
    monkeypatch.setattr(repair, "set_child_sessions_enabled", set_child)
    create_mutex = events.CreateMutex
    monkeypatch.setattr(
        events, "CreateMutex", lambda attrs, owner, _: create_mutex(attrs, owner, name)
    )
    wait = events.WaitForMultipleObjects

    def respond(handles, wait_all, timeout):
        if timeout == repair.DECISION_TIMEOUT_MS:
            if result == "concurrent":
                # 用户在本次写入后改了类型与值；保留它，同时继续恢复另两项。
                rdp[repair.RDP_DENY] = ("changed elsewhere", repair.winreg.REG_SZ)
            events.SetEvent(commit if result == "commit" else cancel)
        return wait(handles, wait_all, timeout)

    monkeypatch.setattr(events, "WaitForMultipleObjects", respond)
    with ExitStack() as handles:
        ready, commit, cancel = (
            handles.enter_context(
                repair.handle_scope(
                    events.CreateEvent(None, True, False, name + suffix)
                )
            )
            for suffix in ("-ready", "-commit", "-cancel")
        )
        if result == "concurrent":
            with pytest.raises(repair.RepairError, match="environment_restore_failed"):
                repair._run(os.getpid(), name, changes)
        elif result in {"failure", "cancel_during_write"}:
            assert repair._run(os.getpid(), name, changes) == repair.ROLLED_BACK
        else:
            assert repair._run(os.getpid(), name, changes) == (
                0 if result == "commit" else repair.ROLLED_BACK
            )
            assert events.WaitForSingleObject(ready, 0) == events.WAIT_OBJECT_0

    assert sorted(opened) == sorted(closed) and closed
    if result == "cancel_during_write":
        assert change_log == [("rdp", 0), ("rdp", 1)]
        assert service_start_type == original_start_type
        assert service_state == service.SERVICE_STOPPED and not child_enabled
        return

    # 服务启动前就已允许连接。
    assert change_log[:2] == [("rdp", 0), ("start",)]
    # 复检前等到端口真正监听，家庭版也一样等。
    assert set(listener_probes) == (set() if result == "failure" else {3389})
    assert listener_ready is (result != "failure")
    assert rdp[repair.RDP_DENY] == (
        ("changed elsewhere", repair.winreg.REG_SZ)
        if result == "concurrent"
        else (0 if result == "commit" else 1, repair.winreg.REG_DWORD)
    )
    assert child_enabled is (result == "commit")
    assert service_start_type == (
        service.SERVICE_DEMAND_START
        if disabled and result == "commit"
        else original_start_type
    )
    assert service_state == (
        service.SERVICE_RUNNING if result == "commit" else service.SERVICE_STOPPED
    )


def test_view_host_close_after_disconnect_has_no_numeric_logoff_authority(
    tmp_path, monkeypatch
):
    from unittest.mock import Mock

    from app.execution_session.child_session import host

    reports = []
    logoff = Mock()

    def close_viewer():
        raise host.comtypes.COMError(-1, "ActiveX is already disconnected", None)

    instance = host.Host(tmp_path)
    instance.report = lambda event, **fields: reports.append((event, fields))
    instance.session_id = 42
    instance.viewer = SimpleNamespace(close=close_viewer)
    monkeypatch.setattr(host, "logoff_ready_session", logoff)

    instance.report_viewer("state", state="disconnected", code="connect_timeout")
    instance.command({"action": "close", "logoff": True, "orphanedSessionId": 43})

    logoff.assert_not_called()
    assert reports[-1] == ("state", {"state": "idle"})


@pytest.mark.parametrize("passes_recheck", [True, False])
def test_environment_repair_finishes_before_connection(
    tmp_path, monkeypatch, passes_recheck
):
    from app.execution_session.child_session import host

    reports = []
    applied = False
    committed = False

    def probe(*, include_account=True):
        rows = [
            {
                "code": "child_enabled",
                "required": True,
                "ok": applied and passes_recheck,
            }
        ]
        if include_account:
            rows.extend(
                [
                    {"code": "credssp_ready", "required": False, "ok": False},
                    {"code": "account_source_local", "required": False, "ok": True},
                ]
            )
        return rows, 3389

    def apply(changes):
        nonlocal applied
        assert changes == {"child_enabled"}
        applied = True

    def finish(*, commit):
        nonlocal applied, committed
        committed = commit
        applied = commit

    def viewer(**options):
        assert applied and committed

        def open_viewer(credential):
            assert credential is None
            options["report"]("state", state="connected", sessionId=42)

        return SimpleNamespace(parent_session=1, open=open_viewer, close=lambda: None)

    monkeypatch.setattr(host, "probe", probe)
    monkeypatch.setattr(host, "pending_status", lambda *_: None)
    monkeypatch.setattr(host, "accepted_reboot_record", lambda _: None)
    monkeypatch.setattr(host, "child_session", lambda: None)
    monkeypatch.setattr(
        host,
        "EnvironmentRepair",
        lambda *_: SimpleNamespace(start=apply, finish=finish),
    )
    monkeypatch.setattr(
        host.credentials, "current_identity", lambda: ("account", "sid")
    )
    monkeypatch.setattr(host, "RdpViewer", viewer)
    instance = host.Host(tmp_path)
    instance.report_environment = lambda _: None
    instance.report = lambda event, **fields: reports.append((event, fields))

    instance.command({"action": "connect"})
    assert reports[-1] == ("state", {"state": "idle", "code": "environment_blocked"})
    assert not applied
    if passes_recheck:
        instance.command({"action": "repair", "approvedRepairs": ["child_enabled"]})
        assert reports[-1] == ("repair_finished", {})
        diagnostics_checks = next(
            fields["checks"]
            for event, fields in reversed(reports)
            if event == "diagnostics"
        )
        assert {row["code"] for row in diagnostics_checks} >= {
            "child_enabled",
            "credssp_ready",
            "account_source_local",
        }
        instance.command(
            {
                "action": "connect",
                "mode": "proxy",
                "resolution": "1080p",
                "owner": "1",
                "bounds": [0, 0, 100, 100],
            }
        )
        assert reports[-1] == ("state", {"state": "connected", "sessionId": 42})
        assert not (tmp_path / "config" / "setting.yaml").exists()
    else:
        with pytest.raises(host.RepairError, match="environment_recheck_failed"):
            instance.command({"action": "repair", "approvedRepairs": ["child_enabled"]})
    instance.command({"action": "close"})
    assert applied is passes_recheck


@pytest.mark.parametrize("passes_recheck", [True, False])
def test_repair_command_decides_while_probe_log_is_blocked(
    tmp_path, monkeypatch, passes_recheck
):
    from app.execution_session.child_session import host

    entered, release = Event(), Event()
    decision = []

    def sink(event, **_):
        if event == "repair_probe_finished":
            entered.set()
            release.wait()

    def probe(*, include_account=True):
        return (
            [
                {
                    "code": "child_enabled",
                    "required": True,
                    "ok": not include_account and passes_recheck,
                }
            ],
            3389,
        )

    monkeypatch.setattr(host, "DesktopLog", lambda *_, **__: sink)
    monkeypatch.setattr(host, "probe", probe)
    monkeypatch.setattr(host, "pending_status", lambda *_: None)
    monkeypatch.setattr(host, "accepted_reboot_record", lambda _: None)
    monkeypatch.setattr(
        host,
        "EnvironmentRepair",
        lambda _: SimpleNamespace(
            start=lambda _: None, finish=lambda *, commit: decision.append(commit)
        ),
    )
    instance = host.Host(tmp_path)
    with ThreadPoolExecutor(max_workers=1) as executor:
        result = executor.submit(
            instance.command, {"action": "repair", "approvedRepairs": ["child_enabled"]}
        )
        try:
            assert entered.wait(3)
            if passes_recheck:
                assert result.result(timeout=3) is None
            else:
                with pytest.raises(
                    host.RepairError, match="environment_recheck_failed"
                ):
                    result.result(timeout=3)
            assert decision == [passes_recheck]
        finally:
            release.set()


@pytest.mark.parametrize(
    ("status", "code"),
    [
        ("pending_reboot", "environment_reboot_required"),
        ("reboot_recheck_failed", "environment_reboot_recheck_failed"),
        ("repair_interrupted", "environment_repair_interrupted"),
    ],
)
def test_waiting_windows_reboot_blocks_retry_and_connect(
    tmp_path, monkeypatch, status, code
):
    from app.execution_session.child_session import host

    reports = []
    checks = [{"code": "rdp_listener", "required": True, "ok": False}]
    pending = {"status": status, "recordId": "sample"}
    instance = host.Host(tmp_path)
    instance.report_environment = lambda _: None
    instance.report = lambda event, **fields: reports.append((event, fields))
    monkeypatch.setattr(host, "probe", lambda **_: (checks, 3389))
    monkeypatch.setattr(host, "pending_status", lambda *_: pending)
    instance.command({"action": "check"})
    assert reports[-1] == (
        "diagnostics",
        {"checks": checks, "repairs": [], "pendingReboot": pending},
    )
    instance.command({"action": "repair", "approvedRepairs": ["rdp_local_disabled"]})
    assert reports[-1] == ("repair_finished", {"code": code, "pendingReboot": pending})
    instance.command({"action": "connect"})
    assert reports[-1] == ("state", {"state": "idle", "code": code})


def test_retired_record_does_not_allow_connection_but_can_start_a_new_repair(
    tmp_path, monkeypatch
):
    from app.execution_session.child_session import host

    reports = []
    repair_calls = []
    initial = [{"code": "rdp_local_disabled", "required": True, "ok": False}]
    refreshed = [{"code": "rdp_policy", "required": True, "ok": True}]
    record_id = "b" * 32
    instance = host.Host(tmp_path)
    instance.report_environment = lambda _: None
    instance.report = lambda event, **fields: reports.append((event, fields))
    monkeypatch.setattr(host, "pending_status", lambda *_: None)
    monkeypatch.setattr(host, "accepted_reboot_record", lambda _: record_id)
    monkeypatch.setattr(
        host, "probe", lambda **_: (refreshed if repair_calls else initial, 3389)
    )
    monkeypatch.setattr(
        host,
        "EnvironmentRepair",
        lambda *_: SimpleNamespace(
            start=lambda changes, **options: repair_calls.append((changes, options)),
            finish=lambda **_: "committed",
        ),
    )
    instance.command({"action": "connect"})
    assert reports[-1] == ("state", {"state": "idle", "code": "environment_blocked"})
    instance.command({"action": "repair", "approvedRepairs": ["rdp_local_disabled"]})
    assert reports[-1] == ("repair_finished", {})
    assert repair_calls == [
        ({"rdp_local_disabled"}, {"allow_preserve": False, "resolved_id": record_id})
    ]


@pytest.mark.parametrize("password_valid", [True, False])
def test_home_connection_failure_keeps_only_verified_credentials(
    tmp_path, monkeypatch, password_valid
):
    from app.execution_session.child_session import host

    reports = []

    def validate(_):
        if not password_valid:
            raise host.credentials.CredentialError("password_invalid")

    def viewer(**options):
        def open_viewer(_):
            options["report"](
                "state",
                state="disconnected",
                code="rdp_disconnected",
                nativeCodes=(516, 0),
            )

        return SimpleNamespace(parent_session=1, open=open_viewer)

    monkeypatch.setattr(
        host,
        "probe",
        lambda: (
            [{"code": "home_edition", "ok": True, "required": False, "value": "Core"}],
            3389,
        ),
    )
    monkeypatch.setattr(host, "child_session", lambda: None)
    monkeypatch.setattr(host, "RdpViewer", viewer)
    monkeypatch.setattr(
        host.credentials, "current_identity", lambda: ("account", "sid")
    )
    monkeypatch.setattr(host.credentials, "validate", validate)
    instance = host.Host(tmp_path)
    instance.report_environment = lambda _: None
    instance.report = lambda event, **fields: reports.append((event, fields))
    command = {
        "action": "connect",
        "mode": "proxy",
        "resolution": "1080p",
        "owner": "1",
        "bounds": [0, 0, 100, 100],
        "password": "test-password",
    }

    if password_valid:
        instance.command(command)
        assert ("credential_verified", {}) in reports
        assert "test-password" not in str(reports)
        assert reports[-1][1]["code"] == "rdp_home_compatibility"
    else:
        with pytest.raises(host.credentials.CredentialError, match="password_invalid"):
            instance.command(command)
        assert all(event != "credential_verified" for event, _ in reports)
        assert instance.viewer is None


@pytest.mark.parametrize("saved_password", [False, True])
def test_automatic_connection_keeps_password_prompt_available(
    tmp_path, monkeypatch, saved_password
):
    import win32security
    from pywintypes import error
    from winerror import ERROR_LOGON_FAILURE

    from app.execution_session.child_session import host

    def reject_outdated_password(*_):
        assert saved_password
        raise error(ERROR_LOGON_FAILURE, "LogonUser", "Login failed")

    def viewer(**options):
        def open_viewer(credential):
            assert credential is None
            options["report"](
                "state",
                state="disconnected",
                code="rdp_disconnected",
                nativeCodes=(8455, 0),  # SSL_ERR_FRESH_CRED_REQUIRED_BY_SERVER
            )

        return SimpleNamespace(parent_session=1, open=open_viewer)

    reports = []
    instance = host.Host(tmp_path)
    instance.report_environment = lambda _: None
    instance.report = lambda event, **fields: reports.append((event, fields))
    monkeypatch.setattr(host, "probe", lambda: ([], 3389))
    monkeypatch.setattr(host, "child_session", lambda: None)
    monkeypatch.setattr(host, "recent_failure", lambda *_, **__: None)
    monkeypatch.setattr(host, "RdpViewer", viewer)
    monkeypatch.setattr(
        host.credentials, "current_identity", lambda: ("account", "sid")
    )
    monkeypatch.setattr(
        host.credentials, "protect", lambda *_, **__: bytearray(b"outdated")
    )
    monkeypatch.setattr(win32security, "LogonUser", reject_outdated_password)

    instance.command(
        {
            "action": "connect",
            "savedLogin": {"account": "AA=="} if saved_password else {},
            "mode": "proxy",
            "resolution": "1080p",
            "owner": "1",
            "bounds": [0, 0, 100, 100],
        }
    )

    assert reports[-1][1]["code"] == "rdp_authentication_failed"
    assert all(event != "credential_verified" for event, _ in reports)


def test_security_event_matches_current_local_rdp_attempt():
    from datetime import UTC, datetime

    from app.execution_session.child_session.logon_events import matching_failure

    xml = """<Event xmlns="http://schemas.microsoft.com/win/2004/08/events/event">
      <System><TimeCreated SystemTime="2026-11-16T16:20:04.1234567Z"/></System>
      <EventData>
        <Data Name="TargetUserSid">S-1-0-0</Data>
        <Data Name="TargetUserName">desktop-user</Data>
        <Data Name="TargetDomainName">test-pc</Data>
        <Data Name="LogonType">3</Data>
        <Data Name="IpAddress">::ffff:127.0.0.1</Data>
        <Data Name="Status">0xc000006d</Data>
        <Data Name="SubStatus">0xc000006a</Data>
      </EventData></Event>"""
    start = datetime(2026, 11, 16, 16, 20, 4, tzinfo=UTC)
    account = r"test-pc\desktop-user"
    sid = "S-1-5-21-42"
    assert matching_failure(xml, start, account, sid, remote=True) == {
        "time": "2026-11-16T16:20:04.123456+00:00",
        "status": "0xC000006D",
        "substatus": "0xC000006A",
    }
    assert (
        matching_failure(xml, start.replace(second=5), account, sid, remote=True)
        is None
    )
    assert matching_failure(xml, start, r"test-pc\other-user", sid, remote=True) is None
    assert (
        matching_failure(
            xml.replace("::ffff:127.0.0.1", "192.0.2.10"),
            start,
            account,
            sid,
            remote=True,
        )
        is None
    )


@pytest.mark.parametrize("fail_rollback", [False, True])
def test_failed_restore_reparks_same_attachment_and_retries_unconfirmed_state(
    fail_rollback,
):
    from app.execution_session.child_session.viewer import RdpViewer

    viewer = RdpViewer(
        port=0,
        size=(1920, 1080),
        owner=None,
        bounds=(0, 0, 800, 450),
        report=lambda *a, **k: None,
        tick=lambda: None,
        on_connected=lambda: None,
    )
    viewer.owner = 10
    viewer.iconic = lambda hwnd: False
    viewer.show = lambda *args: None
    parked = []

    def embed(value, *, force=False):
        viewer.embedded = value

    def position(bounds):
        assert viewer.embedded
        raise OSError("position")

    def park():
        parked.append(True)
        if fail_rollback and len(parked) == 1:
            raise OSError("park")
        viewer.embedded = False

    viewer._embed = embed
    viewer.position = position
    viewer._park = park
    with pytest.raises(OSError):
        viewer.set_window_state("visible")
    assert parked and not viewer.embedded
    viewer.set_window_state("hidden")
    assert len(parked) == (2 if fail_rollback else 1)
    viewer.position = lambda bounds: None
    viewer.set_window_state("visible")
    assert viewer.embedded and viewer.window_state == "visible"


def test_preview_recovers_behind_chromium_without_pointer_input(monkeypatch):
    from app.execution_session.child_session import viewer as module

    viewer = module.RdpViewer(
        port=0,
        size=(1920, 1080),
        owner=None,
        bounds=(0, 0, 800, 450),
        report=lambda *args, **kwargs: None,
        tick=lambda: None,
        on_connected=lambda: None,
    )
    viewer.owner, viewer.preview, viewer.host = 10, 11, 12
    viewer.embedded = True
    viewer.window_state = "visible"
    viewer.phase = "connected"
    order = [13, 11]
    redraws = []

    def window_class(hwnd, name, size):
        name.value = "Chrome_RenderWidgetHostHWND"
        return len(name.value)

    def move(hwnd, after, x, y, width, height, flags):
        assert flags & module.SWP_NOACTIVATE
        order.remove(hwnd)
        order.insert(0, hwnd)
        return True

    def get_message(pointer, *args):
        pointer._obj.message = module.WM_TIMER
        pointer._obj.wParam = viewer.thread_timer
        return 1

    functions = {
        "GetMessageW": get_message,
        "GetWindow": lambda hwnd, _: 13 if order[0] == 13 else None,
        "GetClassNameW": window_class,
        "GetForegroundWindow": lambda: 99,
        "RedrawWindow": lambda hwnd, *_: redraws.append(hwnd) or True,
    }
    monkeypatch.setattr(
        module, "bind", lambda dll, name, *args: functions.get(name, lambda *args: 0)
    )
    viewer.move = move
    viewer.tick = lambda: viewer.sample_input()
    ticks = iter([False, False, True])
    viewer.pump_until(lambda: next(ticks))
    assert order == [11, 13]
    assert redraws == [viewer.host]


def test_parked_preview_can_change_windows_without_reconnecting(monkeypatch):
    from unittest.mock import Mock

    # Fake HWNDs are deliberate: keep this attachment test off the real desktop.
    monkeypatch.setattr(
        "app.execution_session.child_session.viewer._preview_owner",
        lambda _hwnd: Mock(),
    )
    from app.execution_session.child_session.viewer import RdpViewer

    viewer = RdpViewer(
        port=0,
        size=(1920, 1080),
        owner=None,
        bounds=(0, 0, 800, 450),
        report=lambda *args, **kwargs: None,
        tick=lambda: None,
        on_connected=lambda: None,
    )
    changes = []
    monkeypatch.setattr(viewer, "iconic", lambda hwnd: False)
    monkeypatch.setattr(viewer, "show", lambda *args: None)
    monkeypatch.setattr(viewer, "_embed", lambda value: changes.append(viewer.owner))
    monkeypatch.setattr(viewer, "position", lambda bounds: changes.append(bounds))
    monkeypatch.setattr(viewer, "_park", lambda: changes.append("park"))
    assert viewer.window_state == "hidden" and not viewer.embedded
    viewer.attach(10, (1, 2, 640, 360))
    viewer.attach(20, (2, 3, 800, 450))
    viewer.set_window_state("minimized")
    assert changes[-1] == "park"
    viewer.detach()
    viewer.set_window_state("visible")
    assert viewer.owner is None and viewer.window_state == "hidden"
    assert changes == [
        10,
        (1, 2, 640, 360),
        "park",
        20,
        (2, 3, 800, 450),
        "park",
        "park",
    ]


@pytest.mark.asyncio
async def test_duplex_worker_pipe_handles_large_frames_in_both_directions():
    import asyncio

    from app.execution_session.child_session.launcher import (
        connect_executor_pipe,
        create_executor_pipe,
    )
    from app.execution_session.child_session.stream import PipeStream
    from app.execution_session.protocol import encode, receive

    name, server = create_executor_pipe()
    with ExitStack() as stack:
        stack.callback(server.Close)
        client = connect_executor_pipe(name, os.getpid())
        stack.callback(client.Close)
        left, right = PipeStream(server), PipeStream(client)

        async def exchange(stream, tag):
            stream.write(encode({"type": tag, "data": tag * 180000}))
            stream.write(encode({"type": "done"}))
            await stream.drain()

        async with asyncio.timeout(5):
            one, two, *_ = await asyncio.gather(
                receive(left),
                receive(right),
                exchange(left, "甲"),
                exchange(right, "乙"),
            )
            assert one["data"] == "乙" * 180000 and two["data"] == "甲" * 180000
            assert await receive(left) == await receive(right) == {"type": "done"}


def test_repair_result_logs_information_without_undo_record_id(tmp_path, capsys):
    from app.execution_session.child_session import host

    instance = host.Host(tmp_path)
    pending = {
        "recordId": uuid4().hex,
        "status": "pending_reboot",
        "reason": "lsm_access_denied",
        "changes": ["rdp_local_disabled"],
    }
    instance.report("repair_finished", pendingReboot=pending)
    assert json.loads(capsys.readouterr().out)["pendingReboot"] == pending
    line = (
        (tmp_path / "debug" / "desktop-session" / "host.log")
        .read_text()
        .splitlines()[-1]
    )
    assert pending["recordId"] not in line
    assert json.loads(line.split(" ", 2)[-1])["pendingReboot"] == {
        key: pending[key] for key in ("status", "reason", "changes")
    }


@pytest.mark.parametrize(
    "process_gone,window_gone,expected",
    [(False, False, False), (True, False, True), (False, True, True)],
)
def test_preview_watches_only_its_attached_owner(
    monkeypatch, process_gone, window_gone, expected
):
    from app.execution_session.child_session import viewer as module

    class ProcessHandle:
        pass

    instance = object.__new__(module.RdpViewer)
    instance.owner = 42
    instance.owner_process = None
    assert (
        not instance.owner_exited()
    )  # headless execution is still owned by the backend
    original = instance.owner_process = ProcessHandle()

    def wait(handle, timeout):
        assert handle is original and timeout == 0
        return (
            module.win32event.WAIT_OBJECT_0
            if process_gone
            else module.win32event.WAIT_TIMEOUT
        )

    monkeypatch.setattr(module.win32event, "WaitForSingleObject", wait)
    monkeypatch.setattr(
        module, "bind", lambda *args: lambda hwnd: hwnd == 42 and not window_gone
    )
    assert instance.owner_exited() == expected


def test_late_detach_from_old_window_preserves_current_view(monkeypatch):
    from unittest.mock import Mock

    from app.execution_session.child_session.host import Host

    instance = object.__new__(Host)
    instance.viewer = Mock(attachment_id="new-window")
    instance.report = Mock()
    instance.command({"action": "detach", "attachmentId": "old-window"})
    instance.viewer.detach.assert_not_called()
    instance.report.assert_called_once_with("view_ok", applied=False)
    for action in ("detach", "window", "volume", "bounds"):
        instance.report.reset_mock()
        instance.command({"action": action})
        instance.report.assert_called_once_with("view_ok", applied=False)
    instance.viewer.detach.assert_not_called()
    instance.command({"action": "detach", "attachmentId": "new-window"})
    instance.viewer.detach.assert_called_once()
    assert instance.viewer.attachment_id is None


def test_takeover_precedes_auth_and_rechecks_child(tmp_path, monkeypatch):
    from app.execution_session.child_session import host

    children = iter([7, 7, 8])
    checked = []
    reports = []
    monkeypatch.setattr(host, "child_session", lambda: next(children))
    monkeypatch.setattr(host.credentials, "current_identity", lambda: ("user", "sid"))
    monkeypatch.setattr(host.credentials, "validate", lambda _: checked.append(True))
    instance = host.Host(tmp_path)
    instance.report = lambda event, **fields: reports.append(fields)
    instance.connect({}, "test-only", 3389)
    assert reports[-1]["code"] == "existing_child_session"
    assert reports[-1]["existingSessionId"] == 7
    assert not checked
    instance.connect({"adoptSessionId": 7}, "test-only", 3389)
    assert checked == [True]
    assert reports[-1]["code"] == "session_changed"
    assert instance.viewer is None
