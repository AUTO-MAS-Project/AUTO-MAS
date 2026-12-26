"""时间轴页面一次读全、一次写完的接口。"""

from datetime import datetime, timedelta
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

from app.api import timeline_router
from app.config import ConfigCollection, config_manager
from app.core import Config, Plugin
from app.core.timeline import lanes
from app.execution_session import sessions
from app.execution_session.local_user_session.settings import LocalSessionSettings
from app.models.config import (
    GeneralConfig,
    GeneralUserConfig,
    GlobalConfig,
    QueueConfig,
)
from app.models.config.game import GameDeviceEntry, GameEntry

pytestmark = pytest.mark.asyncio


class Host:
    def __init__(self, client, scripts, queues, games):
        self.client = client
        self.scripts = scripts
        self.queues = queues
        self.games = games

    async def post(self, path, body=None):
        response = await self.client.post(path, json=body or {})
        assert response.status_code == 200, response.text
        return response.json()

    async def apply(self, *writes):
        return await self.post("/api/timeline/apply", {"writes": list(writes)})

    async def create(self, **queue):
        result = await self.apply({"op": "create", "ref": "a", "queue": queue})
        assert result["code"] == 200, result
        uid = result["created"]["a"]["queueId"]
        return {
            "queueId": uid,
            "timeSetIds": [str(key) for key in self.queues[uid].TimeSet.keys()],
            "queueItemIds": [str(key) for key in self.queues[uid].QueueItem.keys()],
        }

    async def script(self, name="托管", **payload):
        uid = self.scripts.add(GeneralConfig, payload={"Info": {"Name": name}})
        await self.scripts.commit()
        if payload:
            entry = self.scripts[uid]
            await entry.update(entry.validate_update(payload))
        return str(uid)


