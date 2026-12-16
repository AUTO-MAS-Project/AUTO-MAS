"""只保留本轮已验证的分身修复，并在下一次 Windows 启动后验收。"""

import json
import re
import stat
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal
from uuid import uuid4
from xml.etree import ElementTree

Reason = Literal["lsm_access_denied", "windows_pending_reboot", "term_service_pending"]
REASONS = frozenset(
    {"lsm_access_denied", "windows_pending_reboot", "term_service_pending"}
)
_ACTIONS = frozenset(
    {
        "child_enabled",
        "rdp_local_disabled",
        "term_service_disabled",
        "term_service_stopped",
    }
)
_ORDER = (
    "child_enabled",
    "rdp_local_disabled",
    "term_service_disabled",
    "term_service_started",
)
_ROOT = r"Software\AUTO-MAS\DesktopSession"
_BOOT = _ROOT + r"\PendingRebootBoot"
_LEGACY = _ROOT + r"\PendingRebootRepair"
# Only this format guarantees an empty key precedes every system change.
_RECORD = _ROOT + r"\PendingRebootTransaction"
_LSM = "Microsoft-Windows-TerminalServices-LocalSessionManager"
_NS = {"e": "http://schemas.microsoft.com/win/2004/08/events/event"}
_WINDOWS_UPDATE_KEYS = {
    "cbs": r"SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending",
    "windows_update": r"SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired",
}
_IDENTIFIER = re.compile(r"[0-9a-f]{32}")
_STATUS = re.compile(r"-?(?:0[xX][0-9a-fA-F]{1,8}|[0-9]{1,10})")
_STATUS_FIELDS = {
    "status",
    "errorcode",
    "error",
    "hresult",
    "result",
    "code",
    "failurecode",
    "returncode",
    "param1",
}
_ADMINS = "S-1-5-32-544"
_SYSTEM = "S-1-5-18"
_AUTHENTICATED = "S-1-5-11"
_RUNNING, _START_PENDING, _STOP_PENDING = 4, 2, 3


class PendingStateError(RuntimeError):
    """不能安全信任或保存待重启信息。"""


class PendingCleanupError(PendingStateError):
    """无法确认部分写入的待重启记录已经清除。"""


@dataclass(frozen=True, slots=True)
class Change:
    kind: str
    previous: int | bool
    applied: int | bool
    # 仅记录本轮实际启动的服务和当时的配置，不能停止被其他人接管的服务。
    start_type: int | None = None


@dataclass(frozen=True, slots=True)
class Record:
    version: int
    recordId: str
    bootToken: str
    reason: Reason | Literal["repair_interrupted"]
    createdAt: str
    changes: tuple[str, ...]
    items: tuple[Change, ...]
    evidence: dict[str, str | int]

    @property
    def interrupted(self) -> bool:
        return self.reason == "repair_interrupted"

    def public(self, *, same_boot: bool) -> dict:
        status = "pending_reboot" if same_boot else "reboot_recheck_failed"
        changes = list(self.changes)
        if self.interrupted:
            status = "repair_interrupted"
            changes = [
                "term_service_stopped"
                if item.kind == "term_service_started"
                else item.kind
                for item in self.items
            ]
        return {
            "status": status,
            "recordId": self.recordId,
            "reason": self.reason,
            "changes": changes,
            "createdAt": self.createdAt,
            "canUndo": True,
        }


def failed_required(checks: list[dict[str, object]]) -> set[object]:
    return {row["code"] for row in checks if row["required"] and not row["ok"]}


