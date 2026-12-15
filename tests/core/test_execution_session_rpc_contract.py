"""在相同宿主实现上验证主桌面与分身的公开通知契约。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

import app.core as core
from app.core.notify.manager import NotificationManager
from app.execution_session.remote_runner import RemoteL3Runner
from app.execution_session.rpc_bridge import Notifications
from app.models.config import UserEntry
from app.models.notification import LocalNotice, NotifyPayload
from app.models.notification.channel import DispatchResult, NotifyTarget
from app.models.notification.report import TaskResultReport


@pytest.mark.asyncio
@pytest.mark.parametrize("remote", [False, True], ids=["desktop", "child"])
@pytest.mark.parametrize(
    "method",
    ["send_global", "send_user", "send_statistics", "push_proxy_result", "send_notice"],
)
async def test_public_notification_calls(remote, method, monkeypatch):
    task = object()
    user = UserEntry.build()
    runner = RemoteL3Runner(
        SimpleNamespace(uid=uuid4(), task_info=task), SimpleNamespace(_lock_x=None)
    )
    runner._held["user"] = (user, object())

    class Local:
        async def call(self, name, **data):
            return await runner.dispatch(name, data)

    host = NotificationManager()
    target = NotifyTarget()
    expected = DispatchResult(attempted=1, succeeded=("target",), succeeded_ids=("id",))
    delivery = AsyncMock(return_value=expected)
    proxy_delivery = AsyncMock(return_value=expected)
    notice_delivery = AsyncMock()
    monkeypatch.setattr(core, "Notify", host)
    monkeypatch.setattr(host, "dispatch", delivery)
    monkeypatch.setattr(host, "global_target", Mock(return_value=target))
    monkeypatch.setattr(host, "user_target", Mock(return_value=target))
    monkeypatch.setattr(host, "statistic_targets", Mock(return_value=[target]))
    monkeypatch.setattr(
        host, "_transport", SimpleNamespace(send_notice=notice_delivery)
    )
    monkeypatch.setattr(
        host,
        "prepare_task_report",
        Mock(
            return_value=SimpleNamespace(
                should_send=lambda **_: True, dispatch=proxy_delivery
            )
        ),
    )
    notify = Notifications(Local(), True) if remote else host
    payload = NotifyPayload(title="title", text="body")
    retry = {"attempts": 2, "retry_delay": 0.25}
    if method == "send_global":
        assert (
            await notify.send_global(
                payload,
                include_system=True,
                empty_policy="warn",
                system_timeout_seconds=7,
                **retry,
            )
            == expected
        )
        host.global_target.assert_called_once_with(
            include_system=True, empty_policy="warn", system_timeout_seconds=7
        )
    elif method == "send_user":
        assert await notify.send_user(payload, user, **retry) == expected
        host.user_target.assert_called_once_with(user)
    elif method == "send_statistics":
        assert (
            await notify.send_statistics(
                payload, user, global_empty_policy="warn", compact_summary=True, **retry
            )
            == expected
        )
        host.statistic_targets.assert_called_once_with(
            user, global_empty_policy="warn", compact_summary=True
        )
    elif method == "push_proxy_result":
        assert (
            await notify.push_proxy_result(
                title="title",
                report=TaskResultReport("10:00", "10:01", 1, 0, "ok"),
                task_info=task,
                include_system=False,
            )
            == expected
        )
        host.prepare_task_report.assert_called_once_with(task)
        host.global_target.assert_called_once_with(
            include_system=False, system_timeout_seconds=10
        )
        assert proxy_delivery.await_args.args[0].title == "title"
        return
    else:
        notice = LocalNotice("title", "body", "ticker", 5)
        assert await notify.send_notice(notice) is None
        notice_delivery.assert_awaited_once_with(notice)
        return

    delivery.assert_awaited_once()
    delivered_payload, targets = delivery.await_args.args
    assert (delivered_payload.title, delivered_payload.text) == ("title", "body")
    assert targets == [target]
    assert delivery.await_args.kwargs == retry