@pytest_asyncio.fixture
async def host(isolated_app_paths, monkeypatch):
    games = ConfigCollection.build([GameEntry])
    scripts = ConfigCollection.build([GeneralConfig])
    queues = ConfigCollection[QueueConfig].build([QueueConfig])
    setting = GlobalConfig.build()
    monkeypatch.setitem(config_manager._collections, "games", games)
    monkeypatch.setitem(config_manager._collections, "ScriptConfig", scripts)
    monkeypatch.setattr(Config, "GameConfig", games)
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    monkeypatch.setattr(Config, "QueueConfig", queues)
    monkeypatch.setattr(Config, "setting", setting)
    monkeypatch.setattr(Plugin, "script_types", {})
    monkeypatch.setattr(lanes, "IS_WINDOWS", True)
    monkeypatch.setattr(
        sessions,
        "configured_settings",
        lambda: LocalSessionSettings(mode="desktop-session", channels=[]),
    )
    for node in (games, scripts, queues, setting):
        await node.activate()
    app = FastAPI()
    app.include_router(timeline_router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield Host(client, scripts, queues, games)


async def test_board_puts_scripts_and_items_on_the_lanes_they_can_use(
    host, monkeypatch
):
    game_uid = host.games.add(
        GameEntry, payload={"info": {"name": "模拟器", "type": "emulator"}}
    )
    await host.games.commit()
    devices = host.games[game_uid].devices
    bound = devices.add(
        GameDeviceEntry, payload={"info": {"name": "一号机", "index": "0"}}
    )
    spare = devices.add(
        GameDeviceEntry, payload={"info": {"name": "二号机", "index": "1"}}
    )
    await devices.commit()
    emulator = {
        "Game": {"Enabled": True, "Type": "Emulator"},
        "game": {"game_id": str(game_uid), "device_id": str(bound)},
    }
    expected = {
        await host.script("模拟器托管", **emulator): (f"emu:{bound}", [f"emu:{bound}"]),
        await host.script("没选模拟器", Game=emulator["Game"]): (None, []),
        await host.script("客户端", Game={"Enabled": True, "Type": "Client"}): (
            "main",
            ["main"],
        ),
        await host.script("后台"): ("bg:1", ["bg:1", "bg:2"]),
    }
    background = list(expected)[-1]
    # 关了游戏、设备还留着的：运行时不用设备，也就不用排
    turned_off = await host.script("关了游戏", **emulator)
    await host.scripts[turned_off].update(
        host.scripts[turned_off].validate_update({"Game": {"Enabled": False}})
    )
    expected[turned_off] = expected[background]
    await Config.update_setting(
        {
            "Timeline": {
                "Rows": [
                    {"Id": "bg:2", "Name": "备份"},
                    {"Id": "emu:gone"},
                    {"Id": "main"},
                ]
            }
        }
    )
    await host.create(
        QueueItem=[
            {"uid": None, "Info": {"ScriptId": next(iter(expected))}},
            {"uid": None, "Info": {"ScriptId": background}},
        ]
    )

    board = await host.post("/api/timeline/board")

    assert board["code"] == 200, board
    assert {
        script["id"]: (script["lane"], script["lanes"]) for script in board["scripts"]
    } == expected
    turns = {script["name"] for script in board["scripts"] if script["takesTurns"]}
    assert turns == {"模拟器托管"}
    assert [item["lane"] for item in board["queues"][0]["items"]] == [
        f"emu:{bound}",
        "bg:1",
    ]
    # 存下的顺序在前，用到却没存的补在后面；没有自己名字的由页面按哪一类叫
    assert [(lane["id"], lane["kind"], lane["name"]) for lane in board["lanes"]] == [
        ("bg:2", "background", "备份"),
        ("emu:gone", "emulator", ""),
        ("main", "desktop", ""),
        (f"emu:{bound}", "emulator", "一号机"),
        ("bg:1", "background", ""),
    ]
    assert [lane["id"] for lane in board["addableLanes"]] == [
        f"emu:{spare}",
        "desktop",
        "bg:3",
    ]

    async def allowed(entry, session):
        return None

    monkeypatch.setattr("app.execution_session.admission.query_task_reason", allowed)
    client = list(expected)[2]
    scripts = (await host.post("/api/timeline/board"))["scripts"]
    assert {s["id"]: s["lanes"] for s in scripts}[client] == ["main", "desktop"]


async def test_apply_replaces_whole_groups_and_only_touches_given_fields(host):
    script = await host.script()
    users = host.scripts[script].UserData
    account = str(users.add(GeneralUserConfig))
    await users.commit()
    info = {"ScriptId": script, "UserIds": [account]}
    queue = await host.create(
        Info={"Name": "早上", "TimeEnabled": True},
        TimeSet=[
            {"uid": None, "Info": {"Days": ["Monday"]}},
            {"uid": None},
        ],
        QueueItem=[
            {"uid": None, "Info": info, "Schedule": {"Days": ["Friday"]}},
            {"uid": None, "Info": info},
        ],
    )
    first, dropped = queue["queueItemIds"]
    result = await host.apply(
        {
            "op": "update",
            "queueId": queue["queueId"],
            "queue": {
                "Info": {"AfterAccomplish": "Sleep"},
                "QueueItem": [
                    {"uid": None, "Info": {"ScriptId": script}},
                    {"uid": first, "Info": {"ExpectedMinutes": 5}},
                ],
                "TimeSet": [{"uid": uid} for uid in reversed(queue["timeSetIds"])],
            },
        },
        {
            "op": "create",
            "ref": "拆出来的",
            "queue": {"QueueItem": [{"uid": None, "Info": info}]},
        },
    )
    assert result["code"] == 200, result
    saved, other = (await host.post("/api/timeline/board"))["queues"]
    assert other["queueId"] == result["created"]["拆出来的"]["queueId"]
    assert saved["data"]["Info"]["Name"] == "早上"
    assert saved["data"]["Info"]["AfterAccomplish"] == "Sleep"
    assert [slot["uid"] for slot in saved["timeSets"]] == queue["timeSetIds"][::-1]
    assert saved["timeSets"][1]["data"]["Info"]["Days"] == ["Monday"]
    added, kept = saved["items"]
    assert added["uid"] not in (first, dropped)
    assert kept["uid"] == first
    assert kept["data"]["Info"]["ExpectedMinutes"] == 5
    assert kept["data"]["Info"]["UserIds"] == [account]
    assert kept["data"]["Schedule"]["Days"] == ["Friday"]

    # 同一次里关掉定时并清空，也能关掉再打开
    for enabled, slots in ((False, []), (True, [{"uid": None}])):
        result = await host.apply(
            {
                "op": "update",
                "queueId": queue["queueId"],
                "queue": {"Info": {"TimeEnabled": enabled}, "TimeSet": slots},
            },
        )
        assert result["code"] == 200, result
    await host.apply({"op": "delete", "queueId": queue["queueId"]})
    assert [str(uid) for uid in host.queues.keys()] == [other["queueId"]]


async def test_apply_keeps_nothing_when_any_write_is_invalid(host):
    script = await host.script()
    timed = await host.create(
        Info={"Name": "原样", "TimeEnabled": True},
        TimeSet=[{"uid": None}],
        QueueItem=[{"uid": None, "Info": {"ScriptId": script}}],
    )
    plain = await host.create(QueueItem=[{"uid": None, "Info": {"ScriptId": script}}])
    before = host.queues.model_dump(context={"audience": "persist"})
    item = plain["queueItemIds"][0]

    def update(**queue):
        return {"op": "update", "queueId": plain["queueId"], "queue": queue}

    def create(**queue):
        return {"op": "create", "ref": "b", "queue": queue}

    for bad in (
        create(QueueItem=[{"uid": None, "Info": {"ScriptId": str(uuid4())}}]),
        create(
            QueueItem=[
                {"uid": None, "Info": {"ScriptId": script, "UserIds": [str(uuid4())]}}
            ]
        ),
        update(TimeSet=[{"uid": None}]),
        update(QueueItem=[{"uid": item}, {"uid": timed["queueItemIds"][0]}]),
        update(QueueItem=[{"uid": item, "Info": {"ScriptId": str(uuid4())}}]),
        create(Info={"IfScriptBeforeTask": True, "ScriptBeforeTask": "D:/没有.bat"}),
        {"op": "delete", "queueId": str(uuid4())},
    ):
        result = await host.apply(
            {
                "op": "update",
                "queueId": timed["queueId"],
                "queue": {"Info": {"Name": "改了"}, "TimeSet": [], "QueueItem": []},
            },
            create(Info={"Name": "新的"}),
            bad,
        )
        assert result["code"] in (404, 409), (bad, result)
        assert host.queues.model_dump(context={"audience": "persist"}) == before


async def test_queue_without_items_can_hold_a_timed_power_action(host):
    created = await host.create(
        Info={"Name": "关机", "TimeEnabled": True, "AfterAccomplish": "Shutdown"},
        TimeSet=[{"uid": None}],
        QueueItem=[],
    )
    queue = host.queues[created["queueId"]]
    assert queue.Info.AfterAccomplish == "Shutdown"
    assert len(queue.TimeSet) == 1 and not len(queue.QueueItem)


async def test_paused_queue_stays_editable_and_resumes_a_full_interval_later(host):
    script = await host.script()
    # 停用的队列删掉以后撤销，会原样再建一条
    created = await host.create(
        Info={"PausedTriggers": ["Time", "Cycle"]},
        Cycle={"IntervalMinutes": 60},
        TimeSet=[{"uid": None}],
        QueueItem=[{"uid": None, "Info": {"ScriptId": script}}],
    )
    queue = host.queues[created["queueId"]]
    queue.Cycle.LastRunAt = datetime.now().astimezone() - timedelta(days=3)
    await queue.commit()

    def update(**fields):
        return {"op": "update", "queueId": created["queueId"], "queue": fields}

    result = await host.apply(
        update(Cycle={"IntervalMinutes": 90}, TimeSet=[{"uid": None}, {"uid": None}])
    )
    assert result["code"] == 200, result
    assert not queue.Info.CycleEnabled and not queue.Info.TimeEnabled

    now = datetime.now().astimezone()
    await host.apply(
        update(Info={"TimeEnabled": True, "CycleEnabled": True, "PausedTriggers": None})
    )
    assert queue.Cycle.NextRunAt > now + timedelta(minutes=88)

    # 同一次里给了下次，就用给的
    planned = now + timedelta(hours=20)
    for info, cycle in (
        ({"CycleEnabled": False, "PausedTriggers": ["Cycle"]}, {}),
        (
            {"CycleEnabled": True, "PausedTriggers": None},
            {"NextRunAtOverride": planned.isoformat()},
        ),
    ):
        result = await host.apply(update(Info=info, Cycle=cycle))
        assert result["code"] == 200, result
    assert queue.Cycle.NextRunAt == planned


async def test_undo_rebuilds_a_queue_the_old_page_made(host):
    """定时关着却留着时间、有没填的空行，移除以后撤销要照原样建回来。"""
    script = await host.script()
    first, last = [await host.create(Info={"Name": name}) for name in "头尾"]
    result = await host.apply(
        {
            "op": "create",
            "ref": "a",
            "before": last["queueId"],
            "fromTimeline": False,
            "queue": {
                "Info": {"Name": "旧", "TimeEnabled": False},
                "TimeSet": [{"uid": None, "Info": {"Days": ["Monday"]}}],
                "QueueItem": [
                    {"uid": None, "Info": {"ScriptId": "-"}},
                    {"uid": None, "Info": {"ScriptId": script}},
                ],
            },
        },
        {"op": "create", "ref": "b", "before": str(uuid4()), "queue": {}},
    )
    assert result["code"] == 200, result
    queues = (await host.post("/api/timeline/board"))["queues"]
    ids = [result["created"][ref]["queueId"] for ref in "ab"]
    assert [queue["queueId"] for queue in queues] == [
        first["queueId"],
        ids[0],
        last["queueId"],
        ids[1],
    ]
    # 放回来的还算旧页面建的，跑完一次不会整条删掉
    assert [queue["fromTimeline"] for queue in queues] == [True, False, True, True]
    rebuilt = queues[1]
    assert [slot["data"]["Info"]["Days"] for slot in rebuilt["timeSets"]] == [
        ["Monday"]
    ]
    assert [i["data"]["Info"]["ScriptId"] for i in rebuilt["items"]] == ["-", script]


async def test_new_items_leave_out_deleted_accounts(host):
    script = await host.script()
    users = host.scripts[script].UserData
    account = str(users.add(GeneralUserConfig))
    await users.commit()

    def item(*accounts):
        return {"uid": None, "Info": {"ScriptId": script, "UserIds": list(accounts)}}

    created = await host.create(QueueItem=[item(account, str(uuid4()))])
    result = await host.apply(
        {
            "op": "update",
            "queueId": created["queueId"],
            "queue": {"QueueItem": [item(str(uuid4()), account)]},
        }
    )
    assert result["code"] == 200, result
    (saved,) = host.queues[created["queueId"]].QueueItem.values()
    assert [str(uid) for uid in saved.Info.UserIds] == [account]


async def test_emulator_chosen_by_a_script_shows_up_unscheduled(host):
    game_uid = host.games.add(GameEntry, payload={"info": {"type": "emulator"}})
    await host.games.commit()
    device = host.games[game_uid].devices.add(GameDeviceEntry)
    await host.games[game_uid].devices.commit()
    await host.script(
        Game={"Enabled": True, "Type": "Emulator"},
        game={"game_id": str(game_uid), "device_id": str(device)},
    )
    await host.script("后台")
    lanes = (await host.post("/api/timeline/board"))["lanes"]
    assert [lane["id"] for lane in lanes] == ["main", f"emu:{device}"]


async def test_rows_do_not_trade_places_with_their_queues(host):
    script = await host.script("后台")
    for row in ("10", "2", ""):
        item = {"uid": None, "Info": {"ScriptId": script, "BackgroundRow": row}}
        await host.create(QueueItem=[item])
    lanes = (await host.post("/api/timeline/board"))["lanes"]
    assert [lane["id"] for lane in lanes] == ["main", "bg:1", "bg:2", "bg:10"]


async def test_queue_can_follow_one_made_in_the_same_batch(host):
    old = await host.create(Info={"Name": "原来就有"})
    result = await host.apply(
        {
            "op": "create",
            "ref": "后",
            "followRef": "前",
            "queue": {"Info": {"FollowMinutes": 5}},
        },
        {
            "op": "update",
            "queueId": old["queueId"],
            "followRef": "前",
            "queue": {"Info": {"FollowMinutes": 7}},
        },
        {"op": "create", "ref": "前", "queue": {}},
    )
    made = {ref: row["queueId"] for ref, row in result["created"].items()}
    follows = {
        uid: (str(host.queues[uid].Info.FollowQueueId), minutes)
        for uid, minutes in ((made["后"], 5), (old["queueId"], 7))
        if host.queues[uid].Info.FollowMinutes == minutes
    }
    assert follows == {made["后"]: (made["前"], 5), old["queueId"]: (made["前"], 7)}


async def test_the_one_waiting_behind_a_rebuilt_queue_still_runs(host):
    """移除一串中间那条又撤销：最后一条正等着的那一次不能丢。"""
    head = await host.create()
    last = await host.create(
        Info={"FollowQueueId": head["queueId"], "FollowMinutes": 5}
    )
    planned = datetime.now().astimezone() + timedelta(minutes=5)
    result = await host.apply(
        {"op": "create", "ref": "中", "queue": {}},
        {
            "op": "update",
            "queueId": last["queueId"],
            "followRef": "中",
            "queue": {
                "Info": {"CycleEnabled": True},
                "Cycle": {"NextRunAtOverride": planned.isoformat()},
            },
        },
    )
    assert result["code"] == 200, result
    queue = host.queues[last["queueId"]]
    assert str(queue.Info.FollowQueueId) == result["created"]["中"]["queueId"]
    assert queue.Info.CycleEnabled
    assert queue.Cycle.NextRunAt == planned


async def test_board_shows_script_files_and_forgets_a_deleted_head(host, tmp_path):
    files = {}
    for key in ("ScriptBeforeTask", "ScriptAfterTask"):
        path = tmp_path / f"{key}.bat"
        path.write_text("@echo hi\n")
        files |= {key: str(path), f"If{key}": True}
    head = await host.create(Info=files)
    await host.create(Info={"FollowQueueId": head["queueId"]})

    async def follows():
        queues = (await host.post("/api/timeline/board"))["queues"]
        return {row["queueId"]: row["data"]["Info"] for row in queues}

    before = await follows()
    info = before.pop(head["queueId"])
    assert {key: info[key] for key in files} == files
    (follower,) = before.values()
    assert follower["FollowQueueId"] == head["queueId"]
    await Config.del_queue(head["queueId"])
    (follower,) = (await follows()).values()
    assert follower["FollowQueueId"] is None