def classify(
    *,
    approved: bool,
    changes: frozenset[str],
    readback_ok: bool,
    checks: list[dict[str, object]],
    service_state: int,
    lsm_record: int | None,
    update_marker: str | None,
) -> Reason | None:
    if not (
        approved
        and changes
        and changes <= _ACTIONS
        and readback_ok
        and any(
            row["code"] == "rdp_policy"
            and row["ok"]
            and ("rdp_local_disabled" not in changes or row.get("value") == "local")
            for row in checks
        )
    ):
        return None
    failed = failed_required(checks)
    if "rdp_policy_disabled" in failed:
        return None
    if service_state == _RUNNING and failed == {"rdp_listener"}:
        if "rdp_local_disabled" in changes and lsm_record is not None:
            return "lsm_access_denied"
        if update_marker in _WINDOWS_UPDATE_KEYS:
            return "windows_pending_reboot"
    if (
        changes & {"term_service_disabled", "term_service_stopped"}
        and "term_service_not_running" in failed
        and failed <= {"term_service_not_running", "rdp_listener"}
        and service_state in {_START_PENDING, _STOP_PENDING}
    ):
        return "term_service_pending"
    return None


def _lsm_query(query: str, count: int) -> list[str]:
    import win32evtlog
    from pywintypes import error

    from .native import handle_scope

    rows = []
    try:
        with handle_scope(
            win32evtlog.EvtQuery(
                _LSM + "/Operational",
                win32evtlog.EvtQueryChannelPath | win32evtlog.EvtQueryReverseDirection,
                query,
            )
        ) as result:
            for event in win32evtlog.EvtNext(result, count, 0, 0):
                with handle_scope(event):
                    rows.append(
                        win32evtlog.EvtRender(event, win32evtlog.EvtRenderEventXml)
                    )
    except error as exc:
        raise OSError("LSM event channel unavailable") from exc
    return rows


def lsm_baseline() -> int | None:
    try:
        rows = _lsm_query("*", 1)
        if not rows:
            return 0
        number = int(
            ElementTree.fromstring(rows[0]).findtext(
                "e:System/e:EventRecordID", "", _NS
            )
        )
        return number if number > 0 else None
    except (OSError, ValueError, ElementTree.ParseError):
        return None


def _status_code(node: ElementTree.Element) -> int | None:
    value = (node.text or "").strip()
    if _STATUS.fullmatch(value) is None:
        return None
    raw = int(value, 16 if "x" in value.lower() else 10)
    return raw & 0xFFFFFFFF if -(1 << 31) <= raw < (1 << 32) else None


def matching_lsm_event(xml: str, baseline: int, started: datetime) -> int | None:
    root = ElementTree.fromstring(xml)
    system = root.find("e:System", _NS)
    if system is None or system.findtext("e:EventID", "", _NS) != "17":
        return None
    provider, stamp = system.find("e:Provider", _NS), system.find("e:TimeCreated", _NS)
    if provider is None or provider.get("Name") != _LSM or stamp is None:
        return None
    number = int(system.findtext("e:EventRecordID", "", _NS))
    occurred = datetime.fromisoformat(stamp.get("SystemTime", ""))
    if (
        number <= baseline
        or occurred.tzinfo is None
        or occurred < started - timedelta(seconds=2)
    ):
        return None
    payload = root.findall("e:EventData/e:Data", _NS)
    fields = [
        node for node in payload if node.get("Name", "").casefold() in _STATUS_FIELDS
    ]
    # Unnamed EventData is accepted only when there is one unambiguous parameter.
    if len(payload) == 1 and not payload[0].get("Name"):
        fields.extend(payload)
    for entry in root.findall("e:UserData/*", _NS):
        if entry.tag.rsplit("}", 1)[-1] == "EventXML":
            fields.extend(
                node
                for node in entry
                if node.tag.rsplit("}", 1)[-1].casefold() in _STATUS_FIELDS
            )
    codes = [_status_code(node) for node in fields]
    return number if codes and all(code == 0x80070005 for code in codes) else None


def recent_lsm_access_denied(baseline: int | None, started: datetime) -> int | None:
    if baseline is None:
        return None
    query = f"*[System[Provider[@Name='{_LSM}'] and EventID=17 and EventRecordID > {baseline}]]"
    try:
        rows = _lsm_query(query, 32)
    except OSError:
        return None
    for xml in rows:
        try:
            if (number := matching_lsm_event(xml, baseline, started)) is not None:
                return number
        except (ValueError, ElementTree.ParseError):
            continue
    return None


