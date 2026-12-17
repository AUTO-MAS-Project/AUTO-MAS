"""General 通知报告的过滤、账号分组与排版策略。"""

import json
from datetime import datetime
from types import SimpleNamespace as Namespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from app.core import Config, History, Notify, Publisher
from app.core.notify.channels.webhook.transport import Sender
from app.core.notify.rendering import AsyncNotificationRenderer
from app.core.notify.transport import Notification
from app.core.ws import protocol
from app.models.config import GeneralConfig, GeneralUserConfig, GlobalConfig, Webhook
from app.models.notification.channel import HttpDependencies
from app.models.task import LogRecord
from app.task.general import AutoProxy as general
from app.task.general.manager import GeneralManager
from app.task.history_core import TaskHistorySession
from app.utils import LOG_TYPE_ERROR, LOG_TYPE_NORMAL
from app.utils.common.log_box.results import LogEntry
from tests.config_support import activate_config
from tests.runtime_support import RuntimeStub as SimpleNamespace
from tests.runtime_support import create_runtime_tree


def build_user_result_text(users, has_uncompleted):
    # Exercise the real caller's filtering policy, not a test copy of that policy.
    manager = SimpleNamespace(script_info=SimpleNamespace(user_list=users))
    return GeneralManager._render_user_results(manager, has_uncompleted=has_uncompleted)


def user(entries, mode="汇总", **kwargs):
    return SimpleNamespace(
        name="账号 A",
        result="全部完成",
        status="完成",
        push_log=entries,
        push_log_mode=mode,
        **kwargs,
    )


@pytest.mark.parametrize("mode", ["逐条", "汇总", "未知存量值"])
def test_failure_type_is_independent_from_node_failure(mode):
    entries = [
        (LOG_TYPE_ERROR, "仅失败报告出现"),
        (LOG_TYPE_NORMAL, "❌ 失败: 未计入整体失败的节点"),
    ]
    rendered = build_user_result_text([user(entries, mode)], False)
    assert "仅失败报告出现" not in rendered
    assert "❌ 失败: 未计入整体失败的节点" in rendered
    assert "仅失败报告出现" in build_user_result_text([user(entries, mode)], True)


def test_off_keeps_summary_and_does_not_mutate_input():
    entries = [(LOG_TYPE_NORMAL, "✅ 成功: 邮件", 0.0)]
    assert build_user_result_text([user(entries, "关闭")], False) == "账号 A: 全部完成"
    assert entries == [(LOG_TYPE_NORMAL, "✅ 成功: 邮件", 0.0)]


def test_typed_and_legacy_entries_render_identically():
    entries = [(LOG_TYPE_NORMAL, "✅ 成功: 邮件", 0.0)]
    typed = [LogEntry.from_legacy(entry) for entry in entries]
    for mode in ("关闭", "逐条", "汇总"):
        assert build_user_result_text([user(typed, mode)], False) == (
            build_user_result_text([user(entries, mode)], False)
        )


def test_user_groups_keep_account_order():
    first = user([(LOG_TYPE_NORMAL, "✅ 成功: 邮件")])
    second = user([(LOG_TYPE_NORMAL, "❌ 失败: 刷本")])
    second.name, second.result, second.status = "账号 B", "未完成", "异常"
    report = build_user_result_text([first, second], True)
    assert report == (
        "账号 A: 全部完成\n✅ 成功: 邮件\n\n账号 B: 未完成\n❌ 失败: 刷本"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("completed", "notification"),
    [(True, "webhook"), (False, "webhook"), (True, "disabled"), (True, "no-target")],
)
async def test_general_final_task_localizes_stats_without_changing_delivery_policy(
    isolated_app_paths, monkeypatch, completed, notification
):
    (isolated_app_paths.config_path / "frontend_config.json").write_text(
        '{"language":"en-US"}', encoding="utf-8"
    )
    settings = await activate_config(
        GlobalConfig.build(Notify={"IfSendStatistic": False}, Replay={"Enabled": False})
    )
    monkeypatch.setattr(Config, "setting", settings)
    awaitable_send = AsyncMock(return_value=True)
    monkeypatch.setattr(Publisher, "send", awaitable_send)
    monkeypatch.setattr(History, "record", AsyncMock())
    monkeypatch.setattr(general.process, "kill_process", AsyncMock(return_value=True))

    user_id = uuid4()
    root, script, user = await create_runtime_tree(user_id=str(user_id))
    await script.set_current_index(0)
    start = datetime.now().astimezone()
    await user.add_log_record(
        start,
        LogRecord(
            status="Success!" if completed else "原始脚本失败原因",
            content=["测试脚本输出"],
        ),
    )
    config = await activate_config(GeneralConfig.build())
    account = await activate_config(
        GeneralUserConfig.build(
            Notify={"Enabled": notification != "disabled", "IfSendStatistic": True}
        )
    )
    if notification != "no-target":
        account.Notify_CustomWebhooks.add(
            Webhook,
            payload={
                "Info": {"Name": "统计", "Enabled": True},
                "Data": {
                    "Url": "https://example.test/report",
                    "Template": '{"title":"{title}","text":"{content}"}',
                },
            },
        )
        await account.Notify_CustomWebhooks.commit()

    sent = []

    def receive(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200)

    webhook = Sender(
        HttpDependencies(
            read_proxy=lambda: None,
            http_factory=lambda **_: httpx.AsyncClient(
                transport=httpx.MockTransport(receive)
            ),
            logger=general.logger,
        )
    )
    senders = {"webhook": webhook, "system": Namespace(push_plyer=AsyncMock())}
    transport = Notification(Namespace(sender=lambda key, **_: senders[key]))
    renderer = AsyncNotificationRenderer()
    monkeypatch.setitem(Notify.__dict__, "_transport", transport)
    monkeypatch.setitem(Notify.__dict__, "_renderer", renderer)

    proxy = general.AutoProxyTask(script, config, {user_id: account}, None)
    # 实际实例进入收尾；不启动子进程/日志监控。
    proxy.check_result = "Pass"
    proxy.run_book = completed
    proxy.user_start_time = start
    proxy.history = TaskHistorySession(root)
    proxy.script_exe_path = isolated_app_paths.work_path / "test.exe"
    proxy.general_process_manager = Namespace(kill=AsyncMock())
    proxy.general_log_monitor = Namespace(stop=AsyncMock())
    proxy.push_log_enabled = False
    proxy.push_log_buffer = []
    try:
        await proxy.final_task()
    finally:
        renderer.close()

    assert user.status == ("完成" if completed else "异常")
    assert account.Data.ProxyTimes == int(completed)
    task_errors = [
        call.kwargs["data"].message
        for call in awaitable_send.await_args_list
        if call.kwargs.get("type") == protocol.TASK_NOTICE
        and call.kwargs["data"].level == "error"
    ]
    assert task_errors == []
    if notification != "webhook":
        assert not sent
        return

    assert len(sent) == 1
    assert sent[0]["title"].endswith("Auto-run statistics for User")
    if completed:
        assert "|√|" in sent[0]["title"]
        assert "General script result: All auto-run tasks completed" in sent[0]["text"]
    else:
        assert "|X|" in sent[0]["title"]
        assert "原始脚本失败原因" in sent[0]["text"]
        assert "All auto-run tasks completed" not in sent[0]["text"]
