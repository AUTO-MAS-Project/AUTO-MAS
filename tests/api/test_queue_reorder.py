"""调度队列顺序重排接口。"""

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api import queue_router
from app.models.config import QueueConfig
from tests.support.scheduler import scheduler as scheduler

pytestmark = pytest.mark.asyncio


async def _add_queue(queues, name: str) -> str:
    qid = queues.add(QueueConfig, payload={"Info": {"Name": name}})
    await queues.commit()
    return str(qid)


async def test_reorder_queue_api_applies_order(scheduler):
    _, _, queues, _ = scheduler
    first = await _add_queue(queues, "first")
    second = await _add_queue(queues, "second")

    app = FastAPI()
    app.include_router(queue_router)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/queue/order", json={"indexList": [second, first]}
        )
        assert response.json()["code"] == 200

        response = await client.post("/api/queue/get", json={})
        index = response.json()["index"]
        assert [item["uid"] for item in index] == [second, first]


async def test_reorder_queue_api_reports_failure(scheduler):
    _, _, queues, _ = scheduler
    first = await _add_queue(queues, "first")

    app = FastAPI()
    app.include_router(queue_router)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/queue/order", json={"indexList": [first, first]}
        )
        body = response.json()
        assert body["code"] == 500
        assert body["status"] == "error"

        response = await client.post("/api/queue/get", json={})
        index = response.json()["index"]
        assert [item["uid"] for item in index] == [first]
