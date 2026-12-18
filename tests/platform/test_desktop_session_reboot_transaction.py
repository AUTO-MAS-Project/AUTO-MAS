"""实际提权修复代码使用内存 Win32 替身，不访问主机服务或端口。"""

import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from threading import Event
from types import ModuleType, SimpleNamespace

import pytest

from app.execution_session.child_session import pending_reboot as pending

_PLAN = frozenset({"rdp_local_disabled", "child_enabled", "term_service_disabled"})
_POLICY = {"code": "rdp_policy", "ok": True, "required": True, "value": "local"}
_LOCAL_RDP = pending.Change("rdp_local_disabled", 1, 0)


def failed(*codes):
    return [{"code": code, "ok": False, "required": True} for code in codes]


@pytest.fixture
def helper(monkeypatch):
    def module(name, **values):
        fake = ModuleType(name)
        fake.__dict__.update(values)
        monkeypatch.setitem(sys.modules, name, fake)
        return fake

    state = SimpleNamespace(
        rdp=(1, 4),
        child=False,
        start_type=4,
        service_state=1,
        start_result=4,
        decision="-commit",
        stops=0,
        ready=False,
        pid=123,
        created=1000.25,
        process_type=16,
        checkpoint=0,
        clock=1000.0,
        wall_offset=0,
    )
    store = {}
    prefix = str(pending.__package__)
    module("pywintypes", error=type("Win32Error", (Exception,), {}))
    module("win32api", OpenProcess=lambda *_: "parent")
    module("win32con", SYNCHRONIZE=1)
    module(
        "win32event",
        WAIT_TIMEOUT=258,
        WAIT_OBJECT_0=0,
        EVENT_MODIFY_STATE=2,
        OpenEvent=lambda _, enabled, name: name,
        SetEvent=lambda _: setattr(state, "ready", True),
        WaitForMultipleObjects=lambda handles, _, timeout: (
            next(
                index
                for index, handle in enumerate(handles)
                if handle.endswith(state.decision)
            )
            if timeout
            else 258
        ),
    )
    module("win32process")
    module("win32security")
    module("winerror", ERROR_SERVICE_ALREADY_RUNNING=1056)
    module("win32com.shell", shell=object(), shellcon=object())
    module(
        "win32service",
        SERVICE_CHANGE_CONFIG=2,
        SERVICE_QUERY_CONFIG=1,
        SERVICE_QUERY_STATUS=4,
        SERVICE_START=16,
        SERVICE_STOP=32,
        SC_MANAGER_CONNECT=1,
        SERVICE_CONTROL_STOP=1,
        SERVICE_STOPPED=1,
        SERVICE_START_PENDING=2,
        SERVICE_STOP_PENDING=3,
        SERVICE_RUNNING=4,
        SERVICE_WIN32_OWN_PROCESS=16,
        SERVICE_DEMAND_START=3,
        SERVICE_DISABLED=4,
        SERVICE_NO_CHANGE=0xFFFFFFFF,
        OpenSCManager=lambda *_: object(),
        OpenService=lambda *_: object(),
        CloseServiceHandle=lambda *_: None,
        QueryServiceConfig=lambda _: (0, state.start_type),
        QueryServiceStatus=lambda _: (0, state.service_state),
        QueryServiceStatusEx=lambda _: {
            "ServiceType": state.process_type,
            "CurrentState": state.service_state,
            "ProcessId": state.pid,
            "CheckPoint": state.checkpoint,
        },
        ChangeServiceConfig=lambda _, _unused, value, *rest: setattr(
            state, "start_type", value
        ),
        StartService=lambda *_: (
            setattr(state, "service_state", state.start_result),
            setattr(state, "clock", state.clock + 0.5),
        ),
        ControlService=lambda *_: (
            setattr(state, "service_state", 1),
            setattr(state, "stops", state.stops + 1),
        ),
    )
    module(
        "winreg",
        HKEY_LOCAL_MACHINE=object(),
        KEY_READ=1,
        KEY_QUERY_VALUE=1,
        KEY_SET_VALUE=2,
        KEY_WOW64_64KEY=256,
        REG_DWORD=4,
        OpenKey=lambda _, path, *args: nullcontext(SimpleNamespace(path=path)),
        QueryValueEx=lambda _key, _name: state.rdp,
        SetValueEx=lambda _, name, reserved, kind, value: setattr(
            state, "rdp", (value, kind)
        ),
        FlushKey=lambda _: None,
    )
    module(prefix + ".credssp", PolicyError=type("PolicyError", (Exception,), {}))
    module(prefix + ".credentials", current_identity=lambda: ("account", "sid"))
    module(
        prefix + ".environment",
        RDP_DENY="fDenyTSConnections",
        TERM_SERVER="term-server",
        probe=lambda **_: ([], 3389),
        repair_plan=lambda checks: _PLAN & pending.failed_required(checks),
    )
    module(
        prefix + ".native",
        child_sessions_enabled=lambda: state.child,
        set_child_sessions_enabled=lambda *, enabled: setattr(state, "child", enabled),
        handle_scope=nullcontext,
        precise_utc_us=lambda: int(state.clock * 1_000_000) + state.wall_offset,
    )
    module("app.utils.windows.host", IS_ELEVATED=True)
    name = prefix + "._repair_test"
    spec = spec_from_file_location(name, Path(pending.__file__).with_name("repair.py"))
    assert spec is not None and spec.loader is not None
    repair = module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, repair)
    spec.loader.exec_module(repair)
    repair.psutil = SimpleNamespace(
        Process=lambda pid: SimpleNamespace(create_time=lambda: state.created),
        Error=OSError,
    )
    repair._machine_lock = lambda: nullcontext(True)
    repair.READY_WAIT_SECONDS = 0
    repair.time = SimpleNamespace(
        monotonic=time.monotonic,
        monotonic_ns=lambda: int(state.clock * 1_000_000_000),
        sleep=lambda _: None,
    )

    def delete(path, *, durable):
        for key in list(store):
            if key[0] == path:
                del store[key]

    monkeypatch.setattr(
        pending,
        "_create",
        lambda path, **_: SimpleNamespace(path=path, Close=lambda: None),
    )
    monkeypatch.setattr(pending, "_assert_admin_key", lambda _: None)
    monkeypatch.setattr(pending, "_read", lambda path, name: store.get((path, name)))
    monkeypatch.setattr(
        pending,
        "_set",
        lambda key, name, value, **_: store.__setitem__((key.path, name), value),
    )
    monkeypatch.setattr(pending, "_delete", delete)
    monkeypatch.setattr(pending, "clear_unwritten_keys", lambda: None)
    monkeypatch.setattr(pending, "lsm_baseline", lambda: 100)
    return repair, state, store


