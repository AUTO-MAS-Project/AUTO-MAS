"""旧页面继续操作已删除的队列或定时项时，应返回可识别的业务错误。"""

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api import queue_router
from app.core import Config
from tests.support.scheduler import scheduler as scheduler

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def time_api(scheduler):
    app = FastAPI()
    app.include_router(queue_router)
    queue_id, _ = await Config.add_queue(payload={"Info": {"TimeEnabled": True}})
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test/api/queue/time/"
    ) as client:

        async def post(action, **body):
            response = await client.post(
                action, json={"queueId": str(queue_id), **body}
            )
            assert response.status_code == 200
            return response.json()

        yield str(queue_id), post


@pytest.mark.parametrize("action", ["get", "add"])
async def test_list_and_add_after_queue_deleted(time_api, action):
    queue_id, post = time_api
    await Config.del_queue(queue_id)
    result = await post(action)
    assert result["code"] == 404 and "队列" in result["message"]
    if action == "get":
        assert result["index"] == [] and result["data"] == {}
    else:
        assert not result["timeSetId"]


@pytest.mark.parametrize("action", ["get", "update", "delete", "order"])
@pytest.mark.parametrize("deleted", ["队列", "定时项"], ids=["queue", "time_set"])
async def test_time_set_request_after_delete(time_api, action, deleted):
    queue_id, post = time_api
    slot_id = (await post("add"))["timeSetId"]
    remaining_id = (await post("add"))["timeSetId"]
    payload = {
        "get": {"timeSetId": slot_id},
        "update": {"timeSetId": slot_id, "data": {"Info": {"Enabled": False}}},
        "delete": {"timeSetId": slot_id},
        "order": {"indexList": [remaining_id, slot_id]},
    }[action]

    if deleted == "队列":
        await Config.del_queue(queue_id)
    else:
        assert (await post("delete", timeSetId=slot_id))["code"] == 200

    result = await post(action, **payload)
    assert result["code"] == 404
    assert result["status"] == "error" and deleted in result["message"]
    if deleted == "定时项":
        assert list((await post("get"))["data"]) == [remaining_id]


async def test_disabled_timer_still_rejects_writes(time_api):
    queue_id, post = time_api
    await Config.update_queue(queue_id, {"Info": {"TimeEnabled": False}})
    assert (await post("add"))["code"] == 409
    assert (await post("get"))["data"] == {}


async def test_invalid_order_keeps_existing_time_sets(time_api):
    _, post = time_api
    first = (await post("add"))["timeSetId"]
    second = (await post("add"))["timeSetId"]
    assert (await post("order", indexList=[second, first]))["code"] == 200
    assert (await post("order", indexList=[first, first]))["code"] == 409
    assert [row["uid"] for row in (await post("get"))["index"]] == [second, first]
