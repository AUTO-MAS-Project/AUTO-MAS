"""Read-only operation handoff and online backup validation. Standard library only."""

import hashlib
import json
import os
import re
import stat
import struct
import sys
import unicodedata
import zipfile
from pathlib import Path, PureWindowsPath

ROOTS = ("config", "data")
LEGACY_ROOTS = (*ROOTS, "history")
ULID = re.compile(r"[0-7][0-9A-HJKMNP-TV-Z]{25}")


def archive_name(operation_id: str) -> str:
    if not ULID.fullmatch(operation_id):
        raise ValueError("Invalid operation ID")
    return f"backup/AUTO-MAS-op-{operation_id}.zip"


def hexdigest(path: Path, buffer: memoryview | None = None) -> str:
    with path.open("rb", buffering=0) as stream:
        if buffer is None:
            return hashlib.file_digest(stream, "sha256").hexdigest()
        digest = hashlib.sha256()
        while size := stream.readinto(buffer):
            digest.update(buffer[:size])
        return digest.hexdigest()


def checked_lstat(path: str | Path) -> os.stat_result:
    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode) or (
        sys.platform == "win32"
        and info.st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT
    ):
        raise ValueError(f"Redirected operation path: {path}")
    return info


def check_location(path: Path) -> os.stat_result | None:
    """Check every component without following links and return the target's attributes."""
    target = os.path.abspath(path)
    current = target
    result = None
    while True:
        try:
            info = checked_lstat(current)
        except FileNotFoundError:
            # A missing target can still sit below a redirected parent.
            pass
        else:
            if current == target:
                result = info
        parent = os.path.dirname(current)
        if parent == current:
            return result
        current = parent


def validate_component(part: str) -> None:
    if (
        not part
        or part.endswith((" ", "."))
        or any(unicodedata.category(ch) == "Cc" or ch in '<>:"/\\|?*' for ch in part)
        or PureWindowsPath(part).is_reserved()
    ):
        raise ValueError(f"Unsafe archive path: {part!r}")


def validate_name(name: str, roots: tuple[str, ...] = ROOTS) -> None:
    parts = name.split("/")
    if parts[0] not in roots:
        raise ValueError(f"Unsafe archive path: {name!r}")
    for part in parts:
        validate_component(part)


def validate_entries(
    archive: zipfile.ZipFile, roots: tuple[str, ...] = ROOTS
) -> dict[str, bool]:
    # zipfile accepts a truncated EOCD comment; our producer uses it as
    # the physical source digest, so require the declared length in full.
    if archive.fp is None:
        raise ValueError("Closed operation archive")
    archive.fp.seek(-22 - len(archive.comment), os.SEEK_END)
    end = archive.fp.read(22)
    if end[:4] != b"PK\x05\x06" or struct.unpack_from("<H", end, 20)[0] != len(
        archive.comment
    ):
        raise ValueError("Truncated operation archive")
    entries: dict[str, bool] = {}
    folded = set()
    for item in archive.infolist():
        name = (
            item.orig_filename.removesuffix("/")
            if item.is_dir()
            else item.orig_filename
        )
        validate_name(name, roots)
        mode = stat.S_IFMT(item.external_attr >> 16)
        if mode not in (0, stat.S_IFDIR if item.is_dir() else stat.S_IFREG):
            raise ValueError(f"Invalid entry type: {name}")
        if name.casefold() in folded or item.is_dir() and item.file_size:
            raise ValueError(f"Conflicting archive entry: {name}")
        folded.add(name.casefold())
        entries[name] = item.is_dir()
    for name in (*roots, *(p.rpartition("/")[0] for p in entries if "/" in p)):
        if entries.get(name) is not True:
            raise ValueError(f"Missing directory: {name}")
    return entries


def _active_path(data_root: Path) -> Path:
    return (
        Path(os.getenv("AUTO_MAS_APP_ROOT", str(data_root)))
        / "runtime-state/operations/active.json"
    )


def _record(path: Path) -> dict:
    check_location(path)

    def unique_fields(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError("Duplicate active operation field")
        return fields

    record = json.loads(path.read_bytes(), object_pairs_hook=unique_fields)
    if not isinstance(record, dict) or not (
        type(record.get("schemaVersion")) is int
        and record["schemaVersion"] == 1
        and type(record.get("handoffProtocol")) is int
        and record["handoffProtocol"] == 1
        and record.get("writer") == "electron"
        and isinstance(record.get("operationId"), str)
        and ULID.fullmatch(record["operationId"])
    ):
        raise ValueError("Invalid active operation record")
    return record


def _managed_record(data_root: Path) -> dict | None:
    path = _active_path(data_root)
    try:
        record = _record(path)
    except FileNotFoundError:
        return None
    operation_id = os.getenv("AUTO_MAS_OPERATION_ID")
    if record.get("status") not in ("in_progress", "waiting_handoff"):
        if not (
            operation_id
            and record.get("stage") == "completed"
            and record.get("activationPending") is True
            and record.get("status") in ("ready", "rolled_back")
        ):
            return None
        # 已提交的重试只验证现役环境，不消费旧重载语境或再次提交变更。
        record = {
            **record,
            "stage": "rolling_back"
            if record["status"] == "rolled_back"
            else "verifying_boot",
            "activation_retry": True,
        }
    if operation_id and operation_id != record["operationId"]:
        raise ValueError("Managed operation does not match active record")
    return record


def verifying_plugin_batch(data_root: Path, *, rollback: bool = False) -> dict | None:
    """按启动阶段分别核对新候选和旧环境，回退时不消费重载语境。"""
    if not os.getenv("AUTO_MAS_OPERATION_ID"):
        return None
    record = _managed_record(data_root)
    if (
        record is not None
        and record.get("kind") == "online_plugin_batch"
        and record.get("stage") == ("rolling_back" if rollback else "verifying_boot")
    ):
        return record
    return None


def managed_startup(data_root: Path) -> bool:
    return _managed_record(data_root) is not None


def rolling_back(data_root: Path) -> bool:
    """Runtime 已按归档清单停稳还原。旧环境的发现范围只取决于其原有标记。"""
    record = _managed_record(data_root)
    return record is not None and record.get("stage") == "rolling_back"


def confirmed_uninstalls(data_root: Path) -> set[str]:
    """当前受管操作中用户确认卸载的插件标识；无活动操作或正在回滚时为空。"""
    record = _managed_record(data_root)
    if record is None or record.get("stage") == "rolling_back":
        return set()
    decisions = record.get("userDecisions")
    if not isinstance(decisions, dict):
        return set()
    names = decisions.get("confirmedUninstalls")
    if not isinstance(names, list):
        return set()
    return {name for name in names if isinstance(name, str) and name}