@pytest.mark.parametrize(
    ("service_state", "failures", "lsm", "update", "reason"),
    [
        (4, ("rdp_listener",), 101, None, "lsm_access_denied"),
        (4, ("rdp_listener",), None, "cbs", "windows_pending_reboot"),
        (
            2,
            ("rdp_listener", "term_service_not_running"),
            None,
            None,
            "term_service_pending",
        ),
        (3, ("term_service_not_running",), None, None, "term_service_pending"),
    ],
)
def test_elevated_helper_preserves_verified_writes(
    helper, monkeypatch, service_state, failures, lsm, update, reason
):
    repair, state, _ = helper
    state.start_result, state.decision = service_state, "-preserve"
    checks = iter([failed(*_PLAN), [_POLICY, *failed(*failures)]])
    repair.probe = lambda **_: (next(checks), 3389)
    monkeypatch.setattr(pending, "recent_lsm_access_denied", lambda *_: lsm)
    monkeypatch.setattr(pending, "windows_update_pending", lambda: update)
    assert (
        repair._run(1, "test", _PLAN, allow_preserve=True)
        == repair.PRESERVED_PENDING_REBOOT
    )
    assert state.child and state.rdp == (0, 4) and state.start_type == 3 and state.ready
    record = pending.load_record()
    assert record is not None and record.reason == reason and pending.same_boot(record)


