"""三个 MaaFW 专项在分身中按账号租约投递个人通知，最后只汇总全局通知。"""

import importlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

import app.core as core
from app.core.notify.manager import NotificationManager
from app.models.config import GlobalConfig
from app.models.notification.channel import DispatchResult
from app.models.task import TaskItem, TaskScriptItem, TaskUserItem
from app.task.runtime.clients import Accounts, Notifications
from app.task.runtime.host import RemoteL3Runner


@pytest.mark.asyncio
@pytest.mark.parametrize("package", ["maafw_adapter", "m9a_adapter", "mss_adapter"])
@pytest.mark.parametrize("signal", ["server_maintenance", "client_update_required"])
async def test_signal_notifications_in_account_scope(
    isolated_app_paths, monkeypatch, package, signal, tmp_path
):
    import auto_mas_core.notify as sdk
    from maafw_interface.host.services import Reply
    from maafw_interface.runner.models import (
        SERVER_MAINTENANCE,
        SIGNAL_SCREENSHOT_KINDS,
        MaaFWRunResult,
    )

    decl = importlib.import_module(package).PLUGIN.decl
    account_module = importlib.import_module(package + ".account_run")
    entry = decl.script_type.build(uid=uuid4())
    await entry.activate()
    names = ["账号甲", "账号乙", "未订阅"]
    for name in names:
        entry.users.add(
            decl.user_type,
            payload={
                "info": {"name": name, "enabled": True, "remained_day": 1},
                "Notify": {"Enabled": True, "IfSendStatistic": name != names[-1]},
                "game": {"game_id": "-"},
            },
        )
    await entry.users.commit()
    task = TaskItem.build()
    await task.activate()
    uid = task.scripts.add(
        TaskScriptItem, payload={"info": {"script_id": str(entry.uid), "name": package}}
    )
    await task.scripts.commit()
    node = task.scripts[uid]
    await node.set_users(
        [
            TaskUserItem(user_id=str(u.uid), name=u.info.name)
            for u in entry.users.values()
        ]
    )
    runner = RemoteL3Runner(node, entry)
    child = decl.script_type.build(uid=entry.uid)
    await child.activate()
    setting = GlobalConfig.build(payload={"Notify": {"SendTaskResultTime": "仅失败时"}})
    await setting.activate()
    monkeypatch.setattr(core.Config, "setting", setting)
    host = NotificationManager()
    monkeypatch.setattr(core, "Notify", host)
    monkeypatch.setattr(host, "user_target", lambda u: u.info.name)
    monkeypatch.setattr(host, "global_target", Mock(return_value="全局"))
    deliveries = []

    async def deliver(payload, targets, *, task_info):
        locked = [u.info.name for u in entry.users.values() if u.is_locked]
        mounted = [u.info.name for u in child.users.values()]
        deliveries.append((targets, locked, mounted, payload))
        return DispatchResult(queued=True)

    monkeypatch.setattr(host, "dispatch_task_notification", deliver)

    from functools import partial

    from anyio.from_thread import start_blocking_portal

    class Loopback:
        async def call(self, method, **data):
            return await runner.dispatch(method, data)

    bridge = Loopback()
    monkeypatch.setattr(sdk, "Notify", Notifications(bridge))
    manager = decl.expander_class(node, child)
    accounts = Accounts(bridge, decl.user_type, script_entry=child)
    manager._check = AsyncMock(return_value="Pass")
    if package == "m9a_adapter":
        services = importlib.import_module(package + ".services")
        client = SimpleNamespace(
            call=AsyncMock(return_value=Reply(ok=True, data={"updating": False}))
        )
        monkeypatch.setattr(services, "client", lambda _: client)
    manager.before_run = AsyncMock()
    manager._runtime = SimpleNamespace(root=tmp_path, pool_id="test")
    manager.archive_user = Mock()
    manager._post_run_view_maintenance = AsyncMock()
    manager._push_proxy_report = AsyncMock()
    monkeypatch.setattr(account_module, "save_history", AsyncMock())

    # 模拟项目返回真实格式的信号结果，保留账号结算、截图冻结和宿主通知转发。
    plan = SimpleNamespace(resourceName="资源", tasks=[1], controllerType="Win32")
    state = (None, plan, plan, None)

    async def run_account(worker):
        worker.run_plan = None
        file = (
            Path(worker._history_temp.name)
            / f"{SIGNAL_SCREENSHOT_KINDS[signal]}-120000-task.png"
        )
        file.write_bytes(worker.user_info.name.encode())
        await worker._finish_on_signal(
            1,
            MaaFWRunResult(
                success=False,
                projectName="测试",
                controllerName="Win32",
                resourceName="资源",
                signal=signal,
                failedTask="任务",
                failureScreenshots=[{"task": "任务", "path": str(file)}],
            ),
        )

    build = manager.build_worker

    def build_worker(user, config, *, device):
        worker = build(user, config, device=device)
        worker._try_enter_project_path = AsyncMock(return_value=None)
        if package == "mss_adapter":
            worker._load_run_state = AsyncMock(return_value=state)
        else:
            worker._load_run_state_for_check = Mock(return_value=state)
        worker._describe_runtime_architecture_mismatch = Mock(return_value=None)
        worker.run_account = lambda: run_account(worker)
        worker._shutdown_runner = AsyncMock()
        worker._release_project_path = AsyncMock()
        worker._push_user_statistics = AsyncMock()
        return worker

    manager.build_worker = build_worker
    from app.task.runtime.services import bind_account_leases

    with start_blocking_portal() as portal:
        bridge.call_sync = lambda method, data: portal.call(
            partial(bridge.call, method, **data)
        )
        with bind_account_leases(accounts):
            await manager.run()
    assert manager.error is None
    assert not child.users and not runner._held
    assert [(t, locked, mounted) for t, locked, mounted, _ in deliveries] == [
        ([names[0]], [names[0]], [names[0]]),
        ([names[1]], [names[1]], [names[1]]),
        (["全局"], [], []),
    ]
    for index, (_, _, _, payload) in enumerate(deliveries[:2]):
        for name in names:
            assert (name in payload.text) == (name == names[index])
        skipped = index == 1 and signal == SERVER_MAINTENANCE
        assert [image.data for image in payload.images] == (
            [] if skipped else [names[index].encode()]
        )
    summary = deliveries[-1][-1]
    assert all(name in summary.text for name in names)
    assert [image.data for image in summary.images] == [names[0].encode()]
    assert node.status == ("跳过" if signal == SERVER_MAINTENANCE else "异常")
