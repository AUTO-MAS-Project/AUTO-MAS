"""重返未来：1999 活动数据：上游拆为档期层与内容层后的读取与解析。"""

from unittest.mock import patch

import httpx
import pytest

from app.tools.common import game_calendar

# 固定最小样本，对应 MAA1999/M9A data/activity/servers/cn.json 与 versions.json 的拆分结构。
SCHEDULE = {
    "2.6": {
        "version_name": "疯癫与文明",
        "start_time": 1740621600000,
        "end_time": 1744232399000,
        "combat": {"start_time": 1740621600000, "end_time": 1743973199000},
        "anecdote": {"start_time": 1741208400000, "end_time": 1742417999000},
    },
    "2.7": {
        "version_name": "1987宇宙组曲",
        "start_time": 1744250400000,
        "end_time": 1747256399000,
        "combat": {"start_time": 1744250400000, "end_time": 1746997199000},
        "re-release": {"start_time": 1746046800000, "end_time": 1746910799000},
    },
    "3.0": {
        "version_name": "行于漫漫长路上",
        "start_time": 1750903200000,
        "end_time": 1754513999000,
        "combat": {"start_time": 1750903200000, "end_time": 1754254799000},
        "re-release": {
            "start_time": 1753390800000,
            "end_time": 1754254799000,
            "content": "3.0@os",
        },
    },
}
CONTENT = {
    "2.6": {
        "activity": {
            "combat": {"event_type": "MainStory"},
        }
    },
    "2.7": {
        "activity": {
            "combat": {"event_type": "SideStory"},
            "re-release": {
                "name": [
                    "飞驰！明日之城",
                    "飛馳！明日之城",
                    "Floor it! To the Golden City",
                ],
                "override": {"JudgeDuringRe_release": {"next": []}},
            },
        }
    },
    "3.0": {
        "activity": {
            "combat": {"event_type": "MainStory"},
        }
    },
    "3.0@os": {
        "activity": {
            "re-release": {"name": ["圣火纪行：东区黎明"]},
        }
    },
}


def _patch_client(handler):
    original = httpx.AsyncClient
    return patch.object(
        httpx,
        "AsyncClient",
        lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs),
    )


def _routes(schedule=SCHEDULE, content=CONTENT):
    payloads = {
        game_calendar.REVERSE1999_SCHEDULE_URL: schedule,
        game_calendar.REVERSE1999_CONTENT_URL: content,
    }
    return lambda request: httpx.Response(200, json=payloads[str(request.url)])


@pytest.mark.asyncio
async def test_fetches_split_data_and_builds_activities():
    with _patch_client(_routes()):
        result = await game_calendar.fetch_calendar_activities("")

    assert result == [
        {
            "name": "主线活动",
            "startTime": "2025-02-27T10:00:00+08:00",
            "endTime": "2025-04-07T04:59:59+08:00",
        },
        {
            "name": "轶事活动",
            "startTime": "2025-03-06T05:00:00+08:00",
            "endTime": "2025-03-20T04:59:59+08:00",
        },
        {
            "name": "限时活动",
            "startTime": "2025-04-10T10:00:00+08:00",
            "endTime": "2025-05-12T04:59:59+08:00",
        },
        {
            "name": "飞驰！明日之城",
            "startTime": "2025-05-01T05:00:00+08:00",
            "endTime": "2025-05-11T04:59:59+08:00",
        },
        {
            "name": "主线活动",
            "startTime": "2025-06-26T10:00:00+08:00",
            "endTime": "2025-08-04T04:59:59+08:00",
        },
        {
            "name": "圣火纪行：东区黎明",
            "startTime": "2025-07-25T05:00:00+08:00",
            "endTime": "2025-08-04T04:59:59+08:00",
        },
    ]


@pytest.mark.asyncio
async def test_requests_schedule_and_content_files():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        return _routes()(request)

    with _patch_client(handler):
        result = await game_calendar.fetch_calendar_activities("")

    assert result is not None
    assert requests == [
        game_calendar.REVERSE1999_SCHEDULE_URL,
        game_calendar.REVERSE1999_CONTENT_URL,
    ]


@pytest.mark.asyncio
async def test_rejects_non_object_payload():
    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == game_calendar.REVERSE1999_SCHEDULE_URL:
            return httpx.Response(200, json=[])
        return httpx.Response(200, json={})

    with _patch_client(handler):
        with pytest.raises(ValueError, match="1999 活动数据格式无效"):
            await game_calendar.fetch_calendar_activities("")


@pytest.mark.asyncio
async def test_raises_on_missing_content_file():
    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == game_calendar.REVERSE1999_CONTENT_URL:
            return httpx.Response(404)
        return httpx.Response(200, json=SCHEDULE)

    with _patch_client(handler):
        with pytest.raises(httpx.HTTPStatusError):
            await game_calendar.fetch_calendar_activities("")