@pytest.mark.parametrize(
    "decision",
    ["cancel", "unapproved", "missing_evidence", "journal_failure", "healthy"],
)
def test_elevated_helper_supports_normal_commit_and_rollback(
    helper, monkeypatch, decision
):
    repair, state, _ = helper
    opt_in = decision in {"missing_evidence", "journal_failure"}
    state.decision = (
        "-cancel" if decision == "cancel" else "-preserve" if opt_in else "-commit"
    )
    checks = iter(
        [
            failed(*_PLAN),
            [_POLICY] if decision == "healthy" else [_POLICY, *failed("rdp_listener")],
        ]
    )
    repair.probe = lambda **_: (next(checks), 3389)
    monkeypatch.setattr(
        pending,
        "recent_lsm_access_denied",
        lambda *_: 101 if decision == "journal_failure" else None,
    )
    monkeypatch.setattr(pending, "windows_update_pending", lambda: None)
    if decision == "journal_failure":

        def denied(*_):
            raise OSError("cannot save marker")

        monkeypatch.setattr(pending, "save", denied)
    outcome = repair._run(1, "test", _PLAN, allow_preserve=opt_in)
    assert pending.load_record() is None
    if decision == "healthy":
        assert outcome == 0 and state.child and state.rdp == (0, 4)
    else:
        assert outcome == repair.ROLLED_BACK and not state.child and state.rdp == (1, 4)
        assert state.start_type == 4 and state.service_state == 1


@pytest.mark.parametrize("opt_in", [False, True])
@pytest.mark.parametrize(
    "external", ["start_type", "rdp_type", "service_instance", "unknown_instance"]
)
def test_cancel_keeps_external_changes_but_releases_handles(
    helper, monkeypatch, opt_in, external
):
    repair, state, _ = helper
    state.decision = "-cancel"
    if external == "unknown_instance":
        state.process_type = 32  # no uniquely owned service process
    repair.probe = lambda **_: (failed(*_PLAN), 3389)
    opened, closed = [], []

    def opened_handle(*_):
        handle = object()
        opened.append(handle)
        return handle

    monkeypatch.setattr(repair.win32service, "OpenSCManager", opened_handle)
    monkeypatch.setattr(repair.win32service, "OpenService", opened_handle)
    monkeypatch.setattr(repair.win32service, "CloseServiceHandle", closed.append)
    wait = repair.win32event.WaitForMultipleObjects

    def respond(handles, all_, timeout):
        if timeout == repair.DECISION_TIMEOUT_MS:
            assert state.child and state.rdp == (0, 4) and state.start_type == 3
            if external == "start_type":
                state.start_type = 2
            elif external == "rdp_type":
                state.rdp = ("user choice", 1)
            elif external == "service_instance":
                state.pid += 1
        return wait(handles, all_, timeout)

    monkeypatch.setattr(repair.win32event, "WaitForMultipleObjects", respond)

    with pytest.raises(repair.RepairError, match="environment_restore_failed"):
        repair._run(1, "test", _PLAN, allow_preserve=opt_in)

    assert not state.child
    assert state.start_type == (2 if external == "start_type" else 4)
    assert state.rdp == (("user choice", 1) if external == "rdp_type" else (1, 4))
    assert state.stops == (1 if external == "rdp_type" else 0)
    assert state.service_state == (1 if external == "rdp_type" else 4)
    assert closed == list(reversed(opened)) and opened
    assert pending.load_record() is None  # live cleanup is not a reboot or crash


def test_cancel_during_write_completes_that_write_and_skips_the_next(
    helper, monkeypatch
):
    repair, state, _ = helper
    repair.probe = lambda **_: (failed(*_PLAN), 3389)
    cancel = False
    writes = []
    write = repair.winreg.SetValueEx

    def finish_then_cancel(*args):
        nonlocal cancel
        write(*args)
        writes.append(state.rdp)
        cancel = True

    monkeypatch.setattr(repair.winreg, "SetValueEx", finish_then_cancel)
    monkeypatch.setattr(
        repair.win32event, "WaitForMultipleObjects", lambda *_: 0 if cancel else 258
    )
    assert repair._run(1, "test", _PLAN) == repair.ROLLED_BACK
    assert writes == [(0, 4), (1, 4)]
    assert not state.child and state.start_type == 4 and state.service_state == 1
    assert not state.ready and state.stops == 0


