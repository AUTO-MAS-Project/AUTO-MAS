"""在可终止的独立进程中调试日志规则。"""

import asyncio
import json
import os
import subprocess
import sys
from contextlib import suppress
from pathlib import Path

_DEBUG_SLOTS = asyncio.Semaphore(2)
_TIMEOUT = 5


async def debug_pattern_isolated(
    config: dict, log_text: str
) -> tuple[str | None, bool, list[dict]]:
    """与 debug_pattern 结果一致，等待和匹配共用一次超时预算。"""
    # Python re 在回溯时可能持续持有 GIL。线程超时无法停止这种匹配。
    async with asyncio.timeout(_TIMEOUT), _DEBUG_SLOTS:
        source = str(Path(__file__).resolve().parents[4])
        python_path = os.environ.get("PYTHONPATH")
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
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            # 规则、日志仅通过管道传递，不进入进程参数或错误消息。
            payload = json.dumps([config, log_text], ensure_ascii=False).encode()
            output, _ = await process.communicate(payload)
        finally:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
                await process.communicate()
        if process.returncode:
            raise RuntimeError("日志调试进程异常退出")
        error, multiline, results = json.loads(output)
        return error, multiline, results


if __name__ == "__main__":
    from .patterns import debug_pattern

    config, log_text = json.load(sys.stdin.buffer)
    result = debug_pattern(config, log_text)
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode())
