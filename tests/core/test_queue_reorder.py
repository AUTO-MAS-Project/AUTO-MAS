"""调度队列顺序重排。"""

import pytest

from app.config.errors import ConfigAggregateError
from app.core import Config
from app.models.config import QueueConfig
from tests.support.scheduler import scheduler as scheduler


async def _add_queue(queues, name: str) -> str:
    qid = queues.add(QueueConfig, payload={"Info": {"Name": name}})
    await queues.commit()
    return str(qid)


async def _queue_order() -> list[str]:
    index, _ = await Config.get_queue(None)
    return [item["uid"] for item in index]


@pytest.mark.asyncio
async def test_reorder_queue_updates_queue_order(scheduler):
    _, _, queues, _ = scheduler
    first = await _add_queue(queues, "first")
    second = await _add_queue(queues, "second")
    third = await _add_queue(queues, "third")

    await Config.reorder_queue([third, first, second])

    assert await _queue_order() == [third, first, second]


@pytest.mark.asyncio
async def test_reorder_queue_rejects_mismatched_ids(scheduler):
    _, _, queues, _ = scheduler
    first = await _add_queue(queues, "first")
    second = await _add_queue(queues, "second")

    with pytest.raises(ConfigAggregateError):
        await Config.reorder_queue([first, first])

    assert await _queue_order() == [first, second]