def test_boot_state_ignores_local_file_and_requires_fresh_checks_after_reboot(
    helper,
    tmp_path,
    monkeypatch,
):
    repair, _, store = helper
    repair.IS_ELEVATED = False
    record = pending.save("lsm_access_denied", _PLAN, (_LOCAL_RDP,), {})
    recorded = []

    def remember(_, item, *, on_recorded):
        recorded.append(item.recordId)
        on_recorded()
        return True

    monkeypatch.setattr(pending, "remember_resolved", remember)
    local = pending._resolved_path(tmp_path)
    local.parent.mkdir(parents=True)
    local.write_text('{"recordId":"' + record.recordId + '"}')
    is_resolved = pending.is_resolved

    def never_read_on_same_boot(*args):
        assert not pending.same_boot(record)
        return is_resolved(*args)

    monkeypatch.setattr(pending, "is_resolved", never_read_on_same_boot)
    for _ in range(2):
        result = repair.pending_status(tmp_path, [_POLICY])
        assert result is not None and result["status"] == "pending_reboot"
        assert repair.accepted_reboot_record(tmp_path) is None
    del store[pending._BOOT, "BootToken"]
    local.unlink()  # No acceptance receipt exists for this failed post-reboot check.
    result = repair.pending_status(tmp_path, [_POLICY, *failed("rdp_listener")])
    assert result is not None and result["status"] == "reboot_recheck_failed"
    assert not recorded and repair.pending_status(tmp_path, [_POLICY]) is None
    assert recorded == [record.recordId]
    # A later elevated check clears only after independently passing the fresh probe.
    repair.IS_ELEVATED = True
    assert repair.pending_status(tmp_path, [_POLICY]) is None and not store


def test_non_elevated_acceptance_allows_new_repair_after_later_failure(
    helper, tmp_path, monkeypatch
):
    repair, state, store = helper
    repair.IS_ELEVATED = False
    record = pending.save("lsm_access_denied", _PLAN, (_LOCAL_RDP,), {})
    del store[pending._BOOT, "BootToken"]
    assert repair.pending_status(tmp_path, [_POLICY]) is None
    assert pending.is_resolved(tmp_path, record)

    current = [_POLICY, *failed(*_PLAN)]
    assert repair.pending_status(tmp_path, current) is None
    assert pending.failed_required(current) == _PLAN  # The connection gate still fails.
    accepted = repair.accepted_reboot_record(tmp_path)
    assert accepted == record.recordId
    assert pending.load_record() == record  # The non-elevated host didn't touch HKLM.

    def never_read_receipt(*_):
        raise AssertionError("the elevated helper must not read a user-writable path")

    repair.IS_ELEVATED = True
    monkeypatch.setattr(pending, "is_resolved", never_read_receipt)
    probes = iter([current, [_POLICY]])
    repair.probe = lambda **_: (next(probes), 3389)
    assert repair._run(1, "test", _PLAN, resolved_id=accepted) == 0
    assert not store and state.rdp == (0, 4) and state.child and state.ready


@pytest.mark.parametrize(
    "case", ["new_record", "same_boot", "no_acceptance", "plan_changed", "cancelled"]
)
def test_elevated_cleanup_requires_fresh_exact_record_and_plan(helper, case):
    repair, state, store = helper
    first = pending.save("lsm_access_denied", _PLAN, (_LOCAL_RDP,), {})
    if case == "new_record":
        pending.clear(first)
        current = pending.save("windows_pending_reboot", _PLAN, (_LOCAL_RDP,), {})
    else:
        current = first
    if case != "same_boot":
        del store[pending._BOOT, "BootToken"]
    if case == "cancelled":
        repair.win32event.WaitForMultipleObjects = lambda *_: (
            repair.win32event.WAIT_OBJECT_0
        )
    repair.probe = lambda **_: ([_POLICY, *failed(*_PLAN)], 3389)
    approved = frozenset({"rdp_local_disabled"}) if case == "plan_changed" else _PLAN
    accepted_id = None if case == "no_acceptance" else first.recordId

    assert (
        repair._run(1, "test", approved, resolved_id=accepted_id) == repair.NO_CHANGES
    )
    assert pending.load_record() == current
    assert state.rdp == (1, 4) and not state.ready


@pytest.mark.parametrize("manual", [False, True])
def test_undo_only_reverts_values_still_owned_by_the_repair(helper, manual):
    repair, state, _ = helper
    record = pending.save(
        "lsm_access_denied",
        _PLAN,
        (
            pending.Change("child_enabled", False, True),
            _LOCAL_RDP,
            pending.Change("term_service_disabled", 4, 3),
            pending.Change("term_service_started", 1, 4, 3),
        ),
        {"servicePid": state.pid, "serviceCreatedUs": 1000250000},
    )
    state.child, state.rdp, state.start_type, state.service_state = True, (0, 4), 3, 4
    if manual:
        state.rdp, state.start_type = (2, 4), 2
    assert repair._undo_record(record) is not manual
    assert not state.child
    if manual:
        # A changed start type is not permission to stop the service, nor proof it stopped.
        assert [row.kind for row in pending.load_record().items] == [
            "term_service_started"
        ]
    else:
        assert pending.load_record() is None
    assert (state.rdp, state.start_type, state.service_state, state.stops) == (
        ((2, 4), 2, 4, 0) if manual else ((1, 4), 4, 1, 1)
    )


