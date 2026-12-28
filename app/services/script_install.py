#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team
#   SPDX-License-Identifier: AGPL-3.0-or-later

"""脚本发行包的校验、隔离展开和可恢复目录切换，不执行包内程序。"""

import asyncio
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import threading
import zipfile
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

from app.core import Config
from app.utils import update_files


InstallerProgress = Callable[[str], Awaitable[None]]


_CONSOLE_CLEANUP_INTERVAL = 5
_console_cleanup_tasks: set[asyncio.Task] = set()


def _console_directory() -> Path:
    return Path(tempfile.gettempdir()) / "native-installer-console"


def _remove_console_file(path: Path) -> bool:
    try:
        path.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def _defer_console_cleanup(path: Path) -> None:
    from app.utils.common.process.scope import detached_process_context

    async def retry() -> None:
        while not _remove_console_file(path):
            await asyncio.sleep(_CONSOLE_CLEANUP_INTERVAL)

    task = asyncio.create_task(retry(), context=detached_process_context())
    _console_cleanup_tasks.add(task)
    task.add_done_callback(_console_cleanup_tasks.discard)


def recover_installer_console_files() -> None:
    """启动时仅回收已退出宿主的专属文件；不碰其他活跃实例。"""
    import psutil

    from app.utils import get_logger

    try:
        for path in _console_directory().glob("installer-*.log"):
            match = re.fullmatch(r"installer-(\d+)-[a-zA-Z0-9_]+\.log", path.name)
            if match is None or psutil.pid_exists(int(match.group(1))):
                continue
            if not _remove_console_file(path):
                _defer_console_cleanup(path)
    except OSError:
        get_logger("原生安装器").warning("无法扫描残留控制台文件")


def sanitize_installer_output(text: str) -> str:
    """安装器可能输出 URL、CDK 等凭据，过滤后才能写入问题包。"""
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
    text = re.sub(r"(?i)\bhttps?://\S+", "[URL 已隐藏]", text)
    text = re.sub(
        r"""(?i)(\b(?:cdk|token|password|authorization|signature|secret|api[_-]?key)\b\s*["']?\s*[:=]\s*)(?:"[^"]*"|'[^']*'|[^\s,;]+)""",
        r"\1[已隐藏]",
        text,
    )
    return "".join(char for char in text if char.isprintable()).strip()[:2000]


@asynccontextmanager
async def capture_installer_console(
    label: str, *, on_progress: InstallerProgress | None = None
) -> AsyncIterator[BinaryIO]:
    """重定向 stdout/stderr 到独立文件并实时观察，不改变进程所有权。

    不使用 PIPE：进程退出不依赖继承输出句柄的子进程关闭管道。
    脱敏输出进入宿主日志，随问题包导出；原始临时文件不导出。
    """
    from app.utils import get_logger
    from app.utils.common.process.runner import decode_bytes

    logger = get_logger("原生安装器")
    directory = _console_directory()
    directory.mkdir(parents=True, exist_ok=True)
    fd, filename = tempfile.mkstemp(
        prefix=f"installer-{os.getpid()}-", suffix=".log", dir=directory
    )
    latest = ""
    pending = bytearray()
    started = asyncio.get_running_loop().time()
    saw_output = False
    try:
        with os.fdopen(fd, "wb", buffering=0) as writer, open(filename, "rb") as reader:

            def emit(raw: bytes) -> None:
                nonlocal latest, saw_output
                line = sanitize_installer_output(decode_bytes(raw))
                if line:
                    saw_output = True
                    latest = line
                    logger.info(f"[{label}] {line}")

            def drain(limit: int, *, final: bool = False) -> None:
                pending.extend(reader.read(limit))
                data = bytes(pending).replace(b"\r", b"\n")
                lines = data.split(b"\n")
                pending.clear()
                pending.extend(lines.pop())
                for line in lines:
                    emit(line)
                if final or len(pending) >= 8192:
                    emit(bytes(pending))
                    pending.clear()

            async def monitor() -> None:
                while True:
                    drain(65536)
                    if on_progress is not None:
                        elapsed = int(asyncio.get_running_loop().time() - started)
                        message = f"{label}运行中（{elapsed} 秒）"
                        if latest:
                            message += f"：{latest[:180]}"
                        try:
                            await on_progress(message)
                        except Exception:
                            logger.warning(f"[{label}] 进度回调失败，继续观察安装器")
                    await asyncio.sleep(1)

            watcher = asyncio.create_task(monitor())
            try:
                yield writer
            finally:
                watcher.cancel()
                try:
                    await asyncio.gather(watcher, return_exceptions=True)
                finally:
                    try:
                        drain(1024 * 1024, final=True)
                        if reader.read(1):
                            logger.warning(f"[{label}] 控制台末尾输出过多，已截断")
                        if not saw_output:
                            logger.warning(f"[{label}] 本次未捕获 stdout/stderr")
                    except OSError:
                        logger.warning(f"[{label}] 无法读取控制台末尾输出")
    finally:
        if not _remove_console_file(Path(filename)):
            _defer_console_cleanup(Path(filename))
            logger.warning(f"[{label}] 临时控制台文件已交由宿主延迟回收")


