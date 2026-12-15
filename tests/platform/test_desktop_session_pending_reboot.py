"""保留设置前须核实本轮证据，Windows 重启后仍以实际复查为准。"""

import json
import sys
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.execution_session.child_session import pending_reboot as pending

_NOW = datetime(2026, 12, 9, 12, tzinfo=UTC)
_CHANGES = frozenset({"rdp_local_disabled", "term_service_disabled", "child_enabled"})
_WRITES = (pending.Change("rdp_local_disabled", 1, 0),)
_POLICY = {"code": "rdp_policy", "ok": True, "required": True, "value": "local"}


def failed(*codes):
    return [{"code": code, "ok": False, "required": True} for code in codes]


@pytest.mark.parametrize(
    ("state", "failures", "event", "update", "reason"),
    [
        (4, ("rdp_listener",), 101, "cbs", "lsm_access_denied"),
        (4, ("rdp_listener",), None, "cbs", "windows_pending_reboot"),
        (4, ("rdp_listener",), None, "windows_update", "windows_pending_reboot"),
        (
            2,
            ("term_service_not_running", "rdp_listener"),
            None,
            None,
            "term_service_pending",
        ),
        (3, ("term_service_not_running",), None, None, "term_service_pending"),
    ],
)
@pytest.mark.parametrize("approved", [False, True])
def test_only_approved_repairs_with_matching_evidence_can_be_preserved(
    state, failures, event, update, reason, approved
):
    assert pending.classify(
        approved=approved,
        changes=_CHANGES,
        checks=[_POLICY, *failed(*failures)],
        readback_ok=True,
        service_state=state,
        lsm_record=event,
        update_marker=update,
    ) == (reason if approved else None)


@pytest.mark.parametrize(
    "overrides",
    [
        {"lsm_record": None},
        {"lsm_record": None, "update_marker": "PendingFileRenameOperations"},
        {"checks": [_POLICY, *failed("rdp_listener", "service_signature")]},
        {"checks": [_POLICY, *failed("rdp_listener", "rdp_policy_disabled")]},
        {"checks": [{**_POLICY, "value": "policy"}, *failed("rdp_listener")]},
        {"checks": [_POLICY, *failed("rdp_port_invalid")]},
        {"checks": [_POLICY, *failed("child_enabled", "rdp_listener")]},
        {"checks": [_POLICY]},
        {
            "checks": [
                _POLICY,
                {"code": "rdp_home_listener", "ok": False, "required": False},
            ]
        },
        {"changes": frozenset({"child_enabled"})},
        {"changes": frozenset({"credssp_loopback"})},
        {"readback_ok": False},
        {"service_state": 1},
    ],
)
def test_unrelated_or_unverified_failures_do_not_override_rollback(overrides):
    args = dict(
        approved=True,
        changes=_CHANGES,
        checks=[_POLICY, *failed("rdp_listener")],
        readback_ok=True,
        service_state=4,
        lsm_record=101,
        update_marker=None,
    )
    assert pending.classify(**(args | overrides)) is None


def lsm_xml(
    number=101,
    code="0x80070005",
    time=_NOW,
    event="17",
    provider=None,
    *,
    user_data=False,
):
    provider = provider or "Microsoft-Windows-TerminalServices-LocalSessionManager"
    if user_data:
        data = f'<UserData><EventXML xmlns="test"><ErrorCode>{code}</ErrorCode></EventXML></UserData>'
    else:
        data = f'<EventData><Data Name="Status">{code}</Data></EventData>'
    return f'''<Event xmlns="http://schemas.microsoft.com/win/2004/08/events/event">
        <System><Provider Name="{provider}"/><EventID>{event}</EventID>
        <EventRecordID>{number}</EventRecordID><TimeCreated SystemTime="{time.isoformat()}"/>
        </System>{data}</Event>'''


@pytest.mark.parametrize("code", ["0x80070005", "-2147024891", "2147942405"])
@pytest.mark.parametrize("user_data", [False, True])
def test_lsm_requires_a_new_structured_access_denied_event(code, user_data):
    xml = lsm_xml(code=code, time=_NOW - timedelta(seconds=1), user_data=user_data)
    assert pending.matching_lsm_event(xml, 100, _NOW) == 101