def test_undo_failure_preserves_remaining_items(helper):
    repair, state, _ = helper
    started = pending.Change("term_service_started", 1, 2, 3)
    record = pending.save(
        "term_service_pending",
        _PLAN,
        (_LOCAL_RDP, started),
        {"servicePid": state.pid, "serviceCreatedUs": 1000250000},
    )
    state.rdp, state.start_type, state.service_state = (0, 4), 3, 2

    def cannot_stop(_, **kwargs):
        raise repair.RepairError("environment_restore_failed")

    repair._restore_stopped_service = cannot_stop
    assert not repair._undo_record(record)
    remaining = pending.load_record()
    assert (
        state.rdp == (1, 4) and remaining is not None and remaining.items == (started,)
    )


def test_after_reboot_undo_does_not_stop_a_service_owned_by_the_new_boot(helper):
    repair, state, store = helper
    record = pending.save(
        "lsm_access_denied",
        _PLAN,
        (pending.Change("term_service_started", 1, 4, 3),),
        {},
    )
    del store[pending._BOOT, "BootToken"]
    state.start_type, state.service_state = 3, 4
    assert repair._undo_record(record) and state.service_state == 4 and state.stops == 0


@pytest.mark.parametrize("reboot", [False, True])
def test_interrupted_repair_is_recoverable_and_never_accepted(
    helper, monkeypatch, tmp_path, reboot
):
    repair, state, store = helper
    # Snapshot persistent state between writes. A dead helper cannot run finally.
    snapshots = []
    original = repair._set_start_type

    def snapshot(service, value):
        if value == 3:
            snapshots.append((store.copy(), vars(state).copy()))
        original(service, value)

    monkeypatch.setattr(repair, "_set_start_type", snapshot)
    state.decision = "-cancel"
    repair.probe = lambda **_: (failed(*_PLAN), 3389)
    assert repair._run(1, "test", _PLAN, allow_preserve=True) == repair.ROLLED_BACK
    assert not store
    disk, machine = snapshots.pop()
    store.update(disk)
    vars(state).update(machine)
    assert state.rdp == (0, 4) and not state.child
    if reboot:
        del store[pending._BOOT, "BootToken"]
    record = pending.load_record()
    assert record is not None
    assert [item.kind for item in record.items] == [
        "rdp_local_disabled",
        "term_service_disabled",
    ]
    monkeypatch.setattr(
        pending, "is_resolved", lambda *_: pytest.fail("not a committed repair")
    )
    for checks in ([_POLICY], failed(*_PLAN)):
        assert repair.pending_status(tmp_path, checks)["status"] == "repair_interrupted"
    assert repair.accepted_reboot_record(tmp_path) is None
    assert (
        repair._run(1, "test", _PLAN, resolved_id=record.recordId) == repair.NO_CHANGES
    )
    # Later edits to an untouched setting are outside the journal.
    state.child = True
    state.decision = "-commit"
    assert repair._run(1, "test", frozenset(), undo_id=record.recordId) == 0
    assert state.rdp == (1, 4) and state.child and not store


@pytest.mark.parametrize("failure_at", [1, 2, 5])
def test_write_ahead_or_commit_failure_rolls_back(helper, monkeypatch, failure_at):
    repair, state, store = helper
    state.decision = "-preserve"
    checks = iter([failed(*_PLAN), [_POLICY, *failed("rdp_listener")]])
    repair.probe = lambda **_: (next(checks), 3389)
    monkeypatch.setattr(pending, "recent_lsm_access_denied", lambda *_: 101)
    write = pending._set
    attempts = []

    def flush_failure(key, name, value, **kwargs):
        if name == "Record":
            attempts.append(json.loads(value))
            if len(attempts) == failure_at:
                if failure_at == 1:
                    assert state.rdp == (1, 4)
                if failure_at == 2:
                    assert state.start_type == 4
                raise OSError("cannot flush journal")
        write(key, name, value, **kwargs)

    monkeypatch.setattr(pending, "_set", flush_failure)
    assert repair._run(1, "test", _PLAN, allow_preserve=True) == repair.ROLLED_BACK
    assert len(attempts) == failure_at
    assert not store and state.rdp == (1, 4) and not state.child
    assert state.start_type == 4 and state.service_state == 1


