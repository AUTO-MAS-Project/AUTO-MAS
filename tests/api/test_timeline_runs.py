"""时间轴旁听正在跑的任务，跑完记下起止、结果和日志。"""

import asyncio
from datetime import datetime, timedelta

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

import app.api.timeline as timeline
from app.api.timeline import router
from app.core.timeline.queue_writes import create_queue
from app.core.timeline.run_records import _RunRecords
from app.core.timeline.run_watch import RunWatch
from app.models.schema import HistoryWrite
from app.task.script_expander import ScriptExpander
from tests.support.history import store as store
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
    qid, queue = await create_queue({"QueueItem": [item, item]})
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
    assert not record["interrupted"]
    assert record["acceptedAt"] <= record["startedAt"] <= record["endedAt"]
    user = record["users"][0]
    assert (user["id"], user["status"]) == (account, "异常")
    assert user["startedAt"] <= user["endedAt"]
    for query in ({}, {"userId": account}):
        log = await post("log", recordId=node, **query)
        assert log["content"] == "模拟器没开起来"
    assert first != second


async def test_log_is_the_history_of_this_run(scheduler, post, store, monkeypatch):
    """专项把日志写进历史记录的，看的是这一次的那条；早先的、别的托管的都不算。"""
    manager, _, _, sid = scheduler
    monkeypatch.setattr("app.core.History", store)

    async def run_script(self, script):
        (user, *_) = script.user_list
        await script.set_state(status="运行")
        await user.set_state(status="运行")
        name, now = script.info.name, datetime.now().astimezone()
        for text, owner, at in (
            ("昨天这时候的", name, now - timedelta(days=1)),
            ("别的托管的", f"{name} 2", now),
            ("这一次的", name, now),
        ):
            await store.record(
                HistoryWrite(
                    time=at,
                    username=user.info.name,
                    script_name=owner,
                    status="success",
                    message="完成",
                    logs=text,
                )
            )
        await user.set_state(status="完成")
        await script.set_state(status="完成")

    monkeypatch.setattr(ScriptExpander, "_run_script", run_script)
    qid, _ = await create_queue({"QueueItem": [{"Info": {"ScriptId": str(sid)}}]})
    uid = await manager.start("AutoProxy", {0: {"uid": str(qid)}})
    run = manager.task_handler.get(uid)
    if run is not None:
        await asyncio.wait_for(run.accomplish.wait(), 5)
    async with asyncio.timeout(5):
        while not (runs := await _runs(post, uid)):
            await asyncio.sleep(0.01)
    (record,) = runs
    account = record["users"][0]["id"]
    log = await post("log", recordId=record["recordId"], userId=account)
    assert log["content"].strip() == "这一次的"


async def test_run_cut_off_by_a_quit_is_still_there(scheduler, post, monkeypatch):
    """跑到一半软件没了，重开以后查得到这一次，写成没跑完；开几次都只有一条。"""
    manager, _, _, sid = scheduler
    release = asyncio.Event()

    async def run_script(self, script):
        (user, *_) = script.user_list
        await script.set_state(status="运行")
        await user.set_state(status="运行")
        await release.wait()

    monkeypatch.setattr(ScriptExpander, "_run_script", run_script)
    qid, _ = await create_queue({"QueueItem": [{"Info": {"ScriptId": str(sid)}}]})
    uid = await manager.start("AutoProxy", {0: {"uid": str(qid)}})
    run = manager.task_handler[uid]
    async with asyncio.timeout(5):
        while uid not in RunWatch.tasks or len(RunWatch.tasks[uid].spans) < 2:
            await asyncio.sleep(0.01)
        live = RunWatch.tasks
        monkeypatch.setattr(RunWatch, "_tasks", {})
        while not await _runs(post, uid):
            await asyncio.sleep(0.01)
    # 还在跑的不算跑过
    monkeypatch.setattr(RunWatch, "_tasks", live)
    assert await _runs(post, uid) == []

    monkeypatch.setattr(RunWatch, "_tasks", {})
    for _ in range(2):
        monkeypatch.setattr(timeline, "RunRecords", _RunRecords())
        (record,) = await _runs(post, uid)
        assert (record["status"], record["interrupted"]) == ("failed", True)
        assert (record["queueId"], record["trigger"]) == (str(qid), "manual")
        assert record["startedAt"] <= record["endedAt"]
        assert record["users"][0]["status"] == "运行"
    release.set()
    await asyncio.wait_for(run.accomplish.wait(), 5)


async def test_tasks_that_end_at_once_are_not_taken_for_a_quit(
    scheduler, post, monkeypatch
):
    """几个任务刚开跑就一起结束，各记各的，不会被开跑时留的底盖掉。"""
    manager, _, _, sid = scheduler
    together = asyncio.Barrier(6)

    async def run_script(self, script):
        await script.set_state(status="运行")
        await together.wait()
        await script.set_state(status="完成")

    monkeypatch.setattr(ScriptExpander, "_run_script", run_script)
    item = {"Info": {"ScriptId": str(sid)}}
    queues = [await create_queue({"QueueItem": [item]}) for _ in range(6)]
    tasks = await asyncio.gather(
        *(manager.start("AutoProxy", {0: {"uid": str(uid)}}) for uid, _ in queues)
    )
    async with asyncio.timeout(5):
        while manager.task_handler or RunWatch.tasks:
            await asyncio.sleep(0.01)
    for uid in tasks:
        (record,) = await _runs(post, uid)
        assert (record["status"], record["interrupted"]) == ("done", False)


@pytest.mark.parametrize("code, status", [(0, "done"), (3, "failed")])
async def test_queue_with_only_a_script_file_is_one_block(
    scheduler, post, tmp_path, code, status
):
    manager, _, queues, _ = scheduler
    path = tmp_path / "备份.py"
    path.write_text(f"print('hello')\nraise SystemExit({code})\n")
    qid, _ = await create_queue(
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
    qid, _ = await create_queue(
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