class InstallUnsafeError(RuntimeError):
    """不能确认安装完整或仍有进程访问，必须停止启动。"""


@dataclass
class _InstallationWork:
    key: str = ""
    active: bool = True
    workers: set[asyncio.Task] = field(default_factory=set)


_installation_work: ContextVar[tuple[_InstallationWork, ...]] = ContextVar(
    "installation_work", default=()
)


def _workers_finished(workers: set[asyncio.Task]) -> asyncio.Task:
    from app.utils.common.process.scope import detached_process_context

    async def finished() -> None:
        # 文件线程抛错也表示已停写；错误现场仍由安装事务标记保护。
        await asyncio.gather(*workers, return_exceptions=True)

    return asyncio.create_task(finished(), context=detached_process_context())


_pending_processes: dict[str, asyncio.Future | None] = {}
_deferred_locks: dict[str, list[BinaryIO]] = {}
_process_lock = threading.Lock()


def assert_no_pending_process(root: Path) -> None:
    """后台安装仍在收尾时，禁止同一安装的恢复、启动与再次写入。"""
    with _process_lock:
        key = _key(root)
        if key in _pending_processes:
            message = (
                "进程退出状态未确认，请先关闭相关程序并重启 MAS 后重试"
                if _pending_processes[key] is None
                else "更新进程尚未退出，已保留安装现场，请稍后重试"
            )
            raise InstallUnsafeError(message)


def retain_installation_until_restart(root: Path) -> None:
    """没有可靠的进程退出信号时，将当前安装占用保留到 MAS 退出。"""
    with _process_lock:
        _pending_processes[_key(root)] = None


def _release_access(handle: BinaryIO) -> None:
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_UN)
    finally:
        handle.close()


def defer_installation_release(
    root: Path, completion: asyncio.Future | None = None
) -> None:
    """任务可结束，但跨进程目录锁要等原生安装真正完成才释放。"""
    if completion is None:
        from app.utils.common.process.scope import (
            current_process_scope,
            detached_process_context,
        )

        scope = current_process_scope.get()
        if scope is not None:

            async def confirmed_force_cleanup() -> None:
                await scope.finished.wait()
                if scope.cleanup_failed:
                    raise InstallUnsafeError("任务强制清理失败，保留安装占用")
                # 创建句柄晚到时，业务任务可先结束，目录仍须等它被回收。
                results = await asyncio.gather(
                    *tuple(scope.pending_creations), return_exceptions=True
                )
                from app.utils.common.process.runner import (
                    is_process_cleanup_unconfirmed,
                )

                for result in results:
                    if isinstance(
                        result, BaseException
                    ) and is_process_cleanup_unconfirmed(result):
                        raise InstallUnsafeError(
                            "晚到进程未确认退出，保留安装占用"
                        ) from result

            completion = asyncio.create_task(
                confirmed_force_cleanup(), context=detached_process_context()
            )
    key = _key(root)
    with _process_lock:
        if key in _pending_processes:
            previous = _pending_processes[key]
            if previous is None:
                completion = None
            elif completion is not None and previous is not completion:
                from app.utils.common.process.scope import detached_process_context

                async def both(prior=previous, later=completion) -> None:
                    await asyncio.gather(prior, later)

                completion = asyncio.create_task(
                    both(), context=detached_process_context()
                )
        _pending_processes[key] = completion

    # 进程树已失去归属、无法再证明停写时保留占用到宿主退出，不能猜测安全。
    if completion is None:
        return

    def finished(task: asyncio.Future) -> None:
        # 取消等待或读取失败不能证明安装器已退出；此时锁保留到宿主退出。
        if task.cancelled() or task.exception() is not None:
            return
        with _process_lock:
            if _pending_processes.get(key) is not task:
                return
            _pending_processes.pop(key)
            handles = _deferred_locks.pop(key, [])
        for handle in handles:
            _release_access(handle)

    completion.add_done_callback(finished)


