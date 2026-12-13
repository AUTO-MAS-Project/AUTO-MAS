"""Read-only operation handoff and pre-Config restore. Standard library only."""

import hashlib
import json
import os
import re
import shutil
import stat
import struct
import tempfile
import unicodedata
import zipfile
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath

ROOTS = ("config", "data", "history")
ULID = re.compile(r"[0-7][0-9A-HJKMNP-TV-Z]{25}")


def archive_name(operation_id: str) -> str:
    if not ULID.fullmatch(operation_id):
        raise ValueError("Invalid operation ID")
    return f"backup/AUTO-MAS-op-{operation_id}.zip"


def hexdigest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def check_location(path: Path) -> None:
    # Reject symlinks and Windows junctions on the target or any existing ancestor,
    # while allowing legitimate Windows 8.3 short-path aliases of real directories.
    cur = Path(os.path.normpath(str(path.absolute())))
    while True:
        if cur.is_symlink() or (hasattr(cur, "is_junction") and cur.is_junction()):
            raise ValueError(f"Redirected operation path: {path}")
        parent = cur.parent
        if parent == cur:
            break
        cur = parent


def validate_name(name: str) -> None:
    parts = name.split("/")
    if parts[0] not in ROOTS or any(
        not part
        or part.endswith((" ", "."))
        or any(unicodedata.category(ch) == "Cc" or ch in '<>:"\\|?*' for ch in part)
        or PureWindowsPath(part).is_reserved()
        for part in parts
    ):
        raise ValueError(f"Unsafe archive path: {name!r}")


def validate_entries(archive: zipfile.ZipFile) -> dict[str, bool]:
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
        validate_name(name)
        mode = stat.S_IFMT(item.external_attr >> 16)
        if mode not in (0, stat.S_IFDIR if item.is_dir() else stat.S_IFREG):
            raise ValueError(f"Invalid entry type: {name}")
        if name.casefold() in folded or item.is_dir() and item.file_size:
            raise ValueError(f"Conflicting archive entry: {name}")
        folded.add(name.casefold())
        entries[name] = item.is_dir()
    for name in (*ROOTS, *(p.rpartition("/")[0] for p in entries if "/" in p)):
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


def managed_startup(data_root: Path) -> bool:
    path = _active_path(data_root)
    try:
        record = _record(path)
    except FileNotFoundError:
        return False
    if record.get("status") not in ("in_progress", "waiting_handoff"):
        return False
    operation_id = os.getenv("AUTO_MAS_OPERATION_ID")
    if operation_id and operation_id != record["operationId"]:
        raise ValueError("Managed operation does not match active record")
    return True


def _verified_backup(record: dict, operation_id: str) -> dict:
    backup = record.get("backup")
    if not (
        record["operationId"] == operation_id
        and isinstance(backup, dict)
        and backup.get("backupId") == operation_id
        and backup.get("restoreRequiredBeforeConfigLoad") is True
        and backup.get("directories") == list(ROOTS)
        and (backup.get("executor"), backup.get("verifiedAtStop"))
        in (
            ("python_online", "reused"),
            ("python_online", "rebacked_up"),
            ("runtime_startup", "created_quiescent"),
        )
        and backup.get("archivePath") == archive_name(operation_id)
    ):
        raise ValueError("Invalid operation restore manifest")
    return backup


@contextmanager
def _verified_archive(data_root: Path, backup: dict):
    archive_path = data_root / backup["archivePath"]
    check_location(archive_path)
    with archive_path.open("rb") as stream:
        if (
            backup.get("archiveSha256")
            != "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()
        ):
            raise ValueError("Operation archive SHA-256 mismatch")
        stream.seek(0)
        with zipfile.ZipFile(stream) as archive:
            yield archive


def read_hot_update_rollback_registry(
    app_root: Path, data_root: Path, operation_id: str
) -> str | None:
    """读取回退快照中的注册表，避开新环境改写后的实时配置。"""
    archive_name(operation_id)
    record = _record(app_root / "runtime-state/operations/active.json")
    if (
        record.get("kind") != "same_sdk_hot_update"
        or record.get("status") != "in_progress"
        or record.get("stage") not in ("verifying_boot", "rolling_back")
    ):
        raise ValueError("Operation is not eligible for hot update rollback")
    backup = _verified_backup(record, operation_id)
    with _verified_archive(data_root, backup) as archive:
        entries = validate_entries(archive)
        registry = next(
            (
                name
                for name in entries
                if name.casefold() == "config/plugin_registry.yaml"
            ),
            None,
        )
        if registry is None:
            return None
        info = archive.getinfo(registry)
        if info.is_dir() or info.file_size > 32 * 1024 * 1024:
            raise ValueError("Invalid archived plugin registry")
        return archive.read(info).decode("utf-8-sig")


def restore_before_config(data_root: Path) -> None:
    manifest = os.getenv("AUTO_MAS_RESTORE_MANIFEST")
    if not manifest:
        return
    operation_id = os.environ["AUTO_MAS_OPERATION_ID"]
    archive_name(operation_id)
    path = Path(os.path.normpath(manifest))
    expected_active = Path(os.path.normpath(str(_active_path(data_root))))
    if not path.is_absolute():
        raise ValueError("Unexpected operation restore manifest path")
    try:
        same_manifest = os.path.samefile(path, expected_active)
    except OSError as error:
        raise ValueError("Unexpected operation restore manifest path") from error
    if not same_manifest:
        raise ValueError("Unexpected operation restore manifest path")
    record = _record(path)
    if not (
        record.get("stage") == "rolling_back"
        and record.get("kind")
        in ("online_plugin_batch", "same_sdk_hot_update", "existing_install_repair")
    ):
        raise ValueError("Invalid operation restore manifest")
    backup = _verified_backup(record, operation_id)
    with (
        _verified_archive(data_root, backup) as archive,
        tempfile.TemporaryDirectory(dir=data_root) as tmp,
    ):
        entries = validate_entries(archive)
        staging = Path(tmp)
        for name, is_dir in entries.items():
            target = staging / name
            if is_dir:
                with archive.open(name + "/") as source:
                    if source.read(1):
                        raise ValueError(f"Nonempty directory entry: {name}")
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(name) as source, target.open("xb") as output:
                    shutil.copyfileobj(source, output)
                mode = archive.getinfo(name).external_attr >> 16
                target.chmod(0o600 | (mode & 0o111))
        # A hard stop between renames is retried from the same immutable ZIP.
        # Live roots are touched only after every file has passed ZIP CRC.
        for name in ROOTS:
            check_location(data_root / name)
        displaced = Path(
            tempfile.mkdtemp(prefix=".operation-displaced-", dir=data_root)
        )
        switched = []
        try:
            for name in ROOTS:
                live = data_root / name
                if live.exists():
                    live.rename(displaced / name)
                switched.append(name)
                (staging / name).rename(live)
        except OSError as error:
            rollback_failed = False
            for name in reversed(switched):
                live = data_root / name
                try:
                    if live.exists():
                        live.rename(staging / name)
                    retired = displaced / name
                    if retired.exists():
                        os.replace(retired, live)
                except OSError:
                    rollback_failed = True
            if rollback_failed:
                raise OSError(
                    f"Restore rollback incomplete; displaced roots retained at {displaced}"
                ) from error
            shutil.rmtree(displaced, ignore_errors=True)
            raise
        shutil.rmtree(displaced, ignore_errors=True)