def test_lsm_event_17_native_userdata_param1():
    xml = lsm_xml(user_data=True).replace(
        '<EventXML xmlns="test"><ErrorCode>0x80070005</ErrorCode>',
        '<EventXML xmlns="Event_NS"><Param1>0x80070005</Param1>',
    )
    assert pending.matching_lsm_event(xml, 100, _NOW) == 101
    assert pending.matching_lsm_event(xml, 101, _NOW) is None
    assert (
        pending.matching_lsm_event(xml.replace("0x80070005", "0x80070006"), 100, _NOW)
        is None
    )


@pytest.mark.parametrize(
    "xml",
    [
        lsm_xml(number=100),
        lsm_xml(time=_NOW - timedelta(seconds=3)),
        lsm_xml(event="16"),
        lsm_xml(code="0x80070006"),
        lsm_xml(code="6442909701"),
        lsm_xml(provider="Other"),
        lsm_xml().replace('Name="Status"', 'Name="SessionID"'),
    ],
)
def test_old_or_unrelated_lsm_events_cannot_authorize_preservation(xml):
    assert pending.matching_lsm_event(xml, 100, _NOW) is None


def test_unavailable_event_channel_does_not_look_like_empty_history(monkeypatch):
    def denied(*_):
        raise OSError

    monkeypatch.setattr(pending, "_lsm_query", denied)
    assert pending.lsm_baseline() is None
    assert pending.recent_lsm_access_denied(100, _NOW) is None
    monkeypatch.setattr(pending, "_lsm_query", lambda *_: [])
    assert pending.lsm_baseline() == 0


@pytest.mark.parametrize("index", [0, 1, None])
def test_only_cbs_or_windows_update_pending_keys_count(monkeypatch, index):
    opened = []

    def open_key(_, path, *rest):
        opened.append(path.rsplit("\\", 1)[-1])
        if index is None or len(opened) - 1 != index:
            raise FileNotFoundError
        return nullcontext(None)

    monkeypatch.setitem(
        sys.modules,
        "winreg",
        SimpleNamespace(
            HKEY_LOCAL_MACHINE=object(), KEY_READ=1, KEY_WOW64_64KEY=2, OpenKey=open_key
        ),
    )
    assert (
        pending.windows_update_pending()
        == ["cbs", "windows_update", None][2 if index is None else index]
    )
    assert opened == ["RebootPending", "RebootRequired"][: 1 if index == 0 else 2]


@pytest.fixture
def journal(monkeypatch):
    rows = {}
    operations = []

    def create(path, *, volatile, allow_existing=False):
        operations.append(("create", path, volatile, allow_existing))
        return SimpleNamespace(path=path, Close=lambda: None)

    def write(key, name, value, *, durable=True):
        operations.append(("write", key.path, durable))
        rows[key.path, name] = value

    def delete(path, *, durable):
        operations.append(("delete", path, durable))
        for key in list(rows):
            if key[0] == path:
                del rows[key]

    monkeypatch.setattr(pending, "_create", create)
    monkeypatch.setattr(pending, "_assert_admin_key", lambda _: None)
    monkeypatch.setattr(pending, "_set", write)
    monkeypatch.setattr(pending, "_delete", delete)
    monkeypatch.setattr(pending, "_read", lambda path, name: rows.get((path, name)))
    return rows, operations


def test_preserved_record_is_durable_but_boot_identity_is_not(journal):
    rows, operations = journal
    record = pending.save(
        "lsm_access_denied", _CHANGES, _WRITES, {"eventRecordId": 101}
    )
    assert operations == [
        ("create", pending._ROOT, False, True),
        ("create", pending._BOOT, True, False),
        ("write", pending._BOOT, False),
        ("create", pending._RECORD, False, False),
        ("write", pending._RECORD, True),
    ]
    assert pending.load_record() == record
    assert pending.same_boot(record)
    del rows[pending._BOOT, "BootToken"]
    assert pending.load_record() == record and not pending.same_boot(record)