def _canonical_root(root: Path) -> str:
    """规范化安装根目录，兼容 Windows 超长根路径并保持普通逻辑路径格式。"""
    return str(update_files.resolve_within(root, "."))


def _key(root: Path) -> str:
    return hashlib.sha256(os.path.normcase(_canonical_root(root)).encode()).hexdigest()


def has_installation_access(root: Path) -> bool:
    """检查当前执行上下文是否持有同一安装根的跨进程安装锁。"""
    key = _key(root)
    return any(item.active and item.key == key for item in _installation_work.get())


def workspace(root: Path) -> Path:
    """与安装同盘的目录切换、恢复和资源备份工作区。"""
    return root.parent / f".mas-update-{_key(root)[:24]}"


def record_directory(root: Path) -> Path:
    """安装记录归 MAS 数据目录，不随脚本安装目录切换。"""
    return Config.cache_path / "script_update" / _key(root)[:24]


def record_path(root: Path, filename: str) -> Path:
    """长期安装记录只保存在 MAS 数据目录。"""
    return record_directory(root) / filename


@contextmanager
def installation_access(root: Path) -> Iterator[None]:
    """跨 MAS 进程互斥；调用方须持有到任务/配置恢复结束。"""
    directory = Path(tempfile.gettempdir()) / "auto-mas-install-locks"
    directory.mkdir(parents=True, exist_ok=True)
    key = _key(root)
    assert_no_pending_process(root)
    handle = (directory / f"{key}.lock").open("a+b")
    acquired = False
    work = _InstallationWork(key=key)
    try:
        if handle.seek(0, 2) == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise InstallUnsafeError(
                "脚本安装正被另一个任务使用，请稍后重试"
            ) from error
        acquired = True
        _installation_work.set(
            tuple(item for item in _installation_work.get() if item.active) + (work,)
        )
        yield
    finally:
        work.active = False
        remaining = {task for task in work.workers if not task.done()}
        if acquired and remaining:
            defer_installation_release(root, _workers_finished(remaining))
        with _process_lock:
            deferred = acquired and key in _pending_processes
            if deferred:
                _deferred_locks.setdefault(key, []).append(handle)
        if not deferred:
            if acquired:
                _release_access(handle)
            else:
                handle.close()


async def run_worker(function: Callable, *args, **kwargs):
    """取消后等待文件操作确实停止，线程不能在任务退出后继续写入。"""
    cancelled = threading.Event()
    work = asyncio.create_task(asyncio.to_thread(function, *args, cancelled, **kwargs))
    from app.utils.common.process.scope import current_process_scope

    scope = current_process_scope.get()
    if scope is not None:
        scope.retain_worker(work)
    for access in _installation_work.get():
        if access.active:
            access.workers.add(work)
            work.add_done_callback(access.workers.discard)
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        cancelled.set()
        while not work.done():
            if scope is not None and scope.closed:
                # 确认已到期：不再等线程，锁由 installation_access 交给真实完成者。
                break
            try:
                await asyncio.shield(work)
            except (asyncio.CancelledError, Exception):
                if work.done():
                    break
        # 取出异常，取消的任务仍以 CancelledError 收口。
        if work.done() and not work.cancelled():
            work.exception()
        elif not work.done():
            work.add_done_callback(
                lambda done: None if done.cancelled() else done.exception()
            )
        raise


def _check_cancel(cancelled: threading.Event) -> None:
    if cancelled.is_set():
        raise InterruptedError("更新已取消")


def _path_exists_or_link(path: Path) -> bool:
    try:
        update_files.lstat_path(path)
        return True
    except FileNotFoundError:
        return False


def _unlink_path(path: Path) -> None:
    native = update_files.native_path(path, force=True)
    try:
        os.unlink(native)
    except PermissionError:
        if os.name != "nt":
            raise
        info = update_files.lstat_path(native)
        if not (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_READONLY
            and info.st_nlink <= 1
        ):
            raise
        os.chmod(native, info.st_mode | stat.S_IWRITE)
        os.unlink(native)


