"""删除已失效的队列和保存失败必须给客户端不同的结果。"""

from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.queue import router
from app.core import Config
from tests.support.scheduler import scheduler as scheduler


@pytest.mark.asyncio
async def test_deleting_a_queue_twice_reports_the_same_missing_queue_as_get(scheduler):
    _, _, queues, _ = scheduler
    target, _ = await Config.add_queue()
    keep, _ = await Config.add_queue()
    app = FastAPI()
    app.include_router(router)
    body = {"queueId": str(target)}
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://localhost"
    ) as client:
        first = await client.post("/api/queue/delete", json=body)
        assert first.json()["code"] == 200
        assert target not in queues

        missing = (await client.post("/api/queue/get", json=body)).json()
        again = await client.post("/api/queue/delete", json=body)
        assert again.status_code == 200
        assert again.json()["code"] == missing["code"] == 404
        assert again.json()["message"] == missing["message"]
        assert keep in queues


@pytest.mark.asyncio
async def test_queue_commit_key_error_is_not_a_missing_queue(scheduler):
    _, _, queues, _ = scheduler
    target, _ = await Config.add_queue()
    app = FastAPI()
    app.include_router(router)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://localhost"
    ) as client:
        with patch.object(
            type(queues), "commit", AsyncMock(side_effect=KeyError("save"))
        ):
            result = await client.post(
                "/api/queue/delete", json={"queueId": str(target)}
            )
        assert result.json()["code"] == 500