def windows_update_pending() -> str | None:
    import winreg

    for name, path in _WINDOWS_UPDATE_KEYS.items():
        try:
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                path,
                0,
                winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
            ):
                return name
        except OSError:
            continue
    return None


def _assert_admin_key(key) -> None:
    import winreg

    import win32api
    import win32security
    from pywintypes import error

    try:
        descriptor = win32api.RegGetKeySecurity(
            int(key),
            win32security.OWNER_SECURITY_INFORMATION
            | win32security.DACL_SECURITY_INFORMATION,
        )
        acl = descriptor.GetSecurityDescriptorDacl()
        owner = win32security.ConvertSidToStringSid(
            descriptor.GetSecurityDescriptorOwner()
        )
        control, _revision = descriptor.GetSecurityDescriptorControl()
        if (
            owner not in {_ADMINS, _SYSTEM}
            or not control & 0x1000  # SE_DACL_PROTECTED
            or acl is None
            or acl.GetAceCount() != 3
        ):
            raise PendingStateError("invalid repair registry permissions")
        permissions = {}
        for index in range(acl.GetAceCount()):
            (kind, flags), mask, sid = acl.GetAce(index)
            if kind != win32security.ACCESS_ALLOWED_ACE_TYPE or flags != 0:
                raise PendingStateError("invalid repair registry permissions")
            permissions[win32security.ConvertSidToStringSid(sid)] = mask
        if permissions != {
            _ADMINS: winreg.KEY_ALL_ACCESS,
            _SYSTEM: winreg.KEY_ALL_ACCESS,
            _AUTHENTICATED: winreg.KEY_READ,
        }:
            raise PendingStateError("invalid repair registry permissions")
    except (error, ValueError, TypeError) as exc:
        raise PendingStateError("invalid repair registry permissions") from exc


def _read(path: str, name: str) -> str | None:
    import winreg

    try:
        key = winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, path, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY
        )
    except FileNotFoundError:
        return None
    with key as opened:
        _assert_admin_key(opened)
        if path == _RECORD and winreg.QueryInfoKey(opened)[:2] == (0, 0):
            # This is the pre-write gap, not a completed or accepted repair.
            return None
        # A key that exists without its value is not evidence of a reboot.
        value, kind = winreg.QueryValueEx(opened, name)
        if kind != winreg.REG_SZ or not isinstance(value, str) or len(value) > 8192:
            raise PendingStateError("invalid repair registry value")
        return value


def _create(path: str, *, volatile: bool, allow_existing: bool = False):
    import winreg

    import win32api
    import win32security
    from pywintypes import SECURITY_ATTRIBUTES, error

    security = SECURITY_ATTRIBUTES()
    # An elevated caller's ordinary account must not own the journal or change its DACL.
    security.SECURITY_DESCRIPTOR = (
        win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
            "O:BAD:P(A;;KA;;;SY)(A;;KA;;;BA)(A;;KR;;;AU)", 1
        )
    )
    try:
        key, disposition = win32api.RegCreateKeyEx(
            winreg.HKEY_LOCAL_MACHINE,
            path,
            winreg.KEY_READ | winreg.KEY_WRITE | winreg.KEY_WOW64_64KEY,
            None,
            winreg.REG_OPTION_VOLATILE if volatile else winreg.REG_OPTION_NON_VOLATILE,
            security,
        )
    except error as exc:
        raise OSError("cannot create repair registry key") from exc
    if disposition != winreg.REG_CREATED_NEW_KEY and not (
        path == _ROOT and not volatile and allow_existing
    ):
        # Creating an existing key ignores the requested ACL and volatility.
        key.Close()
        raise PendingStateError("repair registry key already exists")
    return key


def _ensure_root() -> None:
    # RegCreateKeyEx creates missing intermediate keys with the same options.
    # Establish a non-volatile parent before requesting the volatile child.
    _create(_ROOT, volatile=False, allow_existing=True).Close()


def _set(key, name: str, value: str, *, durable: bool = True) -> None:
    import winreg

    winreg.SetValueEx(int(key), name, 0, winreg.REG_SZ, value)
    if durable:
        winreg.FlushKey(int(key))


