"""MaaFW 0.3.5 自行派发时的宿主队列电源结算回归。"""

import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.core import Plugin
from app.models.config import PluginRecord, QueueConfig, QueueItem
from app.models.task import LogRecord, TaskMode, TaskTriggerReason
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
    ],
)
async def test_maafw_queue_power_after_embedded_manager_filters_accounts(
    scheduler, tmp_path, isolated_app_paths, monkeypatch, scenario
):
    from maafw_adapter import manager as maafw
    from maafw_adapter.config import MaaFWConfig, MaaFWUserConfig
    from maafw_adapter.expander import MaaFWExpander

    manager, scripts, queues, _ = scheduler
    scripts.add_type(MaaFWConfig)
    await scripts.commit()
    sid = scripts.add(MaaFWConfig)
    await scripts.commit()
    users = scripts[sid].users
    selected = users.add(MaaFWUserConfig, payload={"Info": {"Name": "指定账号"}})
    users.add(MaaFWUserConfig, payload={"Info": {"Name": "未指定账号"}})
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

    # 替换外部运行边界，保留实际管理器的筛号及收尾。
    async def open_project(client, request, *, inside, after, on_event):
        opened = SimpleNamespace(
            kind="opened",
            record_update=None,
            env_confirm_needed=False,
            lease={"view_path": str(tmp_path)},
        )
        problem = await inside(SimpleNamespace(stopping=False), opened)
        return problem or await after()

    async def call_service(op, request=None):
        reply = {"auto_update_mode": "Off", "root": str(tmp_path), "pool_id": "test"}
        return maafw.Reply(ok=True, data=reply)

    async def inline_to_thread(function, *args):
        return function(*args)

    class FailedAccount:
        def __init__(self, user):
            self.user = user

        async def main_task(self):
            raise RuntimeError("MaaFW 账号运行失败")

        async def on_crash(self, error):
            await self.user.add_log_record(
                datetime.now().astimezone(), LogRecord(content=[str(error)])
            )
            await self.user.set_state(status="异常")

        async def _run_final_task(self):
            pass

    embedded_manager = maafw.MaaFWEmbeddedManager

    async def fail_device_selection(manager, config):
        assert manager.runnable_user_uids == [selected]
        raise RuntimeError("MaaFW 设备准备失败")

    if scenario == "device_failed":
        select_device = AsyncMock(side_effect=fail_device_selection)
        monkeypatch.setattr(
            embedded_manager,
            "_resolve_emulator_manager",
            lambda self, config: select_device(self, config),
        )
    if scenario in {"host_device_expired", "host_device_valid"}:
        subscribe_device = AsyncMock(side_effect=RuntimeError("模拟器已被占用"))
        monkeypatch.setattr(
            "app.task.script_expander.acquire_configured_device", subscribe_device
        )
    monkeypatch.setattr(maafw, "open_project", open_project)
    monkeypatch.setattr(maafw, "describe_unsupported_host", lambda: None)
    monkeypatch.setattr(
        maafw,
        "asyncio",
        SimpleNamespace(
            to_thread=inline_to_thread, CancelledError=asyncio.CancelledError
        ),
    )
    monkeypatch.setattr(maafw, "_fill_default_snapshots", AsyncMock())
    monkeypatch.setattr(maafw.config_manager, "flush", AsyncMock())
    monkeypatch.setattr(
        maafw, "service_client", lambda label: SimpleNamespace(call=call_service)
    )
    monkeypatch.setattr(maafw, "archive_native_backup", lambda *args: None)
    monkeypatch.setattr(
        maafw, "archive_mas_runtime_backup", lambda *args, **kwargs: None
    )
    monkeypatch.setattr(embedded_manager, "_record_project_run", AsyncMock())
    monkeypatch.setattr(embedded_manager, "_post_run_view_maintenance", AsyncMock())
    monkeypatch.setattr(embedded_manager, "_push_proxy_report", AsyncMock())
    monkeypatch.setattr(
        embedded_manager,
        "_build_inner_task",
        lambda self, route: FailedAccount(self.script_info.user_list[0]),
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
            users[selected].Info.RemainedDay = 0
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
    assert user_run.status == "异常"
    if scenario in {"host_device_expired", "host_device_valid"}:
        subscribe_device.assert_awaited_once()
        assert "模拟器已被占用" in script_run.log
        if scenario == "host_device_expired":
            set_signal.assert_not_awaited()
        else:
            set_signal.assert_awaited_once_with(
                PowerSignal.SHUTDOWN, overwrite=False, delay=60
            )
    elif scenario == "failed":
        assert any(
            "MaaFW 账号运行失败" in record.content
            for _, record in user_run.iter_history_logs()
        )
        set_signal.assert_awaited_once_with(
            PowerSignal.SHUTDOWN, overwrite=False, delay=60
        )
    elif scenario == "device_failed":
        select_device.assert_awaited_once()
        set_signal.assert_awaited_once_with(
            PowerSignal.SHUTDOWN, overwrite=False, delay=60
        )
    else:
        assert "没有可运行的账号" in script_run.log
        set_signal.assert_not_awaited()
