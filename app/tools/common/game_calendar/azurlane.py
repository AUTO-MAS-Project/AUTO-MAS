#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2024-2025 DLmaster_361@163.com
#   Copyright © 2025 MoeSnowyFox
#   Copyright © 2025-2026 AUTO-MAS Team

#   This file is part of AUTO-MAS.

#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of the
#   License, or (at your option) any later version.

#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty of
#   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
#   GNU Affero General Public License for more details.

#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.

#   Contact: DLmaster_361@163.com

"""碧蓝航线活动数据：从碧蓝海事局 WIKI 的「活动日历」整理。

官方站（game.bilibili.com）与日服站都是纯前端渲染，HTML 里没有活动内容；
GameKee 没有开放碧蓝航线的活动接口，其它 wiki 又挡爬虫。能稳定拿到的只有
BWIKI：它的「活动日历」页是维基文本，每条写着 ``[[页面|「活动名」]]<small>10.15-11.05</small>``，
正好是卡片要的活动名与起止日期。

那份日历只有月日、没有时刻，所以开始按当天 10:00、结束按 23:59 落到北京时间，
误差最多几个小时——对「还剩几天」的显示足够，精确到分钟的场合不要用它。

活动日历没有封面字段。仅对当前的主活动专题查询同名头图和活动计时，
再由 WIKI 文件信息验证本次活动的图片；无法确认时保留无图卡片。
"""

import asyncio
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from app.utils import get_logger

logger = get_logger("碧蓝航线活动")

WIKI_BASE = "https://wiki.biligame.com/blhx"
WIKI_API = f"{WIKI_BASE}/api.php"
## 日历页的页面名；条目名带书名号，分类与时间都在这一页里
CALENDAR_PAGE = "活动日历"

CACHE_TTL_SECONDS = 600
REQUEST_TIMEOUT_SECONDS = 20
COVER_TIMEOUT_SECONDS = 3
# 前端 useAzurlaneActivitySource 的总等待为 20 秒；可选封面需留出返回日历的余量。
COVER_RESPONSE_RESERVE_SECONDS = 1

## 那个 WIKI 前面有 WAF：UA 只写到一半、或者缺 Accept 这一套，它直接回 567
WIKI_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Referer": f"{WIKI_BASE}/",
}

BEIJING = timezone(timedelta(hours=8))

## [[页面|「活动名」]]<small>10.15-11.05</small>
## 页面名里可能带 #锚点，显示文本可能缺省（此时退回页面名）
CALENDAR_ROW = re.compile(
    r"\[\[(?P<page>[^\]|]+?)(?:\|(?P<label>[^\]]*))?\]\]\s*"
    r"<small>\s*(?P<start_month>\d{1,2})\.(?P<start_day>\d{1,2})\s*"
    r"-\s*(?P<end_month>\d{1,2})\.(?P<end_day>\d{1,2})\s*</small>"
)
WIKI_COMMENT = re.compile(r"<!--.*?-->", re.S)
## 活动名统一从书名号里取，取不到再退回页面名
QUOTED_NAME = re.compile(r"「(?P<name>[^「」]+)」")
## 专题首部海域活动计时包含实际年份，区分同名复刻。
TOPIC_TIMER = re.compile(
    r"\{\{活动计时\|海域活动\|(\d{4}/\d{1,2}/\d{1,2}) \d{1,2}:\d{2}"
    r"\|(\d{4}/\d{1,2}/\d{1,2}) \d{1,2}:\d{2}\}\}"
)


_cache: tuple[float, dict[str, Any]] | None = None


def _at(month: int, day: int, hour: int, minute: int, year: int) -> datetime:
    """按北京时间拼一个时刻"""

    return datetime(year, month, day, hour, minute, tzinfo=BEIJING)


async def _wikitext(client: httpx.AsyncClient, page: str) -> str:
    """取某一页的维基文本，页面不存在时给空串"""

    response = await client.get(
        WIKI_API,
        params={
            "action": "parse",
            "page": page,
            "prop": "wikitext",
            "format": "json",
            "formatversion": "2",
        },
    )
    response.raise_for_status()
    payload = response.json()
    parsed = payload.get("parse") if isinstance(payload, dict) else None
    if not isinstance(parsed, dict):
        return ""
    text = parsed.get("wikitext")
    return text if isinstance(text, str) else ""