def _copy_file_overwrite(source: Path, target: Path) -> None:
    source_native = update_files.native_path(source, force=True)
    target_native = update_files.native_path(target, force=True)
    os.makedirs(update_files.native_path(target.parent, force=True), exist_ok=True)
    if os.name == "nt":
        try:
            info = update_files.lstat_path(target_native)
        except FileNotFoundError:
            pass
        else:
            if (
                getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_READONLY
                and not stat.S_ISDIR(info.st_mode)
                and info.st_nlink <= 1
            ):
                os.chmod(target_native, info.st_mode | stat.S_IWRITE)
    shutil.copy2(source_native, target_native)


def _reject_link(path: Path) -> None:
    if update_files.is_link_or_reparse(path):
        raise InstallUnsafeError("安装目录包含链接或重解析点，不能自动更新")


def tree_hashes(root: Path, cancelled: threading.Event) -> dict[str, str]:
    """包括配置等保留文件，复核复制期间是否出现外部改动。"""
    _reject_link(root)
    result = {}
    try:
        for relative, info in update_files.iter_tree(root):
            _check_cancel(cancelled)
            path = root / relative
            _reject_link(path)
            if stat.S_ISREG(info.st_mode):
                with open(update_files.native_path(path, force=True), "rb") as handle:
                    result[relative.as_posix()] = hashlib.file_digest(
                        handle, "sha256"
                    ).hexdigest()
    except update_files.UnsafeLinkError as error:
        raise InstallUnsafeError("安装目录包含链接或重解析点，不能自动更新") from error
    return result


def verify_archive(
    path: Path, size: int, digest: str, cancelled: threading.Event
) -> None:
    _check_cancel(cancelled)
    native = update_files.native_path(path, force=True)
    if size <= 0 or os.stat(native).st_size != size:
        raise ValueError("更新包大小与官方声明不符")
    if not re.fullmatch(r"[a-fA-F0-9]{64}", digest):
        raise ValueError("更新包缺少有效的 SHA256")
    with open(native, "rb") as handle:
        actual = hashlib.file_digest(handle, "sha256").hexdigest()
    if actual.lower() != digest.lower():
        raise ValueError("更新包 SHA256 校验失败")
    _check_cancel(cancelled)