def test_pending_write_failure_removes_both_partial_records(journal, monkeypatch):
    rows, operations = journal
    write = pending._set

    def fail_after_writing(key, *args, **kwargs):
        write(key, *args, **kwargs)
        if key.path == pending._RECORD:
            raise PermissionError("flush denied")

    monkeypatch.setattr(pending, "_set", fail_after_writing)
    with pytest.raises(PermissionError):
        pending.save("lsm_access_denied", _CHANGES, _WRITES, {})
    assert not rows
    assert all(step[0] != "delete" or step[1] != pending._ROOT for step in operations)
    assert operations[-2:] == [
        ("delete", pending._RECORD, True),
        ("delete", pending._BOOT, False),
    ]


@pytest.mark.parametrize("reboot", [False, True])
def test_reopen_after_key_creation_without_any_value(monkeypatch, reboot):
    # Simulate a new helper loading the hive, not an exception in save().
    disk = {pending._RECORD: {}}
    if not reboot:
        disk[pending._BOOT] = {"BootToken": "a" * 32}

    def open_key(_, path, *args):
        if path not in disk:
            raise FileNotFoundError
        return nullcontext(disk[path])

    def read(key, name):
        if name not in key:
            raise FileNotFoundError
        return key[name], 1

    monkeypatch.setitem(
        sys.modules,
        "winreg",
        SimpleNamespace(
            HKEY_LOCAL_MACHINE=object(),
            REG_SZ=1,
            KEY_READ=1,
            KEY_WOW64_64KEY=256,
            OpenKey=open_key,
            QueryInfoKey=lambda key: (0, len(key), 0),
            QueryValueEx=read,
        ),
    )
    monkeypatch.setattr(pending, "_assert_admin_key", lambda _: None)
    monkeypatch.setattr(pending, "_delete", lambda path, **_: disk.pop(path))
    assert pending.load_record() is None
    pending.clear_unwritten_keys()
    assert not disk

    # Legacy empty keys, malformed records and bad ACLs must fail closed.
    disk[pending._LEGACY] = {}
    with pytest.raises(FileNotFoundError):
        pending.load_record()
    disk.clear()
    disk[pending._RECORD] = {"Record": "{"}
    with pytest.raises(pending.PendingStateError):
        pending.load_record()
    with pytest.raises(pending.PendingStateError):
        pending.clear_unwritten_keys()
    disk[pending._RECORD] = {}

    def bad_acl(key):
        raise pending.PendingStateError("invalid ACL")

    monkeypatch.setattr(pending, "_assert_admin_key", bad_acl)
    with pytest.raises(pending.PendingStateError):
        pending.load_record()
    with pytest.raises(pending.PendingStateError):
        pending.clear_unwritten_keys()
    assert pending._RECORD in disk


def test_legacy_record_remains_readable_and_can_be_retired(journal):
    disk, _ = journal
    current = pending.save("lsm_access_denied", _CHANGES, _WRITES, {})
    obj = json.loads(disk[pending._RECORD, "Record"])
    obj["version"] = 1
    disk[pending._LEGACY, "Record"] = json.dumps(obj)
    with pytest.raises(pending.PendingStateError):
        pending.load_record()
    del disk[pending._RECORD, "Record"]
    record = pending.load_record()
    assert record.version == 1 and record.recordId == current.recordId
    assert pending.same_boot(record) and not record.interrupted
    pending.clear(record)
    assert not disk


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b'{"recordId":',
        b'\xff{"recordId":"none"}',
        b'{"recordId":null}',
        b'{"recordId":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}',
        b"x" * 129,
    ],
)
def test_invalid_or_different_resolution_sidecar_is_not_accepted(
    journal, tmp_path, raw
):
    record = pending.save("lsm_access_denied", _CHANGES, _WRITES, {})
    path = pending._resolved_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_bytes(raw)
    assert not pending.is_resolved(tmp_path, record)
