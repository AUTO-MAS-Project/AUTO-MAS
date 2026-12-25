import asyncio
import sys
from unittest.mock import AsyncMock

import pytest

from app.utils.common.log import debug, patterns


@pytest.mark.asyncio
async def test_debug_process_preserves_pattern_results():
    pattern = {"type": "split", "match": "完成"}
    text = "开始\r\n完成 👋" + "文" * 100_000
    assert await debug.debug_pattern_isolated(pattern, text) == patterns.debug_pattern(
        pattern, text
    )


@pytest.mark.asyncio
async def test_debug_serializes_before_starting_worker(monkeypatch):
    launch = AsyncMock()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    with pytest.raises(TypeError):
        await debug.debug_pattern_isolated({"invalid": object()}, "done")
    launch.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["timeout", "overflow", "cancel"])
async def test_debug_reaps_blocked_process(monkeypatch, case):
    # 用真实管道验证回收，不依赖具体正则在某个 Python 版本上回溯多久。
    launch = asyncio.create_subprocess_exec
    started = asyncio.Event()
    workers = []
    code = "import sys, time; sys.stdin.buffer.read(); "
    if case == "overflow":
        code += (
            "sys.stdout.buffer.write(b'x' * (1024 * 1024)); sys.stdout.buffer.flush(); "
        )
    code += "time.sleep(30)"

    async def start(*args, **kwargs):
        process = await launch(sys.executable, "-c", code, **kwargs)
        workers.append(process)
        started.set()
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", start)
    monkeypatch.setattr(debug, "_MAX_OUTPUT_BYTES", 1024)
    if case == "timeout":
        monkeypatch.setattr(debug, "_TIMEOUT", 1)
    task = asyncio.create_task(debug.debug_pattern_isolated({"type": "split"}, "done"))
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        if case == "cancel":
            task.cancel()
        expected = {
            "overflow": OverflowError,
            "timeout": TimeoutError,
            "cancel": asyncio.CancelledError,
        }
        with pytest.raises(expected[case]):
            await task
        assert workers[0].returncode is not None
    finally:
        for process in workers:
            if process.returncode is None:
                process.kill()
                await process.communicate()
