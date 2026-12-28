"""首页活动图必须属于同一活动，图片缺失不应阻断日历。"""

import asyncio
from datetime import datetime
from urllib.parse import quote

import httpx
import pytest

from app.tools.common.game_calendar import azurlane

NAME = "致我的主角"
PAGE = f"碧蓝海事局{NAME}活动专题"
FILENAME = f"{NAME}头图.jpg"
COVER = "https://patchwiki.biligame.com/images/blhx/5/5d/p2x2kb81jdpn1s4tcszplue8d5buog8.jpg"
CALENDAR = f"""[[{PAGE}|「{NAME}」]]<small>12.16-01.07</small>
[[{PAGE}#旅行车队|「出发！旅行车队」]]<small>12.16-01.07</small>
[[世界巡游|「世界巡游-第三十二期」]]<small>12.01-01.31</small>"""
HEADER = f"[[File:{FILENAME}|link=|center]]"
TIMER = "{{活动计时|海域活动|2026/12/16 16:00|2027/01/07 23:59}}"


class FixedDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 28, 12, tzinfo=tz)


@pytest.fixture
def wiki(monkeypatch):
    monkeypatch.setattr(azurlane, "datetime", FixedDateTime)
    monkeypatch.setattr(azurlane, "_cache", None)
    client = httpx.AsyncClient
    state = {
        "calendar": CALENDAR,
        "topic": f"{HEADER}\n{TIMER}",
        "file": {
            "imagerepository": "local",
            "title": f"文件:{FILENAME}",
            "imageinfo": [
                {
                    "timestamp": "2026-12-18T17:29:25Z",
                    "mime": "image/jpeg",
                    "url": COVER,
                }
            ],
        },
        "requests": [],
        "fail": "",
        "slow": "",
        "calendar_delay": 0.0,
    }

    async def serve(request):
        params = request.url.params
        target = params.get("page") or params["titles"]
        state["requests"].append(target)
        if target == azurlane.CALENDAR_PAGE and state["calendar_delay"]:
            await asyncio.sleep(state["calendar_delay"])
        if state["slow"] == target:
            await asyncio.sleep(1)
        if state["fail"] == target:
            return httpx.Response(503)
        if params["action"] == "query":
            return httpx.Response(200, json={"query": {"pages": [state["file"]]}})
        text = state["calendar"] if target == azurlane.CALENDAR_PAGE else state["topic"]
        return httpx.Response(200, json={"parse": {"wikitext": text}})

    monkeypatch.setattr(
        azurlane.httpx,
        "AsyncClient",
        lambda **kwargs: client(transport=httpx.MockTransport(serve), **kwargs),
    )
    return state


