"""在可终止的独立进程中调试日志规则。"""

import asyncio
import json
import os
import subprocess
import sys
from contextlib import AsyncExitStack, suppress
from pathlib import Path

from app.utils import process_platform

_DEBUG_SLOTS = asyncio.Semaphore(2)
_TIMEOUT = 5
_MAX_OUTPUT_BYTES = 4 * 1024 * 1024
_CHUNK_SIZE = 64 * 1024


async def _read_output(stdout: asyncio.StreamReader) -> bytearray:
    # 提取表达式可以多次引用同一段日志。按实际字节限流，不把截断的 JSON 当作有效结果。
    output = bytearray()
    while chunk := await stdout.read(
        min(_CHUNK_SIZE, _MAX_OUTPUT_BYTES - len(output) + 1)
    ):
        if len(output) + len(chunk) > _MAX_OUTPUT_BYTES:
            raise OverflowError("日志调试结果超过输出上限")
        output.extend(chunk)
    return output


async def _stop_worker(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        with suppress(ProcessLookupError):
            process.kill()
    # 管道缓冲区写满时直接 wait 可能一直等待，丢弃余下数据后再回收。
    if process.stdout is not None:
        while await process.stdout.read(_CHUNK_SIZE):
            pass
    await process.wait()


async def debug_pattern_isolated(
    config: dict, log_text: str
) -> tuple[str | None, bool, list[dict]]:
    """与 debug_pattern 结果一致，等待和匹配共用一次超时预算。"""
    # 规则、日志仅通过管道传递，不进入进程参数或错误消息。
    payload = json.dumps([config, log_text], ensure_ascii=False).encode()
    source = str(Path(__file__).resolve().parents[4])
    python_path = os.environ.get("PYTHONPATH")
    # 获取名额计入超时预算，只有进程和管道都回收后才把名额还给下一次调试。
    resources = AsyncExitStack()
    process = None
    job = None
    try:
        # Python re 在回溯时可能持续持有 GIL。线程超时无法停止这种匹配。
        async with asyncio.timeout(_TIMEOUT):
            await resources.enter_async_context(_DEBUG_SLOTS)
            flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            try:
                job = process_platform.platform_process.create_task_job(
                    kill_on_close=True
                )
            except Exception as exc:
                raise RuntimeError("无法创建日志调试进程组") from exc
            if job is not None:
                flags |= job.creation_flags
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                "-P",
                "-m",
                "app.utils.common.log.debug",
                env={
                    **os.environ,
                    "AUTO_MAS_LOGFLOW_WORKER": "1",
                    "PYTHONPATH": os.pathsep.join((source, python_path))
                    if python_path
                    else source,
                },
                creationflags=flags,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            if job is not None:
                # Windows 先挂起加入 Job 再恢复，覆盖 venv 启动器派生的解释器。
                try:
                    job.assign(process.pid, suspended=True, breakaway=False)
                except Exception as exc:
                    raise RuntimeError("无法加入日志调试进程组") from exc
            assert process.stdin is not None and process.stdout is not None
            # 子进程先读到 EOF 才开始匹配。
            process.stdin.write(payload)
            process.stdin.close()
            output = await _read_output(process.stdout)
            if await process.wait():
                raise RuntimeError("日志调试进程异常退出")
    finally:
        # 退出超时上下文后逆序清理。先关闭 Job，再排空管道，最后释放名额。
        # 即使调用方再次取消，整段回收仍在同一个受保护的任务中继续。
        if process is not None:
            resources.push_async_callback(_stop_worker, process)
        if job is not None:
            resources.callback(job.close)
        await asyncio.shield(resources.aclose())
    error, multiline, results = json.loads(output)
    return error, multiline, results


if __name__ == "__main__":
    from .patterns import debug_pattern

    config, log_text = json.load(sys.stdin.buffer)
    result = debug_pattern(config, log_text)
    # 逐段写出，避免在子进程中再复制一份完整的放大结果。
    for part in json.JSONEncoder(ensure_ascii=False).iterencode(result):
        sys.stdout.buffer.write(part.encode())
