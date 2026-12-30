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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mail_enabled,webhook_enabled", [(False, False), (True, False), (True, True)]
)
async def test_retry_notification_reports_preparation_failure(
    notification, monkeypatch, mail_enabled, webhook_enabled
):
    from dataclasses import replace
    from unittest.mock import AsyncMock

    from app.core import Config, Publisher
    from app.core.notify.localization import read_notification_text
    from app.core.ws import protocol
    from tests.support.retry_notifications import WEBHOOK_BODY

    client, relay = notification
    await set_enabled(client, True)
    response = await client.post(
        "/api/setting/update", json={"data": {"Notify": {"IfSendMail": mail_enabled}}}
    )
    assert response.json()["code"] == 200
    uid = str(next(iter(Config.setting.Notify_CustomWebhooks.keys())))
    response = await client.post(
        "/api/setting/webhook/update",
        json={
            "webhookId": uid,
            "data": {
                **WEBHOOK_BODY,
                "Info": {**WEBHOOK_BODY["Info"], "Enabled": webhook_enabled},
            },
        },
    )
    assert response.json()["code"] == 200

    def unavailable(*args, **kwargs):
        raise RuntimeError("synthetic preparation failure")

    monkeypatch.setitem(
        Notify.__dict__,
        "_channels",
        tuple(
            replace(channel, target_builder=unavailable)
            if channel.key == "mail"
            else channel
            for channel in Notify._channels
        ),
    )
    publish = AsyncMock(return_value=True)
    monkeypatch.setattr(Publisher, "send", publish)

    target = Notify.global_target(include_system=True, empty_policy="skip")
    assert len(target.channels) == int(webhook_enabled)
    assert bool(target.preparation_failures) == mail_enabled

    async def succeeds_on_retry(worker):
        begin_attempt(worker, 1, limit=2)
        begin_attempt(worker, 2, limit=2)
        await worker.user_info.set_state(status="完成")

    assert (await run_script(succeeds_on_retry)).status == "完成"
    assert len(relay.sent) == int(webhook_enabled)
    notices = [
        call.kwargs["data"]
        for call in publish.await_args_list
        if call.kwargs.get("type") == protocol.SYSTEM_NOTICE
    ]
    if mail_enabled:
        assert len(notices) == 1
        text = read_notification_text()
        assert notices[0].title == (
            text.notice_partial if webhook_enabled else text.notice_failed
        )
        assert any("mail" in line for line in notices[0].lines)
    else:
        assert not notices
