"""原生运行器私有工作区的文件操作与失败诊断。"""

import asyncio
import gzip
import os
import tempfile
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

_TAIL_BYTES = 32 * 1024


async def run_workspace_io[**P, T](
    operation: Callable[P, T], *args: P.args, **kwargs: P.kwargs
) -> T:
    """取消时等待正在读写工作区的线程结束，再让调用方释放目录与锁。"""
    worker = asyncio.create_task(asyncio.to_thread(operation, *args, **kwargs))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        while not worker.done():
            with suppress(asyncio.CancelledError):
                await asyncio.wait({worker})
        if not worker.cancelled():
            worker.exception()
        raise


def _log_tail(path: Path) -> bytes:
    if path.suffix == ".gz":
        tail = b""
        with gzip.open(path, "rb") as stream:
            while chunk := stream.read(64 * 1024):
                tail = (tail + chunk)[-_TAIL_BYTES:]
        return tail
    with path.open("rb") as stream:
        stream.seek(max(0, path.stat().st_size - _TAIL_BYTES))
        return stream.read(_TAIL_BYTES)


def save_failure(state: Path, debug: Path, stdout: str = "", stderr: str = "") -> Path:
    state.mkdir(parents=True, exist_ok=True)
    target = state / "last-failure.maafw.log"
    fd, temporary = tempfile.mkstemp(prefix=".last-failure-", dir=state)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as log:
            for name, output in (("stdout", stdout), ("stderr", stderr)):
                if output:
                    raw = output[-_TAIL_BYTES:].encode("utf-8", errors="replace")
                    log.write(
                        f"[{name}]\n"
                        + raw[-_TAIL_BYTES:].decode("utf-8", errors="replace")
                        + "\n"
                    )
            files = []
            if debug.is_dir() and not debug.is_symlink():
                files = [
                    path
                    for path in debug.iterdir()
                    if (path.match("maafw*.log*") or path.match("????-??-??-*.log"))
                    and not path.is_symlink()
                    and path.is_file()
                ]
                files.sort(key=lambda p: p.stat().st_mtime_ns, reverse=True)
            for path in files[:4]:
                log.write(f"[{path.name}]\n")
                try:
                    log.write(_log_tail(path).decode("utf-8", errors="replace") + "\n")
                except (OSError, EOFError):
                    log.write("日志无法读取。\n")
            if not log.tell():
                log.write("运行器未提供输出或日志。\n")
        os.replace(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return target
