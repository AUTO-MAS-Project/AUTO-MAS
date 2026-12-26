"""Publish the drained backend's operation archive; never edit the handoff record."""

import hashlib
import os
import shutil
import sqlite3
import stat
import tempfile
import zipfile
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter

from app.core.operation_restore import (
    ROOTS,
    archive_name,
    check_location,
    hexdigest,
    validate_entries,
    validate_name,
)
from app.utils import get_logger

logger = get_logger("操作备份")

# 资源包和常见媒体本身已经压缩，直接写入 ZIP，仍参与完整性校验和还原。
_STORED_SUFFIXES = frozenset(
    ".7z .apk .bz2 .gz .jar .rar .whl .xz .zip .zst "
    ".avif .gif .jpeg .jpg .png .webp .aac .flac .m4a .mkv .mov .mp3 .mp4 .ogg .webm".split()
)

DATABASES = {
    "data/data.db",
    "data/history.db",
    "data/maafw_notifications/delivery.sqlite3",
}
SIDECARS = {db + suffix for db in DATABASES for suffix in ("-wal", "-shm", "-journal")}


class BackupSpaceError(OSError):
    """备份尚未交付，当前环境可继续接单。"""


def _require_space(root: Path, size: int, *, scratch: int) -> None:
    # 新 ZIP 发布前与原包共存；保留完整展开空间，另计 SQLite 临时快照。
    required = 2 * size + scratch + max(512 * 1024**2, size // 20)
    free = shutil.disk_usage(root).free
    if free < required:
        raise BackupSpaceError(
            f"数据目录所在磁盘空间不足，备份和恢复预计需要 {required / 1024**3:.2f} GiB，"
            f"当前可用 {free / 1024**3:.2f} GiB，请释放空间后重试"
        )


def inventory(root: Path, *, check_space: bool = False) -> dict[str, str | None]:
    entries: dict[str, str | None] = {}

    size = scratch = 0

    def visit(path: Path, *, optional: bool = False) -> None:
        nonlocal size, scratch
        name = path.relative_to(root).as_posix()
        validate_name(name)
        info = check_location(path)
        if info is None:
            if optional:
                entries[name] = None
                return
            raise FileNotFoundError(path)
        mode = info.st_mode
        if check_space:
            size += 4096 + info.st_size
            if name in DATABASES:
                scratch += info.st_size
        if stat.S_ISDIR(mode):
            entries[name] = None
            for child in path.iterdir():
                visit(child)
        elif stat.S_ISREG(mode):
            entries[name] = hexdigest(path)
        else:
            raise ValueError(f"Unsupported operation backup entry: {name}")

    for directory in ROOTS:
        visit(root / directory, optional=True)
    if check_space:
        _require_space(root, size, scratch=scratch)
    return entries


def source_digest(entries: dict[str, str | None]) -> str:
    digest = hashlib.sha256()
    for name, value in sorted(entries.items()):
        digest.update((name + ("/" if value is None else "\0" + value) + "\n").encode())
    return "sha256:" + digest.hexdigest()


def _backup_progress(status: int, remaining: int, total: int) -> None:
    if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        raise sqlite3.OperationalError("Database still locked after drain")


def checkpoint_databases(root: Path) -> None:
    for name in sorted(DATABASES):
        source_path = root / name
        wal = source_path.with_name(source_path.name + "-wal")
        for entry in (
            source_path,
            wal,
            root / (name + "-shm"),
            root / (name + "-journal"),
        ):
            check_location(entry)
        if source_path.is_file() and wal.is_file():
            with closing(
                sqlite3.connect(source_path.as_uri() + "?mode=rw", uri=True)
            ) as db:
                busy, _, _ = db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                if busy:
                    raise sqlite3.OperationalError(
                        "Database checkpoint still busy after drain"
                    )


def publish_backup(root: Path, operation_id: str) -> dict:
    relative = archive_name(operation_id)
    final = root / relative
    check_location(final)
    final.parent.mkdir(exist_ok=True)
    started = perf_counter()
    checkpoint_databases(root)
    before = inventory(root, check_space=True)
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
                pack_started = perf_counter()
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
                    elif Path(name).suffix.lower() in _STORED_SUFFIXES:
                        archive.write(
                            root / name, name, compress_type=zipfile.ZIP_STORED
                        )
                    else:
                        archive.write(root / name, name)
                    expected[name] = value is None
                pack_time = perf_counter() - pack_started
                # A clean last close discards empty WALs and their transient indexes.
                after = inventory(root)
                reusable = all(
                    not (root / name).is_file() or (root / name).stat().st_size == 0
                    for name in SIDECARS
                    if not name.endswith("-shm")
                )
                durable_before = {
                    name: value
                    for name, value in before.items()
                    if name not in SIDECARS
                }
                durable_after = {
                    name: value for name, value in after.items() if name not in SIDECARS
                }
                digest = (
                    source_digest(durable_before)
                    if reusable and durable_before == durable_after
                    else ""
                )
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
            os.replace(path, final)
        finally:
            temporary.close()
            path.unlink(missing_ok=True)
    logger.info(
        "在线备份耗时 {:.2f}s，其中打包 {:.2f}s", perf_counter() - started, pack_time
    )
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
