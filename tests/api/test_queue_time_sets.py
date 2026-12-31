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

        async def post(action, *, expected_status=200, **body):
            response = await client.post(
                action, json={"queueId": str(queue_id), **body}
            )
            assert response.status_code == expected_status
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


async def test_calendar_schedule_api_round_trip_preserves_legacy_weekdays(time_api):
    _, post = time_api
    created = await post("add")
    assert created["data"]["Info"]["schedule_type"] == "weekly"
    slot_id = created["timeSetId"]
    info = {
        "schedule_type": "calendar_interval",
        "start_date": "2028-01-01",
        "interval_days": 2,
        "Days": ["Monday"],
        "Time": "2000-01-01T00:00:00",
    }
    assert (await post("update", timeSetId=slot_id, data={"Info": info}))["code"] == 200
    saved = (await post("get", timeSetId=slot_id))["data"][slot_id]["Info"]
    for key in ("schedule_type", "start_date", "interval_days", "Days"):
        assert saved[key] == info[key]
    assert saved["next_run_at"] is not None
    await post("update", timeSetId=slot_id, data={"Info": {"Enabled": False}})
    saved = (await post("get", timeSetId=slot_id))["data"][slot_id]["Info"]
    assert saved["next_run_at"] is None


@pytest.mark.parametrize(
    "invalid",
    [{"interval_days": value} for value in (0, -1, 366, True, None, 1.5)]
    + [
        {"start_date": value}
        for value in (None, True, "2028-02-30", "2028-01-01T00:00:00", 0)
    ]
    + [{"schedule_type": None}, {"schedule_type": "unknown"}],
)
async def test_invalid_calendar_input_is_rejected_without_changing_schedule(
    time_api, invalid
):
    _, post = time_api
    slot_id = (await post("add"))["timeSetId"]
    before = (await post("get", timeSetId=slot_id))["data"][slot_id]["Info"]
    await post("update", expected_status=422, timeSetId=slot_id, data={"Info": invalid})
    after = (await post("get", timeSetId=slot_id))["data"][slot_id]["Info"]
    assert after == before
