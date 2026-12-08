"""Publish the drained backend's operation archive; never edit the handoff record."""

import hashlib
import os
import sqlite3
import stat
import tempfile
import zipfile
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from app.core.operation_restore import (
    ROOTS,
    archive_name,
    check_location,
    hexdigest,
    validate_entries,
    validate_name,
)

DATABASES = {
    "data/data.db",
    "data/history.db",
    "data/maafw_notifications/delivery.sqlite3",
}
SIDECARS = {db + suffix for db in DATABASES for suffix in ("-wal", "-shm", "-journal")}


class BackupPublicationError(OSError):
    """The source snapshot passed validation, but publication failed."""


def inventory(root: Path) -> dict[str, str | None]:
    entries: dict[str, str | None] = {}

    def visit(path: Path) -> None:
        name = path.relative_to(root).as_posix()
        validate_name(name)
        check_location(path)
        mode = path.lstat().st_mode
        if stat.S_ISDIR(mode):
            entries[name] = None
            for child in path.iterdir():
                visit(child)
        elif stat.S_ISREG(mode):
            entries[name] = hexdigest(path)
        else:
            raise ValueError(f"Unsupported operation backup entry: {name}")

    for directory in ROOTS:
        path = root / directory
        check_location(path)
        if path.exists():
            visit(path)
        else:
            entries[directory] = None
    return entries


def source_digest(entries: dict[str, str | None]) -> str:
    digest = hashlib.sha256()
    for name, value in sorted(entries.items()):
        digest.update((name + ("/" if value is None else "\0" + value) + "\n").encode())
    return "sha256:" + digest.hexdigest()


def _backup_progress(status: int, remaining: int, total: int) -> None:
    if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        raise sqlite3.OperationalError("Database still locked after drain")


def publish_backup(root: Path, operation_id: str) -> dict:
    relative = archive_name(operation_id)
    final = root / relative
    check_location(final)
    final.parent.mkdir(exist_ok=True)
    before = inventory(root)
    with (
        tempfile.TemporaryDirectory(dir=final.parent) as scratch,
        tempfile.NamedTemporaryFile(
            dir=final.parent, suffix=".tmp", delete=False
        ) as temporary,
    ):
        path = Path(temporary.name)
        try:
            with zipfile.ZipFile(
                temporary, "w", compression=zipfile.ZIP_DEFLATED
            ) as archive:
                expected = {}
                for name, value in before.items():
                    if value is None:
                        archive.mkdir(name + "/")
                    elif name in DATABASES:
                        source = (root / name).as_uri() + "?mode=ro"
                        snapshot = Path(scratch) / Path(name).name
                        with (
                            closing(sqlite3.connect(source, uri=True)) as db,
                            closing(sqlite3.connect(snapshot)) as out,
                        ):
                            db.backup(out, pages=256, progress=_backup_progress)
                        archive.write(snapshot, name)
                    elif name in SIDECARS:
                        if name.rsplit("-", 1)[0] not in before:
                            raise ValueError(f"Orphaned database sidecar: {name}")
                        continue
                    else:
                        archive.write(root / name, name)
                    expected[name] = value is None
                # A SQLite reader can change shm read marks. Such changes force a
                # physical rebackup at stop even if the logical data was unchanged.
                after = inventory(root)
                digest = source_digest(before) if before == after else ""
                archive.comment = digest.encode("ascii")
            temporary.flush()
            os.fsync(temporary.fileno())
            temporary.close()
            with zipfile.ZipFile(path) as archive:
                if (
                    validate_entries(archive) != expected
                    or archive.testzip() is not None
                ):
                    raise ValueError("Invalid operation backup ZIP")
            archive_hash = "sha256:" + hexdigest(path)
            try:
                os.replace(path, final)
            except OSError as error:
                raise BackupPublicationError(
                    "Unable to publish operation archive"
                ) from error
        finally:
            temporary.close()
            path.unlink(missing_ok=True)
    return {
        "backup": {
            "executor": "python_online",
            "backupId": operation_id,
            "archivePath": relative,
            "archiveSha256": archive_hash,
            "directories": list(ROOTS),
            "completedAt": datetime.now(UTC).isoformat(),
            "verifiedAtStop": "pending",
            "restoreRequiredBeforeConfigLoad": True,
        },
        "sourceDigest": digest,
    }