def _delete(path: str, *, durable: bool) -> None:
    import winreg

    try:
        winreg.DeleteKeyEx(winreg.HKEY_LOCAL_MACHINE, path, winreg.KEY_WOW64_64KEY)
    except FileNotFoundError:
        return
    if durable:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            _ROOT,
            0,
            winreg.KEY_QUERY_VALUE | winreg.KEY_WOW64_64KEY,
        ) as key:
            winreg.FlushKey(key)


def _valid_item(item: Change, actions: set[str]) -> bool:
    previous, applied, start_type = item.previous, item.applied, item.start_type
    if item.kind == "child_enabled":
        return (
            item.kind in actions
            and previous is False
            and applied is True
            and start_type is None
        )
    if type(previous) is not int or type(applied) is not int:
        return False
    if item.kind == "rdp_local_disabled":
        return item.kind in actions and (previous, applied, start_type) == (1, 0, None)
    if item.kind == "term_service_disabled":
        return item.kind in actions and (previous, applied, start_type) == (4, 3, None)
    return (
        item.kind == "term_service_started"
        and bool(actions & {"term_service_disabled", "term_service_stopped"})
        and previous == 1
        and applied in {_START_PENDING, _STOP_PENDING, _RUNNING}
        and type(start_type) is int
        and start_type in {2, 3, 4}
    )


def load_record() -> Record | None:
    raw = _read(_RECORD, "Record")
    legacy = _read(_LEGACY, "Record")
    if raw is not None and legacy is not None:
        raise PendingStateError("conflicting Windows repair records")
    version = 2
    if raw is None:
        if legacy is None:
            return None
        raw = legacy
        version = 1
    try:
        obj = json.loads(raw)
        if (
            not isinstance(obj, dict)
            or type(obj.get("version")) is not int
            or obj["version"] != version
        ):
            raise ValueError
        for field in ("recordId", "bootToken"):
            if _IDENTIFIER.fullmatch(obj[field]) is None:
                raise ValueError
        if (
            obj["reason"] not in REASONS | {"repair_interrupted"}
            or datetime.fromisoformat(obj["createdAt"]).tzinfo is None
        ):
            raise ValueError
        changes = obj["changes"]
        items = obj["items"]
        evidence = obj["evidence"]
        if (
            not isinstance(changes, list)
            or not changes
            or len(set(changes)) != len(changes)
            or not set(changes) <= _ACTIONS
            or not isinstance(items, list)
            or not items
            or not isinstance(evidence, dict)
            or any(type(value) not in (int, str) for value in evidence.values())
        ):
            raise ValueError
        identity = {"servicePid", "serviceCreatedUs"}
        if evidence.keys() & identity and (
            version != 2
            or not all(
                type(evidence.get(field)) is int and evidence[field] > 0
                for field in identity
            )
        ):
            raise ValueError
        rows = tuple(Change(**item) for item in items)
        if len({row.kind for row in rows}) != len(rows) or not all(
            _valid_item(row, set(changes)) for row in rows
        ):
            raise ValueError
        return Record(**{**obj, "changes": tuple(changes), "items": rows})
    except (ValueError, TypeError, KeyError) as exc:
        raise PendingStateError("invalid pending Windows repair record") from exc


def same_boot(record: Record) -> bool:
    token = _read(_BOOT, "BootToken")
    if token is not None and _IDENTIFIER.fullmatch(token) is None:
        raise PendingStateError("invalid Windows boot token")
    return token == record.bootToken