@pytest.mark.parametrize(
    "case", ["pending", "different_pid", "reused_pid", "shared", "same"]
)
def test_service_undo_requires_positive_instance_proof(
    helper, tmp_path, monkeypatch, case
):
    repair, state, _ = helper
    state.decision = "-preserve"
    failures = failed("rdp_listener")
    if case == "pending":
        state.start_result = 2
        failures += failed("term_service_not_running")
    if case == "shared":
        state.process_type = 32
    checks = iter([failed(*_PLAN), [_POLICY, *failures]])
    repair.probe = lambda **_: (next(checks), 3389)
    monkeypatch.setattr(pending, "recent_lsm_access_denied", lambda *_: 101)
    assert (
        repair._run(1, "test", _PLAN, allow_preserve=True)
        == repair.PRESERVED_PENDING_REBOOT
    )
    record = pending.load_record()
    state.service_state = 4
    if case == "different_pid":
        state.pid += 1
    if case == "reused_pid":
        state.created += 10
    status = repair.pending_status(tmp_path, [_POLICY])
    assert status["canUndo"]
    assert status.get("undoNeedsServiceStop", False) == (case != "same")
    state.decision = "-commit"
    outcome = repair._run(1, "test", frozenset(), undo_id=record.recordId)
    if case == "same":
        assert outcome == 0 and state.stops == 1 and pending.load_record() is None
        return
    assert outcome == repair.UNDO_FAILED and state.stops == 0
    remaining = pending.load_record()
    assert [item.kind for item in remaining.items] == ["term_service_started"]
    assert remaining.items[0].start_type == state.start_type == 4
    checks = [_POLICY]
    status = repair.pending_status(tmp_path, checks)
    assert status["status"] == "repair_interrupted" and status["undoNeedsServiceStop"]
    assert "term_service_not_restored" in {row["code"] for row in checks}
    assert not repair._undo_record(remaining) and state.stops == 0
    state.service_state = 1
    status = repair.pending_status(tmp_path, [_POLICY])
    assert status["canUndo"] and not status.get("undoNeedsServiceStop")
    assert repair._undo_record(remaining) and pending.load_record() is None


@pytest.mark.parametrize(
    "case",
    [
        "same",
        "same_when_ready",
        "replacement",
        "pid_reused",
        "stop_restart",
        "replacement_after_ready",
        "checkpoint_reset",
        "clock_changed",
        "no_hint",
        "timeout",
    ],
)
def test_slower_service_start_only_records_continuously_observed_identity(
    helper, monkeypatch, tmp_path, case
):
    repair, state, store = helper
    state.start_result = 2
    state.checkpoint = 1
    state.decision = "-preserve"
    if case == "no_hint":
        state.pid = 0
    repair.READY_WAIT_SECONDS = 1
    repair.time.monotonic = lambda: state.clock
    repair.time.sleep = lambda duration: setattr(state, "clock", state.clock + duration)
    repair._rdp_listening = lambda _: False
    if case == "same_when_ready":

        def becomes_ready():
            state.service_state = 4
            return True

        repair._remote_desktop_service_running = becomes_ready
        repair._rdp_listening = lambda _: True
    checks = iter([failed(*_PLAN), [_POLICY, *failed("rdp_listener")]])
    repair.probe = lambda **_: (next(checks), 3389)
    monkeypatch.setattr(pending, "recent_lsm_access_denied", lambda *_: 101)
    respond = repair.win32event.WaitForMultipleObjects
    waits = 0

    def progress(handles, all_events, timeout):
        nonlocal waits
        if timeout == 250:
            waits += 1
            state.clock += 0.25
            if case == "checkpoint_reset" and waits == 1:
                state.checkpoint = 0
            if case == "clock_changed" and waits == 1:
                state.wall_offset = 100_000
            if case == "stop_restart" and waits == 1:
                state.service_state = 1
            if case != "timeout" and waits == 2:
                state.service_state = 4
                if case in {"replacement", "no_hint"}:
                    state.pid = 321
                if case == "pid_reused":
                    state.created = 1000.30
            return repair.win32event.WAIT_TIMEOUT
        if handles[-1].endswith("-preserve"):
            if case == "timeout":
                # Running only after this helper's observation window closed.
                state.service_state = 4
            if case == "replacement_after_ready":
                state.pid = 321
        return respond(handles, all_events, timeout)

    repair.win32event.WaitForMultipleObjects = progress
    assert (
        repair._run(1, "test", _PLAN, allow_preserve=True)
        == repair.PRESERVED_PENDING_REBOOT
    )
    record = pending.load_record()
    assert record is not None
    owned = case in {"same", "same_when_ready"}
    status = repair.pending_status(tmp_path, [_POLICY])
    assert status["status"] == "pending_reboot" and status["canUndo"]
    assert status.get("undoNeedsServiceStop", False) is not owned
    state.decision = "-commit"
    result = repair._run(1, "test", frozenset(), undo_id=record.recordId)
    if owned:
        assert record.evidence["servicePid"] == 123
        assert result == 0 and state.stops == 1 and pending.load_record() is None
        if case == "same_when_ready":
            assert not waits  # No further polling once the listener is ready.
    else:
        assert "servicePid" not in record.evidence
        assert result == repair.UNDO_FAILED and state.stops == 0
        remaining = pending.load_record()
        assert remaining.interrupted
        assert [row.kind for row in remaining.items] == ["term_service_started"]
        assert not state.child and state.rdp == (1, 4) and state.start_type == 4
        if case == "no_hint":
            # The initial undo left a retryable record. Reboot won't accept it
            # as a completed repair or authorize stopping the new instance.
            del store[pending._BOOT, "BootToken"]
            status = repair.pending_status(tmp_path, [_POLICY])
            assert status["status"] == "repair_interrupted" and status["canUndo"]
            assert not status.get("undoNeedsServiceStop")
            assert repair._run(1, "test", frozenset(), undo_id=record.recordId) == 0
            assert pending.load_record() is None and state.stops == 0


