#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team
#   SPDX-License-Identifier: AGPL-3.0-or-later

"""后台游戏日历取数，复用首页已使用的公开活动源。"""

from collections.abc import Mapping
from datetime import datetime

import httpx

from app.tools.common.game_calendar.azurlane import fetch_azurlane_activities
from app.tools.common.game_calendar.sra import fetch_sra_activities
from app.utils import UTC8

# 与首页游戏键对应；后台使用中文档，避免切换界面语言改变活动标识。
CALENDAR_GAMES = {
    "endfield": ("end", "明日方舟：终末地"),
    "starrail": ("sr", "崩坏：星穹铁道"),
    "genshin": ("ys", "原神"),
    "zenless": ("zzz", "绝区零"),
    "wutheringwaves": ("ww", "鸣潮"),
    "nte": ("nte", "异环"),
    "reverse1999": ("", "重返未来：1999"),
    "bluearchive": ("ba-cn", "碧蓝档案"),
    "arknights": ("ak", "明日方舟"),
    "stellasora": ("xtlr", "星塔旅人"),
    "infinitynikki": ("infinitynikki", "无限暖暖"),
    ## 碧蓝航线不走 SRA，取数标识只用来区分完成标记；活动本身由本模块直接查 WIKI
    "azurlane": ("azurlane", "碧蓝航线"),
}
## 这个标识落到 fetch_calendar_activities 里走 WIKI，而不是 SRA
AZURLANE_SOURCE = "azurlane"
BLUEARCHIVE_SERVERS = {
    "cn": ("ba-cn", "国服"),
    "jp": ("ba-jp", "日服"),
    "global": ("ba-global", "国际服"),
}
## 活动表由上游 M9A 项目维护（原 api.1999.fan 已失效）；2026-12 起拆为档期层与内容层。
REVERSE1999_SCHEDULE_URL = "https://raw.githubusercontent.com/MAA1999/M9A/refs/heads/main/data/activity/servers/cn.json"
REVERSE1999_CONTENT_URL = "https://raw.githubusercontent.com/MAA1999/M9A/refs/heads/main/data/activity/versions.json"
_SCHEDULE_META_FIELDS = frozenset({"version_name", "start_time", "end_time"})
_EVENT_TYPE_NAMES = {"MainStory": "主线活动", "SideStory": "限时活动"}
_SECTION_FALLBACK_NAMES = {
    "combat": "版本活动",
    "re-release": "复刻活动",
    "anecdote": "轶事活动",
}


def _timestamp_iso(value: object) -> str:
    """1999 的时间为 Unix 毫秒，输出带时区的时间。"""

    if not isinstance(value, (int, float)):
        return ""
    try:
        return datetime.fromtimestamp(value / 1000, tz=UTC8).isoformat()
    except (ValueError, OverflowError, OSError):
        return ""


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_schedule_section(value: object) -> bool:
    """档期版本里的板块条目只携带时间窗（及可选的 content 引用）。"""

    return (
        isinstance(value, dict)
        and _is_number(value.get("start_time"))
        and _is_number(value.get("end_time"))
    )


def _reverse1999_name(block: Mapping[str, object], section: str) -> str:
    name = block.get("name")
    if isinstance(name, str) and name.strip():
        return name.strip()
    if isinstance(name, list):
        for item in name:
            if isinstance(item, str) and item.strip():
                return item.strip()
    event_type = block.get("event_type")
    if isinstance(event_type, str) and event_type in _EVENT_TYPE_NAMES:
        return _EVENT_TYPE_NAMES[event_type]
    return _SECTION_FALLBACK_NAMES.get(section, section)


def _reverse1999_activities(
    schedule: Mapping[str, object], content: Mapping[str, object]
) -> list[Mapping[str, object]]:
    """按档期时间窗与内容层名称合成活动列表。

    档期层给出各版本的板块时间窗，内容层按同一版本键（或 ``content`` 指向的
    追进度期变体键）给出活动名称与类型；内容缺失时退回板块默认名。
    """

    activities: list[Mapping[str, object]] = []
    for version_key, version in schedule.items():
        if not isinstance(version, dict):
            continue
        for section, entry in version.items():
            if section in _SCHEDULE_META_FIELDS or not _is_schedule_section(entry):
                continue
            ref = entry.get("content")
            if not isinstance(ref, str) or not ref.strip():
                ref = version_key
            info = content.get(ref)
            activity = info.get("activity") if isinstance(info, dict) else None
            block = activity.get(section) if isinstance(activity, dict) else None
            if not isinstance(block, dict):
                block = {}
            activities.append(
                {
                    "name": _reverse1999_name(block, section),
                    "startTime": _timestamp_iso(entry.get("start_time")),
                    "endTime": _timestamp_iso(entry.get("end_time")),
                }
            )
    return activities


async def fetch_calendar_activities(
    source: str, *, proxy: httpx.Proxy | None = None
) -> list[Mapping[str, object]] | None:
    """查询完整活动列表；取数失败由定时器隔离，下次检查再重试。"""

    if source == AZURLANE_SOURCE:
        # 碧蓝航线没有 SRA 档，活动只从碧蓝海事局 WIKI 取
        data = await fetch_azurlane_activities()
        items = data.get("activities") if data is not None else None
        return items if isinstance(items, list) else None

    if source:
        # 明日方舟、终末地、星塔旅人复用首页的 SRA 备用源，无需打开首页。
        data = await fetch_sra_activities(source)
        items = data.get("activities") if data is not None else None
        return items if isinstance(items, list) else None

    async with httpx.AsyncClient(timeout=20, proxy=proxy) as client:
        schedule_response = await client.get(REVERSE1999_SCHEDULE_URL)
        schedule_response.raise_for_status()
        content_response = await client.get(REVERSE1999_CONTENT_URL)
        content_response.raise_for_status()
    schedule = schedule_response.json()
    content = content_response.json()
    if not isinstance(schedule, dict) or not isinstance(content, dict):
        raise ValueError("1999 活动数据格式无效")
    return _reverse1999_activities(schedule, content)
