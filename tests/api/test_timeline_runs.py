"""时间轴旁听正在跑的任务，跑完记下起止、结果和日志。"""

import asyncio
from datetime import datetime, timedelta

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.timeline import router
from app.core import Config
from app.core.run_watch import RunWatch
from app.task.script_expander import ScriptExpander
from tests.support.scheduler import scheduler as scheduler

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def post(scheduler, isolated_app_paths, monkeypatch):
    manager, scripts, queues, _ = scheduler
    monkeypatch.setattr("app.core.TaskManager", manager)
    # 别的用例里没走完的任务会留在这里
    monkeypatch.setattr(RunWatch, "_tasks", {})
    monkeypatch.setattr(isolated_app_paths, "ScriptConfig", scripts)
    monkeypatch.setattr(isolated_app_paths, "QueueConfig", queues)
    app = FastAPI()
    app.include_router(router)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:

        async def call(path, **body):
            reply = (await client.post(f"/api/timeline/{path}", json=body)).json()
            assert reply["code"] == 200, reply
            return reply

        yield call


async def _runs(post, task_id):
    """只看这个任务的：同一个进程里别的用例也在跑任务。"""
    now = datetime.now().astimezone()
    day = timedelta(days=1)
    window = {"start": (now - day).isoformat(), "end": (now + day).isoformat()}
    runs = (await post("runs", **window))["runs"]
    return [run for run in runs if run["taskId"] == str(task_id)]


async def test_running_blocks_are_matched_and_recorded(scheduler, post, monkeypatch):
    manager, scripts, queues, sid = scheduler
    account = str(next(iter(scripts[sid].UserData.keys())))
    release = asyncio.Event()

    async def run_script(self, script):
        (user, *_) = script.user_list
        await script.set_state(status="运行")
        await user.set_state(status="运行")
        await release.wait()
        await script.append_log("模拟器没开起来")
        await user.set_state(status="异常")
        await script.set_state(status="异常")

    monkeypatch.setattr(ScriptExpander, "_run_script", run_script)
    item = {"Info": {"ScriptId": str(sid)}}
    qid, queue = await Config.create_queue({"QueueItem": [item, item]})
    first, second = (str(uid) for uid in queue.QueueItem.keys())

    # 从第二项往后跑：同一个托管排了两次，也要认出是后面那一项
    uid = await manager.start(
        "AutoProxy", {0: {"uid": str(qid), "children": {0: {"uid": second}}}}
    )
    run = manager.task_handler[uid]
    async with asyncio.timeout(5):
        while (
            not (tasks := (await post("live"))["tasks"]) or len(tasks[0]["spans"]) < 2
        ):
            await asyncio.sleep(0.01)
    (task,) = tasks
    ((node, place),) = task["places"].items()
    assert (task["taskId"], task["queueId"]) == (str(uid), str(qid))
    assert place["queueItemId"] == second
    assert task["spans"][node]["startedAt"] and not task["spans"][node]["endedAt"]

    release.set()
    await asyncio.wait_for(run.accomplish.wait(), 5)
    (record,) = await _runs(post, uid)
    assert (await post("live"))["tasks"] == []
    assert (record["recordId"], record["queueItemId"]) == (node, second)
    assert (record["status"], record["trigger"]) == ("failed", "manual")
    assert record["acceptedAt"] <= record["startedAt"] <= record["endedAt"]
    user = record["users"][0]
    assert (user["id"], user["status"]) == (account, "异常")
    assert user["startedAt"] <= user["endedAt"]
    for query in ({}, {"userId": account}):
        log = await post("log", recordId=node, **query)
        assert log["content"] == "模拟器没开起来"
    assert first != second


@pytest.mark.parametrize("code, status", [(0, "done"), (3, "failed")])
async def test_queue_with_only_a_script_file_is_one_block(
    scheduler, post, tmp_path, code, status
):
    manager, _, queues, _ = scheduler
    path = tmp_path / "备份.py"
    path.write_text(f"print('hello')\nraise SystemExit({code})\n")
    qid, _ = await Config.create_queue(
        {"Info": {"IfScriptBeforeTask": True, "ScriptBeforeTask": str(path)}}
    )
    uid = await manager.start("AutoProxy", {0: {"uid": str(qid)}})
    run = manager.task_handler[uid]
    await asyncio.wait_for(run.accomplish.wait(), 20)
    (record,) = await _runs(post, uid)
    assert (record["scriptFile"], record["lane"]) == (str(path), "bg:1")
    assert (record["queueId"], record["status"]) == (str(qid), status)
    assert "hello" in (await post("log", recordId=record["recordId"]))["content"]


async def test_queue_scripts_are_blocks_around_the_items(
    scheduler, post, tmp_path, monkeypatch
):
    manager, _, _, sid = scheduler
    paths = {}
    for name, code in (("前", 0), ("后", 3)):
        paths[name] = tmp_path / f"{name}.py"
        paths[name].write_text(
            f"print('from-{name == '前'}')\nraise SystemExit({code})\n"
        )

    async def run_script(self, script):
        await script.set_state(status="运行")
        await script.set_state(status="完成")

    monkeypatch.setattr(ScriptExpander, "_run_script", run_script)
    qid, _ = await Config.create_queue(
        {
            "Info": {
                "IfScriptBeforeTask": True,
                "ScriptBeforeTask": str(paths["前"]),
                "IfScriptAfterTask": True,
                "ScriptAfterTask": str(paths["后"]),
            },
            "QueueItem": [{"Info": {"ScriptId": str(sid)}}],
        }
    )
    uid = await manager.start("AutoProxy", {0: {"uid": str(qid)}})
    run = manager.task_handler[uid]
    await asyncio.wait_for(run.accomplish.wait(), 20)
    records = {record["fileRole"]: record for record in await _runs(post, uid)}
    before, item, after = records["before"], records[None], records["after"]
    assert before["acceptedAt"] == before["startedAt"] < before["endedAt"]
    # 托管从运行前的脚本跑完算轮到，不是从受理算
    assert before["endedAt"] == item["dueAt"]
    assert item["endedAt"] <= after["startedAt"] < after["endedAt"]
    assert (before["status"], after["status"]) == ("done", "failed")
    for record, text in ((before, "from-True"), (after, "from-False")):
        log = (await post("log", recordId=record["recordId"]))["content"]
        assert text in log and log.count("from-") == 1


async def test_watching_never_gets_in_the_way(scheduler, post, monkeypatch):
    """旁听出错只写日志，任务照跑。"""
    manager, _, _, sid = scheduler
    monkeypatch.setattr(
        ScriptExpander,
        "_run_script",
        lambda self, script: script.set_state(status="完成"),
    )

    def broken(task):
        raise RuntimeError("坏了")

    monkeypatch.setattr(RunWatch, "begin", broken)
    uid = await manager.start(
        "AutoProxy", {0: {"uid": "-", "children": {0: {"uid": str(sid)}}}}
    )
    run = manager.task_handler[uid]
    await asyncio.wait_for(run.accomplish.wait(), 5)
    assert run.error is None and run.task_info.info.status == "success"
    assert await _runs(post, uid) == []
