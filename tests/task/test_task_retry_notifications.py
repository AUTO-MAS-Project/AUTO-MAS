"""覆盖设置页 -> 真实账号执行器 -> 原有通知渠道。"""

import asyncio
from types import SimpleNamespace

import pytest

from app.core import Notify
from app.task.context import TaskContext
from app.task.mode_worker import AutoProxyWorker
from app.task.run_flow import begin_attempt, observe_run
from tests.support.retry_notifications import notification as notification
from tests.support.retry_notifications import set_enabled
from tests.support.scheduler import create_runtime_tree


async def run_script(logic, *, wait_until_running=None, drain=True):
    root, script, user = await create_runtime_tree(user_id="default")

    class Adapter(AutoProxyWorker):
        async def main_logic(self):
            await logic(self)

    worker = Adapter(
        SimpleNamespace(task_info=root, script_info=script, context=TaskContext()),
        user,
        None,
    )
    with Notify.task_notification_batch(task_id=root.task_id):
        if wait_until_running is None:
            await worker.run()
        else:
            worker.start()
            await asyncio.wait_for(wait_until_running.wait(), 2)
            await worker.stop()
    if drain:
        assert await Notify.tasks.drain_notifications(2)
    return user


@pytest.mark.asyncio
async def test_setting_off_by_default_then_routes_only_actual_retry_through_existing_webhook(
    notification,
):
    client, relay = notification
    sent = relay.sent
    channels = (await client.get("/api/setting/notify/channels")).json()["channels"]
    policy = next(channel for channel in channels if channel["key"] == "policy")
    field = next(
        field
        for field in policy["fields"]["global"]
        if field["name"] == "IfSendTaskRetry"
    )
    assert (
        field["control"] == "bool"
        and field["labelKey"] == "core.setting.notify.taskRetry"
    )
    before = (await client.post("/api/setting/get")).json()["data"]["Notify"]
    assert before["IfSendTaskRetry"] is False

    async def eventual_success(worker):
        begin_attempt(worker, 1, phase="daily", limit=3)
        begin_attempt(worker, 2, phase="daily", limit=3)
        begin_attempt(worker, 2, phase="daily", limit=3)  # 同一轮重复汇报
        begin_attempt(worker, 1, phase="weekly", limit=1)
        await worker.user_info.set_state(status="完成")

    assert (await run_script(eventual_success)).status == "完成"
    assert sent == []
    await set_enabled(client, True)

    seen = []
    with observe_run(lambda _, event: seen.append(event.stage)):
        assert (await run_script(eventual_success)).status == "完成"
    assert "retry" in seen  # 加通知不替换同一运行已有的观察者。
    assert len(sent) == 1
    assert sent[0]["title"] == "任务重试"
    assert sent[0]["source"] == "mas"
    assert "Script · User" in sent[0]["message"]
    assert "第 2/3 次尝试" in sent[0]["message"]

    await set_enabled(client, False)
    assert (await run_script(eventual_success)).status == "完成"
    assert len(sent) == 1


@pytest.mark.asyncio
async def test_retries_are_per_account_and_never_a_terminal_failure_or_cancel_notification(
    notification,
):
    client, relay = notification
    sent = relay.sent
    await set_enabled(client, True)

    async def exhausted(worker):
        for attempt in (1, 2, 3):
            begin_attempt(worker, attempt)
        await worker.user_info.set_state(status="异常")

    async def no_retry(worker):
        begin_attempt(worker, 1, limit=1)
        await worker.user_info.set_state(status="异常")

    async def ready_then_cancel(worker):
        begin_attempt(worker, 1, limit=4)
        running.set()
        await asyncio.Event().wait()

    assert (await run_script(exhausted)).status == "异常"
    assert (await run_script(no_retry)).status == "异常"
    running = asyncio.Event()
    assert (
        await run_script(ready_then_cancel, wait_until_running=running)
    ).status == "已取消"
    assert len(sent) == 2
    assert sorted(
        line["message"].splitlines()[1].split("第 ")[1].split()[0] for line in sent
    ) == ["2", "3"]
    assert all(item["title"] == "任务重试" for item in sent)


@pytest.mark.asyncio
async def test_slow_failed_transport_does_not_change_or_delay_worker_result(
    notification,
):
    client, relay = notification
    await set_enabled(client, True)
    relay.status_code = 503
    relay.gate = asyncio.Event()

    async def succeeds_on_retry(worker):
        begin_attempt(worker, 1, limit=2)
        begin_attempt(worker, 2, limit=2)
        await worker.user_info.set_state(status="完成")

    try:
        user = await asyncio.wait_for(run_script(succeeds_on_retry, drain=False), 2)
        await asyncio.wait_for(relay.started.wait(), 2)
        assert user.status == "完成"
    finally:
        relay.gate.set()
    assert await Notify.tasks.drain_notifications(2)
    assert user.status == "完成"
    assert len(relay.sent) == 1