def _build_activity(row: re.Match[str], now: datetime) -> dict[str, Any] | None:
    """把日历里的一行整理成卡片要的字段；起止不合法就返回 None。

    日历只写月日，年份得自己推：同一组月日在前一年、当年、次年各有一种落法，
    取「现在正好落在区间内」的那种；没有进行中的，就取最近一个还没开始的，
    再没有才取刚刚结束的。跨年（12 月开到 1 月）也在这里一并处理——只按当年
    拼再给结束年 +1 的话，年初读跨年活动会把它整个挪到下一轮。
    """

    page = row.group("page").strip()
    label = (row.group("label") or "").strip()
    matched = QUOTED_NAME.search(label)
    name = matched.group("name").strip() if matched else label or page
    if not name:
        return None

    start_month = int(row.group("start_month"))
    start_day = int(row.group("start_day"))
    end_month = int(row.group("end_month"))
    end_day = int(row.group("end_day"))
    ## 结束的月日写在开始之前（12.20-01.10）就是跨年
    spans_year = (end_month, end_day) < (start_month, start_day)

    candidates: list[tuple[datetime, datetime]] = []
    for start_year in (now.year - 1, now.year, now.year + 1):
        try:
            start = _at(start_month, start_day, 10, 0, start_year)
            end = _at(
                end_month,
                end_day,
                23,
                59,
                start_year + 1 if spans_year else start_year,
            )
        except ValueError:
            ## 2 月 29 日之类的边界，日历写错就跳过这一种落法
            continue
        candidates.append((start, end))

    if not candidates:
        return None

    running = [item for item in candidates if item[0] <= now < item[1]]
    if running:
        start, end = running[-1]
    else:
        ## 没有进行中的就取「离现在最近」的一场：刚结束的和马上要开始的都算。
        ## 不能无条件挑未来那种——日历里已经到期、还没撤下的活动会被推成下一年的
        ## 排期，横幅也会拿它当下一场
        def distance(item: tuple[datetime, datetime]) -> float:
            start_at, end_at = item
            return min(
                abs((start_at - now).total_seconds()),
                abs((now - end_at).total_seconds()),
            )

        start, end = min(candidates, key=distance)

    return {
        "name": name,
        "description": "",
        "startTime": start.isoformat(),
        "endTime": end.isoformat(),
        "cover": "",
        "kind": "",
        "url": f"{WIKI_BASE}/{quote(page)}",
    }


def _topic_page(activity: dict[str, Any]) -> str:
    """仅允许日历直接链接的同名主活动专题，不给其下的子活动借图。"""
    page = f"碧蓝海事局{activity['name']}活动专题"
    return page if activity["url"] == f"{WIKI_BASE}/{quote(page)}" else ""


async def _topic_cover(
    client: httpx.AsyncClient, activity: dict[str, Any], page: str
) -> str:
    text = WIKI_COMMENT.sub("", await _wikitext(client, page)).lstrip()
    # 只认专题显式标注、与日历活动同名的头图，不从杂图列表猜测。
    header = re.fullmatch(
        r"\[\[(?:File|文件):(?P<file>"
        + re.escape(activity["name"])
        + r"头图\.(?i:jpg|jpeg|png|webp))(?:\|[^\]\r\n]*)?\]\]",
        text.partition("\n")[0].strip(),
    )
    timers = TOPIC_TIMER.findall(text)
    if header is None or len(timers) != 1:
        return ""

    start = datetime.fromisoformat(activity["startTime"]).date()
    end = datetime.fromisoformat(activity["endTime"]).date()
    dates = tuple(datetime.strptime(value, "%Y/%m/%d").date() for value in timers[0])
    if dates != (start, end):
        return ""

    filename = header.group("file")
    response = await client.get(
        WIKI_API,
        params={
            "action": "query",
            "titles": f"File:{filename}",
            "prop": "imageinfo",
            "iiprop": "url|mime|timestamp",
            "format": "json",
            "formatversion": "2",
        },
    )
    response.raise_for_status()
    pages = response.json()["query"]["pages"]
    if not isinstance(pages, list) or len(pages) != 1:
        return ""
    image_page = pages[0]
    if (
        not isinstance(image_page, dict)
        or image_page.get("imagerepository") != "local"
        or image_page.get("title") not in (f"文件:{filename}", f"File:{filename}")
    ):
        return ""
    images = image_page.get("imageinfo")
    if not isinstance(images, list) or len(images) != 1:
        return ""
    image = images[0]
    if not isinstance(image, dict) or image.get("mime") not in (
        "image/jpeg",
        "image/png",
        "image/webp",
    ):
        return ""
    uploaded = datetime.fromisoformat(image["timestamp"])
    if (
        uploaded.tzinfo is None
        or not start <= uploaded.astimezone(BEIJING).date() <= end
    ):
        return ""
    url = image["url"]
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.netloc != "patchwiki.biligame.com"
        or not parsed.path.startswith("/images/blhx/")
    ):
        return ""
    return url


