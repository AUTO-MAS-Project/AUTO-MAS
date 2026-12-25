"""原生运行器私有工作区的文件操作与失败诊断。"""

import asyncio
import gzip
import json
import os
import re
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


_event = re.compile(r"\[msg=Tasker\.Task\.(\w+)\].*?\[details=(\{.*\})\]")
_native_errors = {
    "failed to start agent process": "Agent 进程启动失败",
    "failed to connect agent": "Agent 连接失败",
    "failed to connect controller": "PlayCover 控制器连接失败",
    "failed to create controller": "PlayCover 控制器创建失败",
    "failed to load resource": "原生资源加载失败",
    "failed to post task": "原生任务提交失败",
}


def _diagnostic(output: str) -> str:
    lowered = output.lower()
    return next(
        (label for phrase, label in _native_errors.items() if phrase in lowered), ""
    )


def _log_order(path: Path) -> tuple[int, int, str]:
    # 日期备份按名称从旧到新；数字轮转里 .10 比 .2 旧。当前日志最后处理。
    if path.name == "maafw.log":
        return (2, 0, "")
    number = re.fullmatch(r"maafw\.log\.(\d+)(?:\.gz)?", path.name)
    if number:
        return (1, -int(number[1]), "")
    return (0, 0, path.name)


def receipts(debug: Path, project: str, diagnostic: str = "") -> tuple[list[str], str]:
    """按轮转顺序读取本轮回执。只有旧 PiCLI 会省略任务编号和完成原因。"""
    outcomes: list[str] = []
    started: set[int] = set()
    done: set[int] = set()
    identities: dict[int, str] = {}
    for path in sorted(debug.glob("maafw*.log*"), key=_log_order):
        if path.is_symlink() or not path.is_file():
            continue
        reader = gzip.open if path.suffix == ".gz" else open
        with reader(path, "rt", encoding="utf-8", errors="replace") as lines:
            for line in lines:
                if "[msg=Tasker.Task." not in line:
                    if "[ERR]" in line:
                        diagnostic = _diagnostic(line) or diagnostic
                    continue
                match = _event.search(line)
                if not match:
                    raise ValueError(f"{project} 任务回执格式错误。")
                try:
                    details = json.loads(match[2])
                except json.JSONDecodeError as exc:
                    raise ValueError(f"{project} 任务回执 JSON 格式错误。") from exc
                if not isinstance(details, dict):
                    raise ValueError(f"{project} 任务详情格式错误。")
                task_id = details.get("task_id")
                # 旧 PiCLI 成功事件只含 entry 和可选 reason。带编号的回执必须明确完成原因。
                legacy = (
                    project == "M9A"
                    and match[1] == "Succeeded"
                    and details.keys() <= {"entry", "reason"}
                )
                if type(task_id) is not int and not legacy:
                    raise ValueError(f"{project} 任务回执缺少有效 task_id。")
                entry = details.get("entry")
                if entry is not None and (not isinstance(entry, str) or not entry):
                    raise ValueError(f"{project} 任务入口格式错误。")
                if task_id is not None and entry:
                    if identities.setdefault(task_id, entry) != entry:
                        raise ValueError(
                            f"{project} 同一任务编号返回了不同入口：{task_id}"
                        )
                if match[1] == "Starting":
                    if task_id is not None:
                        started.add(task_id)
                    continue
                if not entry:
                    raise ValueError(f"{project} 任务回执缺少入口。")
                reason = details.get("reason", "completed" if legacy else None)
                if match[1] != "Succeeded" or reason != "completed":
                    raise ValueError(
                        f"{project} 任务未完成：{entry}（{reason or match[1]}）"
                    )
                if task_id is not None:
                    if task_id in done:
                        continue
                    done.add(task_id)
                outcomes.append(entry)
    if started - done:
        raise ValueError(f"{project} 有已开始但未收到完成回执的任务。")
    return outcomes, diagnostic


async def failure_message(
    state: Path, debug: Path, reason: str, stdout: str, stderr: str
) -> str:
    try:
        report = await run_workspace_io(save_failure, state, debug, stdout, stderr)
    except (OSError, EOFError):
        return f"{reason}；无法保存本次运行日志。"
    return f"{reason}；本次运行日志：{report}"