def test_unknown_service_status_keeps_undo_available_with_warning(
    helper, tmp_path, monkeypatch
):
    repair, state, _ = helper
    repair.IS_ELEVATED = False
    record = pending.save(
        "term_service_pending",
        _PLAN,
        (pending.Change("term_service_started", 1, 2, 3),),
        {},
    )

    def denied(*_):
        raise PermissionError("not allowed to read service status")

    monkeypatch.setattr(repair.win32service, "QueryServiceStatus", denied)
    status = repair.pending_status(tmp_path, [_POLICY])
    assert status["undoNeedsServiceStop"] and status["canUndo"]
    assert pending.load_record() == record and state.stops == 0


def test_failed_non_elevated_receipt_is_reported_and_retried(helper, tmp_path):
    repair, _, store = helper
    repair.IS_ELEVATED = False
    record = pending.save("lsm_access_denied", _PLAN, (_LOCAL_RDP,), {})
    del store[pending._BOOT, "BootToken"]
    blocked = tmp_path / "config"
    blocked.write_bytes(b"not a directory")
    events = []

    def log(event, **fields):
        events.append((event, fields))

    checks = [_POLICY]
    assert repair.pending_status(tmp_path, checks, log) is None
    assert not events
    assert checks[-1][
        "code"
    ] == "reboot_receipt_failed" and not pending.failed_required(checks)
    assert (
        repair.accepted_reboot_record(tmp_path) is None
        and pending.load_record() == record
    )
    blocked.unlink()
    assert repair.pending_status(tmp_path, [_POLICY], log) is None
    assert repair.pending_status(tmp_path, [_POLICY], log) is None
    assert events == [("repair_reboot_verified", {"acceptance": "receipt_written"})]
    assert repair.accepted_reboot_record(tmp_path) == record.recordId


def _mock_repair_controller(helper, monkeypatch, ready, status):
    repair, _, _ = helper
    events = repair.win32event
    monkeypatch.setattr(
        repair.pywintypes, "SECURITY_ATTRIBUTES", SimpleNamespace, raising=False
    )
    monkeypatch.setattr(
        repair.win32security,
        "ConvertStringSecurityDescriptorToSecurityDescriptor",
        lambda *_: object(),
        raising=False,
    )
    monkeypatch.setattr(events, "CreateEvent", lambda *args: args[-1], raising=False)
    monkeypatch.setattr(events, "WaitForMultipleObjects", lambda *_: ready)
    monkeypatch.setattr(
        events,
        "WaitForSingleObject",
        lambda _, timeout: 258 if not timeout or status is None else 0,
        raising=False,
    )
    monkeypatch.setattr(
        repair.win32process, "GetExitCodeProcess", lambda _: status, raising=False
    )
    monkeypatch.setattr(repair.win32con, "SW_HIDE", 0, raising=False)
    monkeypatch.setattr(
        repair,
        "shellcon",
        SimpleNamespace(SEE_MASK_NOCLOSEPROCESS=1, SEE_MASK_FLAG_DDEWAIT=2),
    )
    monkeypatch.setattr(
        repair,
        "shell",
        SimpleNamespace(ShellExecuteEx=lambda **_: {"hProcess": "child"}),
    )
    return repair


