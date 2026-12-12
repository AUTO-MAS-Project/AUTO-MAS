"""公开 SDK 的收尾等待必须覆盖调用方反复取消的情况。"""

import asyncio

import pytest
from auto_mas_core.services import wait_until_settled


@pytest.mark.asyncio
async def test_settle_propagates_cleanup_failure():
    async def cleanup():
        await asyncio.sleep(0)
        raise RuntimeError("cleanup failed")

    with pytest.raises(RuntimeError, match="cleanup failed"):
        await wait_until_settled(cleanup())


@pytest.mark.asyncio
@pytest.mark.parametrize("scheduled", [False, True])
async def test_settle_waits_for_cleanup_before_propagating_cancellation(scheduled):
    entered, finish = asyncio.Event(), asyncio.Event()
    order = []

    async def cleanup():
        entered.set()
        await finish.wait()
        order.append("finished")

    async def caller():
        try:
            work = asyncio.create_task(cleanup()) if scheduled else cleanup()
            await wait_until_settled(work)
        finally:
            order.append("released")

    task = asyncio.create_task(caller())
    try:
        await asyncio.wait_for(entered.wait(), 2)
        for _ in range(2):
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
            assert not order
    finally:
        finish.set()
        await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled()
    assert order == ["finished", "released"]
