"""Publish the drained backend's operation archive; never edit the handoff record."""

import hashlib
import os
import sqlite3
import stat
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, nullcontext
from datetime import UTC, datetime
from itertools import batched
from pathlib import Path

import psutil

from app.core.operation_restore import (
    ROOTS,
    archive_name,
    check_location,
    checked_lstat,
    hexdigest,
    validate_component,
    validate_entries,
)

DATABASES = {
    "data/data.db",
    "data/history.db",
    "data/maafw_notifications/delivery.sqlite3",
}
SIDECARS = {db + suffix for db in DATABASES for suffix in ("-wal", "-shm", "-journal")}


_CHUNK_SIZE = 256 * 1024
_SCAN_BATCH_SIZE = 32
_SCAN_WINDOW = 16


def _scan_workers() -> int:
    """最多使用进程可用逻辑处理器的一半，给桌面和模拟器留出余量。"""
    cpus = os.cpu_count() or 1
    if hasattr(psutil.Process, "cpu_affinity"):
        try:
            cpus = len(psutil.Process().cpu_affinity()) or cpus
        except (psutil.Error, OSError, NotImplementedError):
            # 无法查询亲和性时按系统报告的逻辑处理器数量估算。
            pass
    return max(1, min(2, cpus // 2))


type _Entry = tuple[str, os.stat_result | None]


def _check_entry(
    path: Path, parent: os.stat_result | None, recheck: dict[Path, os.stat_result]
) -> os.stat_result | None:
    # 只有顶层目录允许缺失。文件系统不提供文件编号时仍逐项检查整条路径。
    if parent is None or not parent.st_ino:
        info = check_location(path)
        if info is None and parent is not None:
            raise FileNotFoundError(path)
        return info

    # 读取前逐项检查叶节点和父目录身份，记录同批兄弟节点共用的路径，读完再复查。
    info = checked_lstat(path)
    directory = path.parent
    if not os.path.samestat(parent, checked_lstat(directory)):
        raise ValueError(f"Backup directory changed: {directory}")
    recheck[directory] = parent
    return info


def inventory(root: Path) -> dict[str, str | None]:
    def scan(
        batch: tuple[_Entry, ...],
    ) -> tuple[dict[str, str | None], list[_Entry]]:
        entries: dict[str, str | None] = {}
        children: list[_Entry] = []
        recheck: dict[Path, os.stat_result] = {}
        # 每批只分配一次读缓冲区，避免为成千上万个小文件反复分配和清零。
        buffer = memoryview(bytearray(_CHUNK_SIZE))
        for name, parent in batch:
            path = root / name
            info = _check_entry(path, parent, recheck)
            if info is None:
                entries[name] = None
                continue
            if stat.S_ISDIR(info.st_mode):
                entries[name] = None
                for child in os.listdir(path):
                    validate_component(child)
                    children.append((f"{name}/{child}", info))
            elif stat.S_ISREG(info.st_mode):
                entries[name] = hexdigest(path, buffer)
            else:
                raise ValueError(f"Unsupported operation backup entry: {name}")
        for directory, parent_info in recheck.items():
            final = check_location(directory)
            if final is None or not os.path.samestat(parent_info, final):
                raise ValueError(f"Backup directory changed: {directory}")
        return entries, children

    # 同层按批并行读取，避免为每个小文件单独调度。由调用线程汇总，失败时不交付部分清单。
    entries: dict[str, str | None] = {}
    level: list[_Entry] = [(name, None) for name in ROOTS]
    workers = _scan_workers()
    with ThreadPoolExecutor(workers) if workers > 1 else nullcontext() as pool:
        while level:
            # Python 3.12 的 Executor.map 会立即提交整个输入。限制在途批次，
            # 避免宽目录一次性创建大量 Future 和系统句柄。
            batches = batched(level, _SCAN_BATCH_SIZE)
            level = []
            for window in batched(batches, _SCAN_WINDOW):
                results = pool.map(scan, window) if pool else map(scan, window)
                for part, children in results:
                    entries.update(part)
                    level.extend(children)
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
    checkpoint_databases(root)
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
                # A clean last close discards empty WALs and their transient indexes.
                after = inventory(root)
                reusable = all(
                    not (root / name).is_file() or (root / name).stat().st_size == 0
                    for name in SIDECARS
                    if not name.endswith("-shm")
                )
                # 两份清单仅在这里比较，移除临时文件后直接复用，避免再复制整张表。
                for name in SIDECARS:
                    before.pop(name, None)
                    after.pop(name, None)
                digest = source_digest(before) if reusable and before == after else ""
                archive.comment = digest.encode("ascii")
            # ZipFile 关闭后仍持有完整目录。读回校验前释放写入目录和扫描清单。
            del archive, before, after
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