def _member_name(name: str) -> str:
    text = name.replace("\\", "/")
    parts = text.rstrip("/").split("/")
    reserved = {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
    if not parts or any(
        not p
        or p in {".", ".."}
        or p.endswith((".", " "))
        or re.search(r'[<>:"|?*\x00-\x1f]', p)
        or p.split(".")[0].upper() in reserved
        for p in parts
    ):
        raise ValueError("更新包包含非法路径")
    return "/".join(parts)


def extract_package(
    archive: Path,
    destination: Path,
    protected: frozenset[str],
    cancelled: threading.Event,
) -> None:
    """不信任 ZIP 路径、文件类型及声明大小；限制条目数和展开体积。"""
    destination_native = update_files.native_path(destination, force=True)
    os.makedirs(destination_native, exist_ok=False)
    seen: set[str] = set()
    files: set[str] = set()
    with zipfile.ZipFile(update_files.native_path(archive, force=True)) as package:
        entries = package.infolist()
        total = sum(item.file_size for item in entries)
        if len(entries) > 100_000 or not entries or total > 8 * 1024**3:
            raise ValueError("更新包条目数或展开体积超出限制")
        if shutil.disk_usage(destination_native).free < total + 256 * 1024**2:
            raise OSError("磁盘空间不足，无法安全展开更新包")
        for item in entries:
            _check_cancel(cancelled)
            name = _member_name(item.filename)
            key = name.casefold()
            mode = (item.external_attr >> 16) & 0o170000
            if mode not in (0, stat.S_IFREG, stat.S_IFDIR) or item.flag_bits & 1:
                raise ValueError("更新包包含链接、特殊文件或加密成员")
            if key in seen or any(parent in files for parent in _parents(key)):
                raise ValueError("更新包包含重名文件或文件目录冲突")
            seen.add(key)
            if key.split("/")[0] in protected:
                raise ValueError("更新包试图覆盖配置或运行数据")
            target = update_files.resolve_within(destination, name, reject_links=True)
            target_native = update_files.native_path(target, force=True)
            if item.is_dir():
                os.makedirs(target_native, exist_ok=True)
                continue
            files.add(key)
            os.makedirs(
                update_files.native_path(target.parent, force=True), exist_ok=True
            )
            with package.open(item) as source, open(target_native, "xb") as output:
                copied = 0
                while chunk := source.read(1024 * 1024):
                    _check_cancel(cancelled)
                    copied += len(chunk)
                    if copied > item.file_size:
                        raise ValueError("更新包成员展开大小异常")
                    output.write(chunk)
            if copied != item.file_size:
                raise ValueError("更新包成员不完整")


def _parents(name: str) -> list[str]:
    parts = name.split("/")
    return ["/".join(parts[:index]) for index in range(1, len(parts))]


def _write_state(
    directory: Path, state: dict, filename: str = "transaction.json"
) -> None:
    temporary = directory / f"{filename}.tmp"
    with open(
        update_files.native_path(temporary, force=True), "w", encoding="utf-8"
    ) as handle:
        json.dump(state, handle, ensure_ascii=False)
        handle.flush()
        os.fsync(handle.fileno())
    update_files.replace_path(temporary, directory / filename)


def _write_receipt(root: Path, files: dict[str, str]) -> None:
    directory = record_directory(root)
    os.makedirs(update_files.native_path(directory, force=True), exist_ok=True)
    _reject_link(directory)
    _write_state(directory, {"files": files}, "installed.json")


def _remove_empty_workspace(root: Path) -> None:
    directory = workspace(root)
    native = update_files.native_path(directory, force=True)
    if os.path.isdir(native) and not os.listdir(native):
        os.rmdir(native)


def _discard_legacy_records(root: Path) -> None:
    """只删除旧位置的长期记录，保留未清理的安装文件和用户资源备份。"""
    directory = workspace(root)
    if not _path_exists_or_link(directory):
        return
    _reject_link(directory)
    for filename in ("installed.json", "program-identity.json", "baah-version.json"):
        path = directory / filename
        if _path_exists_or_link(path):
            _reject_link(path)
            _unlink_path(path)
    _remove_empty_workspace(root)


def verify_installed_files(root: Path, cancelled: threading.Event) -> bool:
    """校验上次经可信包安装的分发文件；配置与新增运行数据不参与比较。"""
    receipt = record_path(root, "installed.json")
    if not _path_exists_or_link(receipt):
        return False
    try:
        _reject_link(receipt)
        with open(
            update_files.native_path(receipt, force=True), encoding="utf-8"
        ) as handle:
            files = json.load(handle)["files"]
        if not isinstance(files, dict) or not files:
            raise ValueError("empty receipt")
        for name, expected in files.items():
            _check_cancel(cancelled)
            target = update_files.resolve_within(
                root, _member_name(name), reject_links=True
            )
            with open(update_files.native_path(target, force=True), "rb") as handle:
                if hashlib.file_digest(handle, "sha256").hexdigest() != expected:
                    return False
        return True
    except (OSError, ValueError, KeyError, TypeError):
        return False


def recover_install(
    root: Path, assert_idle: Callable[[], None], cancelled: threading.Event
) -> None:
    """不猜测损坏记录；已切换目录须匹配完整快照才能确认提交。"""
    directory = workspace(root)
    journal = directory / "transaction.json"
    if not _path_exists_or_link(journal):
        if _path_exists_or_link(directory / "previous"):
            raise InstallUnsafeError("安装备份存在但恢复记录缺失，请保留现场并手动恢复")
        _discard_legacy_records(root)
        return
    assert_idle()
    _reject_link(directory)
    _reject_link(journal)
    try:
        with open(
            update_files.native_path(journal, force=True), encoding="utf-8"
        ) as handle:
            state = json.load(handle)
        if state.get("root") != _canonical_root(root) or not isinstance(
            state.get("files"), dict
        ):
            raise ValueError("invalid transaction")
        previous = directory / "previous"
        ready = directory / "ready"
        if _path_exists_or_link(previous):
            _reject_link(previous)
            if not _path_exists_or_link(root):
                original_files = state.get("original_files")
                if (
                    not isinstance(original_files, dict)
                    or tree_hashes(previous, cancelled) != original_files
                ):
                    raise InstallUnsafeError(
                        "原安装备份不完整，已保留现场，不能自动恢复"
                    )
                update_files.replace_path(previous, root)
            elif (
                not _path_exists_or_link(ready)
                and tree_hashes(root, cancelled) == state["files"]
            ):
                # 新安装已确认后清理 previous 可中断重试，但必须复核剩余文件。
                original_files = state.get("original_files")
                if not isinstance(original_files, dict):
                    raise InstallUnsafeError("原安装文件清单无效，不能自动清理备份")
                remaining = tree_hashes(previous, cancelled)
                if state.get("phase") == "installed":
                    receipt = record_path(root, "installed.json")
                    if not _path_exists_or_link(receipt):
                        _write_receipt(root, state["package_files"])
                    _reject_link(receipt)
                    with open(
                        update_files.native_path(receipt, force=True), encoding="utf-8"
                    ) as handle:
                        recorded = json.load(handle)
                    if not isinstance(recorded, dict) or recorded.get(
                        "files"
                    ) != state.get("package_files"):
                        raise InstallUnsafeError(
                            "更新确认记录与安装包不一致，已保留备份"
                        )
                    if any(
                        original_files.get(name) != digest
                        for name, digest in remaining.items()
                    ):
                        raise InstallUnsafeError(
                            "清理期间原安装备份发生外部修改，已保留现场"
                        )
                else:
                    if remaining != original_files:
                        raise InstallUnsafeError(
                            "原安装备份发生外部修改，已保留现场，不能自动删除备份"
                        )
                    _write_receipt(root, state["package_files"])
                    _write_state(directory, {**state, "phase": "installed"})
                update_files.remove_tree(previous)
            else:
                raise InstallUnsafeError(
                    "更新中断后目录发生变化，请保留原安装备份并手动恢复"
                )
        elif not _path_exists_or_link(root):
            raise InstallUnsafeError("安装目录与备份同时缺失，不能启动")
        elif (
            not _path_exists_or_link(ready)
            and tree_hashes(root, cancelled) != state["files"]
        ):
            raise InstallUnsafeError("更新恢复校验未通过，不能启动")
        elif not _path_exists_or_link(ready):
            _write_receipt(root, state["package_files"])
        _unlink_path(journal)
        _discard_legacy_records(root)
    except InstallUnsafeError:
        raise
    except Exception as error:
        raise InstallUnsafeError("无法确认脚本更新恢复状态，已停止启动") from error


def install_package(
    root: Path,
    archive: Path,
    size: int,
    digest: str,
    protected: frozenset[str],
    validate: Callable[[Path], None],
    assert_idle: Callable[[], None],
    cancelled: threading.Event,
    *,
    prepare_ready: Callable[[Path, Path, Path, threading.Event], None] | None = None,
) -> None:
    """完整暂存后才切换目录，失败保留原安装；不根据版本文件推断完整性。"""
    recover_install(root, assert_idle, cancelled)
    assert_idle()
    verify_archive(archive, size, digest, cancelled)
    directory = workspace(root)
    os.makedirs(update_files.native_path(directory, force=True), exist_ok=True)
    _reject_link(directory)
    ready, package, previous = (
        directory / name for name in ("ready", "package", "previous")
    )
    for target in (ready, package):
        if _path_exists_or_link(target):
            _reject_link(target)
            update_files.remove_tree(target)
    extract_package(archive, package, protected, cancelled)
    validate(package)
    package_files = tree_hashes(package, cancelled)
    before = tree_hashes(root, cancelled)
    try:
        required = sum(
            info.st_size
            for _, info in update_files.iter_tree(root)
            if stat.S_ISREG(info.st_mode)
        )
    except update_files.UnsafeLinkError as error:
        raise InstallUnsafeError("安装目录包含链接或重解析点，不能自动更新") from error
    if (
        shutil.disk_usage(update_files.native_path(directory, force=True)).free
        < required + 256 * 1024**2
    ):
        raise OSError("磁盘空间不足，无法保留原安装并准备更新")
    try:
        update_files.copy_tree(root, ready, links="reject", boundary=directory)
    except update_files.UnsafeLinkError as error:
        raise InstallUnsafeError("安装目录包含链接或重解析点，不能自动更新") from error
    receipt = record_path(root, "installed.json")
    if _path_exists_or_link(receipt):
        _reject_link(receipt)
        with open(
            update_files.native_path(receipt, force=True), encoding="utf-8"
        ) as handle:
            old_files = json.load(handle)["files"]
        for name, expected_digest in old_files.items():
            if name in package_files:
                continue
            if _member_name(name).split("/")[0].casefold() in protected:
                raise InstallUnsafeError("旧安装清单包含受保护数据，停止自动更新")
            obsolete = update_files.resolve_within(ready, name, reject_links=True)
            obsolete_native = update_files.native_path(obsolete, force=True)
            if os.path.isfile(obsolete_native):
                with open(obsolete_native, "rb") as handle:
                    if (
                        hashlib.file_digest(handle, "sha256").hexdigest()
                        != expected_digest
                    ):
                        raise InstallUnsafeError(
                            "待移除的旧版文件曾被外部修改，已保留原安装"
                        )
                _unlink_path(obsolete)
    if prepare_ready is not None:
        prepare_ready(ready, package, directory, cancelled)
    for relative, info in update_files.iter_tree(package):
        _check_cancel(cancelled)
        source = package / relative
        target = update_files.resolve_within(ready, relative, reject_links=True)
        if stat.S_ISDIR(info.st_mode):
            os.makedirs(update_files.native_path(target, force=True), exist_ok=True)
        else:
            _copy_file_overwrite(source, target)
    validate(ready)
    expected = tree_hashes(ready, cancelled)
    if any(
        expected.get(name) != file_digest for name, file_digest in package_files.items()
    ):
        raise ValueError("暂存安装与已校验更新包不一致")
    if tree_hashes(root, cancelled) != before:
        raise InstallUnsafeError("准备更新期间安装内容被外部修改，已停止切换")
    _check_cancel(cancelled)
    assert_idle()
    transaction_state = {
        "root": _canonical_root(root),
        "files": expected,
        "original_files": before,
        "package_files": package_files,
    }
    _write_state(directory, transaction_state)
    try:
        update_files.replace_path(root, previous)
        try:
            if tree_hashes(previous, threading.Event()) != before:
                raise InstallUnsafeError(
                    "原安装在切换前被外部修改，已回滚以保留用户数据"
                )
            update_files.replace_path(ready, root)
        except BaseException as switch_error:
            try:
                update_files.replace_path(previous, root)
                _unlink_path(directory / "transaction.json")
            except BaseException as rollback_error:
                switch_error.add_note(f"切换失败后的即时回滚异常: {rollback_error}")
            raise
        # 切换之后禁止因取消而跳过确认；完成确认或留下恢复记录后再响应取消。
        assert_idle()
        if tree_hashes(root, threading.Event()) != expected:
            raise InstallUnsafeError("更新后完整性复核失败，已保留原安装备份")
        validate(root)
        if tree_hashes(previous, threading.Event()) != before:
            raise InstallUnsafeError(
                "切换期间原安装备份被外部修改，已保留备份，请手动处理"
            )
        _write_receipt(root, package_files)
        # 从此阶段起，新安装与收据均已验证；旧备份清理可安全续做。
        _write_state(directory, {**transaction_state, "phase": "installed"})
        update_files.remove_tree(previous)
        _unlink_path(directory / "transaction.json")
    except BaseException as error:
        raise InstallUnsafeError(
            "安装切换未完成确认，请重试恢复；原安装备份已保留"
        ) from error
    update_files.remove_tree(package)
    _remove_empty_workspace(root)


def read_pe_architecture(executable: Path) -> str:
    with open(update_files.native_path(executable, force=True), "rb") as handle:
        if handle.read(2) != b"MZ":
            raise ValueError("脚本程序不是可识别的 Windows 可执行文件")
        handle.seek(60)
        offset = int.from_bytes(handle.read(4), "little")
        if offset < 64 or offset > 16 * 1024 * 1024:
            raise ValueError("脚本程序 PE 头无效")
        handle.seek(offset)
        header = handle.read(6)
    arch = {0x8664: "x86_64", 0xAA64: "aarch64"}.get(
        int.from_bytes(header[4:6], "little")
    )
    if header[:4] != b"PE\0\0" or arch is None:
        raise ValueError("无法识别脚本程序架构")
    return arch