@pytest.mark.asyncio
async def test_verified_live_topic_header_is_bound_to_one_event_and_cached(wiki):
    payload = await azurlane.fetch_azurlane_activities()
    assert payload["stale"] is False
    rows = payload["activities"]
    assert [r["name"] for r in rows] == [NAME, "出发！旅行车队", "世界巡游-第三十二期"]
    assert [r["cover"] for r in rows] == [COVER, "", ""]
    assert rows[0]["startTime"] == "2026-12-16T10:00:00+08:00"
    assert rows[0]["endTime"] == "2027-01-07T23:59:00+08:00"
    assert rows[0]["url"] == f"{azurlane.WIKI_BASE}/{quote(PAGE)}"
    assert wiki["requests"] == [azurlane.CALENDAR_PAGE, PAGE, f"File:{FILENAME}"]
    assert await azurlane.fetch_azurlane_activities() is payload
    assert len(wiki["requests"]) == 3

    wiki["fail"] = azurlane.CALENDAR_PAGE
    stale = await azurlane.fetch_azurlane_activities(force=True)
    assert stale == {**payload, "stale": True}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario",
    [
        "other_header",
        "wrong_dates",
        "ambiguous_dates",
        "no_header",
        "redlink",
        "old_upload",
        "other_file",
        "old_cdn",
        "invalid_metadata",
        "topic_failure",
        "file_failure",
    ],
)
async def test_unverified_cover_never_replaces_calendar_data(wiki, scenario):
    if scenario == "other_header":
        wiki["topic"] = f"[[File:旧活动头图.jpg|center]]\n{TIMER}\n{HEADER}"
    elif scenario == "wrong_dates":
        wiki["topic"] = (
            f"{HEADER}\n{TIMER.replace('2026/', '2025/').replace('2027/', '2026/')}"
        )
    elif scenario == "ambiguous_dates":
        wiki["topic"] += f"\n{TIMER}"
    elif scenario == "no_header":
        wiki["topic"] = TIMER
    elif scenario == "redlink":
        wiki["file"] = {"title": f"文件:{FILENAME}", "missing": True}
    elif scenario == "old_upload":
        wiki["file"]["imageinfo"][0]["timestamp"] = "2025-12-18T17:29:25Z"
    elif scenario == "other_file":
        wiki["file"]["title"] = "文件:另一个活动头图.jpg"
    elif scenario == "old_cdn":
        wiki["file"]["imageinfo"][0]["url"] = "https://i0.hdslb.com/bfs/new_dyn/old.jpg"
    elif scenario == "invalid_metadata":
        wiki["file"] = None
    elif scenario == "topic_failure":
        wiki["fail"] = PAGE
    elif scenario == "file_failure":
        wiki["fail"] = f"File:{FILENAME}"

    payload = await azurlane.fetch_azurlane_activities()
    assert payload["stale"] is False
    assert [r["name"] for r in payload["activities"]] == [
        NAME,
        "出发！旅行车队",
        "世界巡游-第三十二期",
    ]
    assert all(r["cover"] == "" for r in payload["activities"])
    assert len(wiki["requests"]) <= 3


@pytest.mark.asyncio
async def test_subactivity_does_not_query_or_borrow_main_topic_header(wiki):
    wiki["calendar"] = "\n".join(CALENDAR.splitlines()[1:])
    payload = await azurlane.fetch_azurlane_activities()
    assert all(not item["cover"] for item in payload["activities"])
    assert wiki["requests"] == [azurlane.CALENDAR_PAGE]


@pytest.mark.asyncio
async def test_cover_timeout_retains_fresh_calendar(wiki, monkeypatch):
    wiki["slow"] = PAGE
    monkeypatch.setattr(azurlane, "COVER_TIMEOUT_SECONDS", 0.03)
    payload = await azurlane.fetch_azurlane_activities()
    assert payload["stale"] is False
    assert len(payload["activities"]) == 3
    assert all(not item["cover"] for item in payload["activities"])
    assert wiki["requests"] == [azurlane.CALENDAR_PAGE, PAGE]


@pytest.mark.asyncio
async def test_slow_cover_leaves_room_for_fresh_calendar_response(wiki, monkeypatch):
    # 缩放前后端总预算，保留真实定时：日历成功后补图仍比剩余等待慢。
    monkeypatch.setattr(azurlane, "REQUEST_TIMEOUT_SECONDS", 1.0)
    monkeypatch.setattr(azurlane, "COVER_RESPONSE_RESERVE_SECONDS", 0.2)
    wiki["calendar_delay"] = 0.65
    wiki["slow"] = PAGE

    async with asyncio.timeout(1.0):
        payload = await azurlane.fetch_azurlane_activities()
        # 模拟日历数据序列化和传输给前端所需的余量，而非仅测函数返回。
        await asyncio.sleep(0.05)

    assert payload is not None and payload["stale"] is False
    assert [r["name"] for r in payload["activities"]] == [
        NAME,
        "出发！旅行车队",
        "世界巡游-第三十二期",
    ]
    assert all(not item["cover"] for item in payload["activities"])
    assert wiki["requests"] == [azurlane.CALENDAR_PAGE, PAGE]
    assert await azurlane.fetch_azurlane_activities() is payload