@pytest.mark.parametrize(
    ("mode", "ready", "status", "ready_outcome", "outcome", "error"),
    [
        ("preserve", 1, 5, "ready", "preserved", None),
        (
            "preserve",
            0,
            4,
            "exited_before_ready",
            "no_changes",
            "environment_repair_failed",
        ),
        ("preserve", 258, 3, "timeout", "rolled_back", "environment_repair_failed"),
        ("preserve", 1, None, "ready", "timeout", "environment_restore_failed"),
        ("undo", 1, 0, "ready", "succeeded", None),
        ("undo", 1, 6, "ready", "undo_failed", "environment_undo_failed"),
    ],
)
def test_repair_host_distinguishes_helper_outcomes(
    helper, monkeypatch, mode, ready, status, ready_outcome, outcome, error
):
    repair = _mock_repair_controller(helper, monkeypatch, ready, status)
    output = []
    record_id = "a" * 32

    def log(event, **fields):
        output.append((event, fields))
        raise OSError("log sink unavailable")

    controller = repair.EnvironmentRepair(log)

    def run():
        if mode == "undo":
            return controller.undo(record_id)
        controller.start(_PLAN, allow_preserve=True, resolved_id=record_id)
        return controller.finish(commit=False, preserve=True)

    if error:
        with pytest.raises(repair.RepairError, match=error):
            run()
    else:
        assert run() == (None if mode == "undo" else "preserved")
    assert [(event, fields["outcome"]) for event, fields in output] == [
        ("repair_helper_ready", ready_outcome),
        ("repair_helper_finished", outcome),
    ]
    assert output[-1][1]["decision"] == (mode if ready == 1 else "rollback")
    assert output[-1][1].get("exitCode") == status
    assert record_id not in json.dumps(output)


def test_undo_does_not_wait_for_blocked_diagnostic_file(helper, monkeypatch):
    repair = _mock_repair_controller(helper, monkeypatch, ready=1, status=0)
    entered, release, finished = Event(), Event(), Event()
    decision = []
    monkeypatch.setattr(
        repair.win32event,
        "SetEvent",
        lambda name: decision.append(name.endswith("-commit")),
    )

    def sink(event, **_):
        if event == "repair_helper_ready":
            entered.set()
            release.wait()
        elif event == "repair_helper_finished":
            finished.set()

    controller = repair.EnvironmentRepair(repair.RepairLog(sink))
    with ThreadPoolExecutor(max_workers=1) as executor:
        undo = executor.submit(controller.undo, "a" * 32)
        try:
            assert entered.wait(3)
            # 日志写入仍卡住时，已发送 commit 并拿到提权进程的结果。
            assert undo.result(timeout=3) is None
            assert decision == [True] and not finished.is_set()
        finally:
            release.set()
    assert finished.wait(3)


@pytest.mark.parametrize("elevated", [False, True])
def test_reboot_verification_does_not_wait_for_diagnostic_file(
    helper, tmp_path, elevated
):
    repair, _, store = helper
    repair.IS_ELEVATED = elevated
    record = pending.save("lsm_access_denied", _PLAN, (_LOCAL_RDP,), {})
    del store[pending._BOOT, "BootToken"]
    entered, release = Event(), Event()

    def sink(event, **_):
        if event == "repair_reboot_verified":
            entered.set()
            release.wait()

    diagnostics = repair.RepairLog(sink)
    with ThreadPoolExecutor(max_workers=1) as executor:
        result = executor.submit(
            repair.pending_status, tmp_path, [_POLICY], diagnostics
        )
        try:
            assert entered.wait(3)
            assert result.result(timeout=3) is None
            if elevated:
                assert pending.load_record() is None
            else:
                assert repair.accepted_reboot_record(tmp_path) == record.recordId
        finally:
            release.set()
