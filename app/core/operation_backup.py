"""Publish the drained backend's operation archive; never edit the handoff record."""

import hashlib
import io
import os
import shutil
import sqlite3
import stat
import tempfile
import zipfile
import zlib
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing, nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import batched
from pathlib import Path
from time import perf_counter, time_ns
from typing import BinaryIO

import psutil

from app.core.operation_restore import (
    LEGACY_ROOTS,
    ROOTS,
    _active_path,
    _record,
    archive_name,
    check_location,
    checked_lstat,
    hexdigest,
    validate_component,
    validate_entries,
)
from app.utils import get_logger

logger = get_logger("操作备份")

_DEFLATE_LEVEL = 3
_CHUNK_SIZE = 256 * 1024
_SCAN_BATCH_SIZE = 32
_SCAN_WINDOW = 16


def _worker_budget() -> int:
    """最多使用进程可用逻辑处理器的一半，给桌面和模拟器留出余量。"""
    cpus = os.cpu_count() or 1
    if hasattr(psutil.Process, "cpu_affinity"):
        try:
            cpus = len(psutil.Process().cpu_affinity()) or cpus
        except (psutil.Error, OSError, NotImplementedError):
            # 无法查询亲和性时按系统报告的逻辑处理器数量估算。
            pass
    return max(1, min(4, cpus // 2))


# 资源包和常见媒体本身已经压缩，直接写入 ZIP，仍参与完整性校验和还原。
_STORED_SUFFIXES = frozenset(
    ".7z .apk .bz2 .gz .jar .rar .whl .xz .zip .zst "
    ".avif .gif .jpeg .jpg .png .webp .aac .flac .m4a .mkv .mov .mp3 .mp4 .ogg .webm".split()
)

DATABASES = {
    "data/data.db",
    "data/history.db",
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


class _SnapshotDirectoryChanged(ValueError):
    """与上次快照相比目录身份变化，区别于本次遍历期间的目录替换。"""


type _Stamp = tuple[int, int, int, int]


@dataclass
class BackupSnapshot:
    roots: tuple[str, ...] = ROOTS

    @classmethod
    def from_operation(cls, active: dict) -> "BackupSnapshot":
        # 旧 Electron 未声明范围时沿用三目录。禁止把清单内任意路径交给扫描器。
        roots = active.get("backup", {}).get("directories", list(LEGACY_ROOTS))
        if roots not in (list(ROOTS), list(LEGACY_ROOTS)):
            raise ValueError("操作备份目录清单无效")
        return cls(roots=tuple(roots))

    # 两秒窗口覆盖粗粒度时间戳。若外部原地等长改写旧文件并恢复原 mtime，
    # 仅凭这些元数据无法识别，Windows 上的 st_ctime 也只是创建时间。
    cutoff: int = field(default_factory=lambda: time_ns() - 2_000_000_000)
    metadata: dict[str, _Stamp | None] = field(default_factory=dict)
    entries: dict[str, str | None] = field(default_factory=dict)


def inventory(root: Path, *, check_space: bool = False) -> dict[str, str | None]:
    return _scan(root, check_space=check_space)


def _scan(
    root: Path,
    *,
    check_space: bool = False,
    roots: tuple[str, ...] = ROOTS,
    capture: BackupSnapshot | None = None,
    reuse: BackupSnapshot | None = None,
    written: set[Path] | None = None,
) -> dict[str, str | None]:

    def scan(
        batch: tuple[_Entry, ...],
    ) -> tuple[dict[str, str | None], list[_Entry], dict[str, _Stamp | None], int, int]:
        metadata: dict[str, _Stamp | None] = {}
        entries: dict[str, str | None] = {}
        children: list[_Entry] = []
        recheck: dict[Path, os.stat_result] = {}
        # 每批只分配一次读缓冲区，避免为成千上万个小文件反复分配和清零。
        buffer = None
        size = scratch = 0
        for name, parent in batch:
            path = root / name
            info = _check_entry(path, parent, recheck)
            stamp = (
                None
                if info is None
                else (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
            )
            if capture is not None:
                metadata[name] = stamp
            # 水印把缺失的根编码为空目录，仍须辨别两次遍历之间的增删。
            if (
                reuse
                and name in roots
                and (reuse.metadata[name] is None) != (info is None)
            ):
                raise _SnapshotDirectoryChanged(f"Backup directory changed: {path}")
            if info is None:
                entries[name] = None
                continue
            if check_space:
                size += 4096 + info.st_size
                if name in DATABASES:
                    scratch += info.st_size
            if stat.S_ISDIR(info.st_mode):
                if (
                    reuse
                    and (old := reuse.metadata.get(name))
                    and old[1]
                    and old[:2] != (info.st_dev, info.st_ino)
                ):
                    raise _SnapshotDirectoryChanged(f"Backup directory changed: {path}")
                entries[name] = None
                for child in os.listdir(path):
                    validate_component(child)
                    children.append((f"{name}/{child}", info))
            elif stat.S_ISREG(info.st_mode):
                if capture is not None or (reuse and name in SIDECARS):
                    entries[name] = ""
                elif (
                    reuse
                    and info.st_ino
                    and 0 < info.st_mtime_ns < reuse.cutoff
                    and reuse.metadata.get(name) == stamp
                    and (not written or path not in written)
                ):
                    entries[name] = reuse.entries[name]
                else:
                    if buffer is None:
                        buffer = memoryview(bytearray(_CHUNK_SIZE))
                    entries[name] = hexdigest(path, buffer)
            else:
                raise ValueError(f"Unsupported operation backup entry: {name}")
        for directory, parent_info in recheck.items():
            final = check_location(directory)
            if final is None or not os.path.samestat(parent_info, final):
                raise ValueError(f"Backup directory changed: {directory}")
        return entries, children, metadata, size, scratch

    # 同层按批并行读取，避免为每个小文件单独调度。由调用线程汇总，失败时不交付部分清单。
    entries: dict[str, str | None] = {}
    size = scratch = 0
    level: list[_Entry] = [(name, None) for name in roots]
    workers = min(2, _worker_budget())
    with ThreadPoolExecutor(workers) if workers > 1 else nullcontext() as pool:
        while level:
            # Python 3.12 的 Executor.map 会立即提交整个输入。限制在途批次，
            # 避免宽目录一次性创建大量 Future 和系统句柄。
            batches = batched(level, _SCAN_BATCH_SIZE)
            level = []
            for window in batched(batches, _SCAN_WINDOW):
                results = pool.map(scan, window) if pool else map(scan, window)
                for part, children, metadata, total, db_size in results:
                    if capture is not None:
                        capture.metadata.update(metadata)
                    entries.update(part)
                    level.extend(children)
                    size += total
                    scratch += db_size
    if check_space:
        _require_space(root, size, scratch=scratch)
    return entries


def batch_digest(
    root: Path,
    snapshot: BackupSnapshot | None,
    written: set[Path] | None = None,
    *,
    unchanged: bool = False,
) -> str:
    # 只规范化一次根目录和本轮写入的路径。WindowsPath 比较时会忽略大小写。
    root = Path(os.path.abspath(root))
    roots = snapshot.roots if snapshot else ROOTS
    if written:
        written = {Path(os.path.abspath(path)) for path in written}
    try:
        entries = (
            _scan(root, roots=roots, reuse=snapshot, written=written)
            if snapshot and snapshot.metadata
            else _scan(root, roots=roots)
        )
    except _SnapshotDirectoryChanged:
        if unchanged:
            raise
        # 拆卸钩子可以重建目录。退出回执描述当前目录树，不再复用拆卸前的摘要。
        entries = _scan(root, roots=roots)
    for name in SIDECARS:
        entries.pop(name, None)
        if (
            not name.endswith("-shm")
            and (info := check_location(root / name))
            and info.st_size
        ):
            return ""
    if unchanged and snapshot and snapshot.metadata and entries != snapshot.entries:
        return ""
    return source_digest(entries)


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


def _deflate_chunk(data: bytes, dictionary: bytes) -> bytes:
    # 各块字节对齐但不结束流。沿用上一块末尾 32 KiB 滑动窗口，允许跨块匹配。
    codec = zlib.compressobj(_DEFLATE_LEVEL, wbits=-15, zdict=dictionary)
    return codec.compress(data) + codec.flush(zlib.Z_SYNC_FLUSH)


class _ParallelDeflate:
    """按提交顺序交付压缩块，限制排队数据量，与文件总长度无关。"""

    def __init__(self, pool: ThreadPoolExecutor, workers: int):
        self.pool = pool
        self.workers = workers
        self.pending: deque[Future[bytes]] = deque()
        self.tail = b""

    def compress(self, data: bytes) -> bytes:
        self.pending.append(self.pool.submit(_deflate_chunk, data, self.tail))
        self.tail = data[-32768:]
        if len(self.pending) < self.workers:
            return b""
        return self.pending.popleft().result()

    def flush(self) -> bytes:
        # 每个 ZIP 条目只有一个终止块。
        return b"".join(f.result() for f in self.pending) + zlib.compress(
            b"", wbits=-15
        )


class _HashWriter(io.BufferedIOBase):
    """刻意不提供 tell/seek，让 zipfile 用数据描述符追加 CRC 和大小，避免改写已哈希的头。"""

    def __init__(self, stream: BinaryIO):
        self.stream = stream
        self.digest = hashlib.sha256()

    def writable(self) -> bool:
        return True

    def write(self, data):
        n = self.stream.write(data)
        if n != len(data):
            raise OSError("Short operation archive write")
        self.digest.update(data)
        return n


def _write_file(
    archive: zipfile.ZipFile,
    path: Path,
    name: str,
    pool: ThreadPoolExecutor | None,
    workers: int,
    expected: _Stamp | None = None,
) -> str:
    if expected is not None:
        if expected[1]:
            checked_lstat(path)
        else:
            # 无可用文件编号时，仍逐项复查所有祖先。
            check_location(path)
    info = zipfile.ZipInfo.from_file(path, name)
    if path.suffix.lower() not in _STORED_SUFFIXES:
        info.compress_type = zipfile.ZIP_DEFLATED
        # Python 3.12 传入 ZipInfo 时不会继承 ZipFile 的级别，且尚无公开的 compress_level。
        info._compresslevel = _DEFLATE_LEVEL
    digest = hashlib.sha256()
    with path.open("rb") as source, archive.open(info, "w") as writer:
        if expected is not None and expected[1]:
            opened = os.fstat(source.fileno())
            if (opened.st_dev, opened.st_ino) != expected[:2]:
                raise ValueError(f"Backup file changed: {path}")
        # 只替换大文件的压缩器，哈希始终按读取顺序更新。
        if (
            pool
            and info.compress_type == zipfile.ZIP_DEFLATED
            and info.file_size >= 1024 * 1024
            and hasattr(writer, "_compressor")
        ):
            writer._compressor = _ParallelDeflate(pool, workers)
        while chunk := source.read(_CHUNK_SIZE):
            digest.update(chunk)
            writer.write(chunk)
    return digest.hexdigest()


def _pack_files(
    root: Path,
    scratch: Path,
    archive: zipfile.ZipFile,
    capture: BackupSnapshot,
) -> dict[str, bool]:
    before = capture.entries
    expected: dict[str, bool] = {}
    workers = _worker_budget()
    # 打包完成即回收压缩线程，避免与后续清单扫描的线程池重叠。
    with ThreadPoolExecutor(workers) if workers > 1 else nullcontext() as pool:
        for name, value in before.items():
            if value is None:
                archive.mkdir(name + "/")
            elif name in DATABASES:
                check_location(root / name)
                # SQLite backup 会改写快照页头。水印必须对应原库字节，不能拿快照代替。
                before[name] = hexdigest(root / name)
                source = (root / name).as_uri() + "?mode=ro"
                snapshot = scratch / Path(name).name
                with (
                    closing(sqlite3.connect(source, uri=True)) as db,
                    closing(sqlite3.connect(snapshot)) as out,
                ):
                    db.backup(out, pages=256, progress=_backup_progress)
                _write_file(archive, snapshot, name, pool, workers)
            elif name in SIDECARS:
                if name.rsplit("-", 1)[0] not in before:
                    raise ValueError(f"Orphaned database sidecar: {name}")
                continue
            else:
                before[name] = _write_file(
                    archive, root / name, name, pool, workers, capture.metadata[name]
                )
            expected[name] = value is None
    return expected


def publish_online_backup(root: Path, operation_id: str) -> dict:
    """无生命周期计划的旧入口也遵循 Electron 已协商的目录范围。"""
    path = _active_path(root)
    if check_location(path) is None:
        snapshot = BackupSnapshot(roots=LEGACY_ROOTS)
    else:
        active = _record(path)
        if active["operationId"] != operation_id:
            raise ValueError("操作备份编号与当前批次不一致")
        snapshot = BackupSnapshot.from_operation(active)
    return publish_backup(root, operation_id, snapshot=snapshot)


def publish_backup(
    root: Path, operation_id: str, *, snapshot: BackupSnapshot | None = None
) -> dict:
    relative = archive_name(operation_id)
    final = root / relative
    check_location(final)
    final.parent.mkdir(exist_ok=True)
    started = perf_counter()
    checkpoint_databases(root)
    snapshot = snapshot or BackupSnapshot()
    snapshot.entries = before = _scan(
        root, roots=snapshot.roots, check_space=True, capture=snapshot
    )
    with (
        tempfile.TemporaryDirectory(dir=final.parent) as scratch,
        tempfile.NamedTemporaryFile(
            dir=final.parent, suffix=".tmp", delete=False
        ) as temporary,
    ):
        path = Path(temporary.name)
        try:
            # 在线备份期间暂停接单，使用较快的 Deflate 级别，保持现有 ZIP 恢复格式。
            # 包装底层二进制流，关闭和发布仍由临时文件的持有者负责。
            sink = _HashWriter(temporary.file)
            with zipfile.ZipFile(
                sink,
                "w",
                compression=zipfile.ZIP_DEFLATED,
            ) as archive:
                pack_started = perf_counter()
                expected = _pack_files(root, Path(scratch), archive, snapshot)
                pack_time = perf_counter() - pack_started
                for name in SIDECARS:
                    before.pop(name, None)
                digest = batch_digest(root, snapshot, unchanged=True)
                archive.comment = digest.encode("ascii")
            del archive
            temporary.flush()
            os.fsync(temporary.fileno())
            temporary.close()
            with zipfile.ZipFile(path) as archive:
                if (
                    validate_entries(archive, snapshot.roots) != expected
                    or archive.testzip() is not None
                ):
                    raise ValueError("Invalid operation backup ZIP")
            archive_hash = "sha256:" + sink.digest.hexdigest()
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
            "directories": list(snapshot.roots),
            "completedAt": datetime.now(UTC).isoformat(),
            "verifiedAtStop": "pending",
            "restoreRequiredBeforeConfigLoad": True,
        },
        "sourceDigest": digest,
    }
