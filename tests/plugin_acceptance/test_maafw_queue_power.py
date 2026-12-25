"""MaaFW 自行派发时的宿主队列电源结算回归。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.core import Plugin
from app.models.config import PluginRecord, QueueConfig, QueueItem
from app.models.task import TaskMode, TaskTriggerReason
from app.plugin.base.script import ScriptTypeDecl
from app.utils.contracts.power import PowerSignal
from tests.support.scheduler import scheduler as scheduler


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario",
    [
        "deleted",
        "expired",
        "device_failed",
        "failed",
        "host_device_expired",
        "host_device_valid",
        "host_device_check_failed",
    ],
)
async def test_maafw_queue_power_after_embedded_manager_filters_accounts(
    scheduler, tmp_path, isolated_app_paths, monkeypatch, scenario
):
    from maafw_adapter import manager as maafw
    from maafw_adapter.account_run import MaaFWPluginAutoProxyTask
    from maafw_adapter.config import MaaFWConfig, MaaFWUserConfig
    from maafw_adapter.expander import MaaFWExpander

    manager, scripts, queues, _ = scheduler
    scripts.add_type(MaaFWConfig)
    await scripts.commit()
    sid = scripts.add(MaaFWConfig)
    await scripts.commit()
    users = scripts[sid].users
    selected = users.add(MaaFWUserConfig, payload={"info": {"name": "指定账号"}})
    users.add(MaaFWUserConfig, payload={"info": {"name": "未指定账号"}})
    await users.commit()

    declaration = ScriptTypeDecl(
        script_type=MaaFWConfig,
        user_type=MaaFWUserConfig,
        expander_class=MaaFWExpander,
    )
    record = PluginRecord.build(
        info={"plugin_name": "maafw_adapter", "state": "enabled"}
    )
    monkeypatch.setattr(Plugin, "script_types", {record.uid: declaration})
    monkeypatch.setattr(Plugin, "list_plugins", lambda: [record])
    monkeypatch.setattr(manager, "plugin_expander", Plugin.resolve_script_expander)

    # 保留 L2 订阅、L3 筛号和 L4 异常结算，仅隔离项目、游戏和通知。
    embedded_manager = maafw.MaaFWEmbeddedManager
    monkeypatch.setattr(embedded_manager, "_check", AsyncMock(return_value="Pass"))

    async def prepare_project(expander):
        expander._runtime = SimpleNamespace(root=tmp_path, pool_id="test")

    monkeypatch.setattr(embedded_manager, "before_run", prepare_project)
    monkeypatch.setattr(embedded_manager, "archive_user", lambda *args: None)
    monkeypatch.setattr(embedded_manager, "_post_run_view_maintenance", AsyncMock())
    monkeypatch.setattr(embedded_manager, "_push_proxy_report", AsyncMock())
    if scenario == "device_failed":
        select_device = AsyncMock(side_effect=RuntimeError("MaaFW 设备准备失败"))
        monkeypatch.setattr(
            "app.task.user_expander.acquire_configured_device", select_device
        )
    if scenario.startswith("host_device_"):
        subscribe_device = AsyncMock(side_effect=RuntimeError("模拟器已被占用"))
        monkeypatch.setattr(
            "app.task.script_expander.acquire_configured_device", subscribe_device
        )
    if scenario == "host_device_check_failed":

        def fail_admission(self, entry):
            raise RuntimeError("账号状态读取失败")

        monkeypatch.setattr(MaaFWExpander, "can_run_user", fail_admission)
    if scenario == "failed":
        monkeypatch.setattr(
            MaaFWPluginAutoProxyTask, "check_account", AsyncMock(return_value="Pass")
        )
        monkeypatch.setattr(MaaFWPluginAutoProxyTask, "_mark_run_started", AsyncMock())
        monkeypatch.setattr(
            MaaFWPluginAutoProxyTask,
            "run_account",
            AsyncMock(side_effect=RuntimeError("MaaFW 账号运行失败")),
        )
        monkeypatch.setattr(MaaFWPluginAutoProxyTask, "_finalize_user", AsyncMock())
        monkeypatch.setattr(MaaFWPluginAutoProxyTask, "_save_user_history", AsyncMock())
        monkeypatch.setattr(
            MaaFWPluginAutoProxyTask, "_release_project_path", AsyncMock()
        )

    pre_script = tmp_path / "before.py"
    pre_script.touch()
    qid = queues.add(
        QueueConfig,
        payload={
            "Info": {
                "AfterAccomplish": PowerSignal.SHUTDOWN,
                "IfScriptBeforeTask": True,
                "ScriptBeforeTask": pre_script,
            }
        },
    )
    await queues.commit()
    items = queues[qid].QueueItem
    items.add(QueueItem, payload={"Info": {"ScriptId": sid, "UserIds": [selected]}})
    await items.commit()

    async def run_pre_script(path, label):
        assert path == pre_script
        if scenario == "deleted":
            users.remove(selected)
            await users.commit()
            assert selected not in users
        elif scenario in {"expired", "host_device_expired"}:
            users[selected].info.remained_day = 0
            await users[selected].commit()

    monkeypatch.setattr("app.task.script_expander.execute_script_task", run_pre_script)
    with patch("app.core.Power.set_signal", AsyncMock()) as set_signal:
        task_id = await manager.start(
            TaskMode.AUTO_PROXY, {0: {"uid": str(qid)}}, trigger=TaskTriggerReason.TIMED
        )
        run = manager.task_handler[task_id]
        await asyncio.wait_for(run.accomplish.wait(), 4)

    (script_run,) = run.task_info.script_list
    (user_run,) = script_run.user_list
    assert user_run.user_id == str(selected)
    assert user_run.status == ("跳过" if scenario == "expired" else "异常")
    if scenario.startswith("host_device_"):
        subscribe_device.assert_awaited_once()
        assert "模拟器已被占用" in script_run.log
        if scenario in {"host_device_expired", "host_device_check_failed"}:
            set_signal.assert_not_awaited()
        else:
            set_signal.assert_awaited_once_with(
                PowerSignal.SHUTDOWN, overwrite=False, delay=60
            )
    elif scenario == "failed":
        assert any(
            "MaaFW 账号运行失败" in record.status
            for _, record in user_run.iter_history_logs()
        )
        set_signal.assert_awaited_once_with(
            PowerSignal.SHUTDOWN, overwrite=False, delay=60
        )
    elif scenario == "device_failed":
        select_device.assert_awaited_once()
        assert select_device.await_args.args[0].uid == selected
        set_signal.assert_awaited_once_with(
            PowerSignal.SHUTDOWN, overwrite=False, delay=60
        )
    else:
        assert script_run.status == ("跳过" if scenario == "expired" else "异常")
        assert script_run._plugin_has_admitted_user is False
        set_signal.assert_not_awaited()