def save(
    reason: Reason | Literal["repair_interrupted"],
    changes: frozenset[str],
    items: tuple[Change, ...],
    evidence: dict[str, str | int],
) -> Record:
    record = Record(
        2,
        uuid4().hex,
        uuid4().hex,
        reason,
        datetime.now(UTC).isoformat(),
        tuple(sorted(changes)),
        items,
        evidence,
    )
    created = []
    try:
        _ensure_root()
        boot = _create(_BOOT, volatile=True)
        created.append((_BOOT, False))
        try:
            _assert_admin_key(boot)
            _set(boot, "BootToken", record.bootToken, durable=False)
        finally:
            boot.Close()
        key = _create(_RECORD, volatile=False)
        created.append((_RECORD, True))
        try:
            _assert_admin_key(key)
            _set(key, "Record", json.dumps(asdict(record), separators=(",", ":")))
        finally:
            key.Close()
    except (OSError, PendingStateError):
        cleanup_error = None
        for path, durable in reversed(created):
            try:
                _delete(path, durable=durable)
            except OSError as exc:
                cleanup_error = exc
        if cleanup_error is not None:
            raise PendingCleanupError(
                "cannot clear partial Windows repair record"
            ) from cleanup_error
        raise
    return record


def update(record: Record) -> None:
    """持有机器锁时原位更新单个值；提交不另建键，也不先删除可恢复的旧值。"""
    import winreg

    with winreg.OpenKey(
        winreg.HKEY_LOCAL_MACHINE,
        _RECORD if record.version == 2 else _LEGACY,
        0,
        winreg.KEY_READ | winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY,
    ) as key:
        _assert_admin_key(key)
        _set(key, "Record", json.dumps(asdict(record), separators=(",", ":")))


def clear(record: Record) -> None:
    _delete(_RECORD if record.version == 2 else _LEGACY, durable=True)
    _delete(_BOOT, durable=False)


def clear_unwritten_keys() -> None:
    """仅持锁、确认没有修复记录时调用。旧版空键、内容损坏或 ACL 不符不能略过。"""
    import winreg

    for path in (_RECORD, _BOOT):
        try:
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                path,
                0,
                winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
            ) as key:
                _assert_admin_key(key)
                if path == _RECORD and winreg.QueryInfoKey(key)[:2] != (0, 0):
                    raise PendingStateError("repair record already exists")
        except FileNotFoundError:
            continue
        _delete(path, durable=path == _RECORD)


def _resolved_path(root: Path) -> Path:
    return root / "config" / "desktop-session" / "pending_reboot_resolved.json"


def is_resolved(root: Path, record: Record) -> bool:
    """跨开机后清理旧记录的提示，不是连接、提权或配置回读的依据。"""
    path = _resolved_path(root)
    try:
        info = path.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or getattr(info, "st_file_attributes", 0)
            & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or info.st_size > 128
        ):
            return False
        with path.open("rb") as stream:
            raw = stream.read(129)
        return len(raw) <= 128 and json.loads(raw.decode("utf-8")) == {
            "recordId": record.recordId
        }
    except (OSError, ValueError):
        return False


def valid_record_id(value: str) -> bool:
    return _IDENTIFIER.fullmatch(value) is not None


def remember_resolved(
    root: Path, record: Record, *, on_recorded: Callable[[], None] | None = None
) -> bool:
    """记录已通过的重启后复查；之后仍由实时环境检测决定能否连接。"""
    from app.utils.common.io import atomic_write

    path = _resolved_path(root)
    resolved = json.dumps({"recordId": record.recordId})
    try:
        if is_resolved(root, record):
            return True
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, resolved.encode())
        observed = is_resolved(root, record)
    except OSError:
        return False
    if observed and on_recorded is not None:
        on_recorded()
    return observed


def undo(
    record: Record,
    restore: Callable[[Change], Change | None],
) -> bool:
    """持有环境修复锁时调用；失败项继续保留供用户重试。"""
    # If the undo itself is interrupted, a healthy probe must not accept it.
    if not record.interrupted:
        record = replace(record, reason="repair_interrupted")
        update(record)
    remaining = []
    items = {item.kind: item for item in record.items}
    for kind in _ORDER:
        if (item := items.get(kind)) is not None:
            try:
                if (unrestored := restore(item)) is not None:
                    remaining.append(unrestored)
            except (OSError, PendingStateError):
                remaining.append(item)
    if not remaining:
        clear(record)
        return True

    update(replace(record, items=tuple(remaining)))
    return False