async def _fill_current_cover(
    client: httpx.AsyncClient,
    activities: list[dict[str, Any]],
    now: datetime,
    request_started: float,
) -> None:
    """同一轮最多补取一个正在进行的主活动封面，不让图片拖慢日历。"""
    current = max(
        (
            activity
            for activity in activities
            if _topic_page(activity)
            and datetime.fromisoformat(activity["startTime"])
            <= now
            < datetime.fromisoformat(activity["endTime"])
        ),
        key=lambda activity: activity["startTime"],
        default=None,
    )
    remaining = min(
        COVER_TIMEOUT_SECONDS,
        REQUEST_TIMEOUT_SECONDS
        - COVER_RESPONSE_RESERVE_SECONDS
        - (time.monotonic() - request_started),
    )
    if current is None or remaining <= 0:
        return
    try:
        async with asyncio.timeout(remaining):
            current["cover"] = await _topic_cover(client, current, _topic_page(current))
    except (httpx.HTTPError, ValueError, KeyError, TypeError, TimeoutError):
        # 日历已成功，红链、错误的文件元数据或封面超时仅降级为无图。
        return


async def fetch_azurlane_activities(*, force: bool = False) -> dict[str, Any] | None:
    """取回碧蓝航线当前的活动。

    成功时返回与其它活动源一致的形状（``activities`` 里每条含活动名、起止、
    封面与条目页地址）；日历取不到时返回 None，由调用方决定怎么降级。
    """

    global _cache
    if not force and _cache is not None and time.time() - _cache[0] < CACHE_TTL_SECONDS:
        return _cache[1]

    now = datetime.now(BEIJING)
    request_started = time.monotonic()
    headers = WIKI_HEADERS
    try:
        async with httpx.AsyncClient(
            timeout=REQUEST_TIMEOUT_SECONDS, headers=headers, follow_redirects=True
        ) as client:
            text = WIKI_COMMENT.sub("", await _wikitext(client, CALENDAR_PAGE))
            if not text.strip():
                raise ValueError("活动日历页内容为空")

            activities: list[dict[str, Any]] = []
            ## 同名活动可能是不同场次（复刻），去重得连起止一起比
            seen: set[tuple[str, str, str]] = set()
            for row in CALENDAR_ROW.finditer(text):
                activity = _build_activity(row, now)
                if activity is None:
                    continue
                key = (activity["name"], activity["startTime"], activity["endTime"])
                if key in seen:
                    continue
                seen.add(key)
                activities.append(activity)

            if not activities:
                raise ValueError("活动日历页没有解析出活动")
            await _fill_current_cover(client, activities, now, request_started)

    except Exception as e:
        logger.opt(exception=True).warning(
            f"获取碧蓝航线活动失败: {type(e).__name__}: {e}"
        )
        ## 取不到就给上次成功的结果，但要说清楚这是旧数据：前端据此提示「可能已过期」，
        ## 也不会把它当成一次成功而清掉重试
        if _cache is not None:
            return {**_cache[1], "stale": True}
        return None

    data = {
        "version": "",
        "versionName": "",
        "startTime": "",
        "endTime": "",
        "cover": "",
        "activities": activities,
        # 正常取到就是新鲜数据；回退旧缓存时上面会把它改成 True
        "stale": False,
    }
    _cache = (time.time(), data)
    return data
