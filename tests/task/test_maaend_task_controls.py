"""协议空间与基质独立控制，以及送货失败对后续任务的阻断。"""

import asyncio
import importlib
import json
import uuid
from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio

from app.config import ConfigCollection, config_manager
from app.core import Config
from app.models.config import MaaEndConfig, MaaEndPlanConfig, MaaEndUserConfig
from app.models.config.setting import GlobalConfig
from app.models.task import TaskItem, TaskMode, TaskScriptItem, TaskUserItem
from app.task.MaaEnd.AutoProxy import AutoProxyTask
from app.task.MaaEnd.tools.backup_archive import group_overlay
from app.utils import MAAEND_TASKS
from tests.config_support import activate_config


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "strategy,kind,enabled,expected",
    [
        ("Inventory", "Essence", True, (True, False)),
        ("MAS", "Essence", True, (False, True)),
        ("MAS", "OperatorProgression", True, (True, False)),
        ("Native", "Essence", True, (True, True)),
        ("Inventory", "Essence", False, (False, False)),
    ],
)
async def test_old_switch_migrates_without_enabling_extra_tasks(
    strategy, kind, enabled, expected
):
    users = ConfigCollection.build([MaaEndUserConfig])
    await users.activate()
    uid = users.add(
        MaaEndUserConfig,
        payload={
            "Info": {"SanityStrategy": strategy},
            "Task": {
                "IfSanity": enabled,
                "SanityTaskType": kind,
                "DailyOnceTasks": '["Sanity"]',
            },
            "Data": {"PeriodTaskRecords": '{"daily":{"Sanity":"2026-11-16"}}'},
        },
    )
    await users.commit()
    user = users[uid]
    assert (user.Task.IfProtocolSpace, user.Task.IfAutoEssence) == expected
    assert json.loads(user.Task.DailyOnceTasks) == ["ProtocolSpace", "AutoEssence"]
    assert json.loads(user.Data.PeriodTaskRecords)["daily"] == {
        "ProtocolSpace": "2026-11-16",
        "AutoEssence": "2026-11-16",
    }
    restored = group_overlay(
        {"SanityStrategy": strategy, "IfSanity": enabled, "SanityTaskType": kind}
    )
    assert (
        restored["Task"]["IfProtocolSpace"],
        restored["Task"]["IfAutoEssence"],
    ) == expected


@pytest_asyncio.fixture
async def proxy_fixture(monkeypatch, isolated_app_paths):
    module = importlib.import_module("app.task.MaaEnd.AutoProxy")
    app_root = isolated_app_paths.work_path / "app"
    app_root.mkdir()
    monkeypatch.chdir(app_root)
    root = isolated_app_paths.work_path / "maaend"
    root.mkdir()
    (root / "resource").mkdir()
    names = [
        "SeizeDeliveryJobs",
        "AutoEssence",
        "ProtocolSpace",
        "CloseGamePC",
        "AccountSwitch",
    ]
    (root / "interface.json").write_text(
        json.dumps(
            {
                "interface_version": 2,
                "name": "MaaEnd",
                "languages": {"zh_cn": "zh.json"},
                "controller": [{"name": "Win32-Front", "type": "Win32", "win32": {}}],
                "resource": [{"name": "Default", "path": ["resource"]}],
                "import": ["ProtocolSpace.json"],
            }
        )
    )
    (root / "zh.json").write_text(
        json.dumps(
            {"task.SceneManager.focus.color_match_failed_prefix": "颜色识别失败"}
        )
    )
    options = {
        "ProtocolSpaceMode": {
            "type": "select",
            "cases": [{"name": "TargetInventory"}, {"name": "ByCount"}],
        },
        "SupplyPlanLimits": {
            "type": "input",
            "inputs": [
                {"name": "test_material", "label": "测试材料", "verify": "[0-9]+"}
            ],
        },
        "ProtocolSpaceObtainModeClaim": {
            "type": "select",
            "cases": [{"name": "ObtainScaling2"}],
        },
        "ProtocolSpaceUseSpMedication": {
            "type": "select",
            "cases": [{"name": "UseMedication"}, {"name": "EndTask"}],
        },
    }
    (root / "ProtocolSpace.json").write_text(
        json.dumps(
            {
                "task": [
                    {
                        "name": name,
                        "label": name,
                        "entry": name,
                        "option": list(options) if name == "ProtocolSpace" else [],
                    }
                    for name in names
                ],
                "option": options,
            }
        )
    )
    config = await activate_config(
        MaaEndConfig(
            Info={"Path": root},
            Game={"LaunchMode": "MaaEnd", "CloseOnFinish": False},
            Run={"RunTimesLimit": 2, "IfSaveLogBundle": False},
        )
    )
    users = ConfigCollection.build([MaaEndUserConfig])
    await users.activate()
    uid = users.add(
        MaaEndUserConfig,
        payload={
            "Info": {"SanityStrategy": "Inventory"},
            "Task": {
                **{f"If{name}": False for name in MAAEND_TASKS},
                "IfSanity": True,
                "IfSeizeDeliveryJobs": True,
                "IfProtocolSpace": True,
                "IfAutoEssence": True,
                "IfAutoCollect": False,
                "AutoEssenceSpecifiedLocation": "test_location",
                "SupplyPlanLimits": '{"test_material":"10"}',
                "DailyOnceTasks": '["ProtocolSpace", "AutoEssence"]',
            },
        },
    )
    await users.commit()
    info = TaskItem(info={"mode": TaskMode.AUTO_PROXY})
    await info.activate()
    script_uid = info.scripts.add(
        TaskScriptItem,
        payload={
            "info": {"script_id": str(uuid.uuid4()), "name": "test", "status": "运行"}
        },
    )
    await info.scripts.commit()
    script = info.scripts[script_uid]
    script.users.add(
        TaskUserItem,
        payload={"info": {"user_id": str(uid), "name": "test", "status": "等待"}},
    )
    await script.users.commit()
    await script.set_current_index(0)
    await info.set_current_index(0)
    proxy = AutoProxyTask(
        script, config, users, None, capture_adb=AsyncMock(), capture_win32=AsyncMock()
    )
    from app.task.history_core import TaskHistorySession

    proxy.history = TaskHistorySession(info)
    source = app_root / "data" / script.script_id / "Default" / "ConfigFile"
    source.mkdir(parents=True)
    (source / "mxu-MaaEnd.json").write_text(
        json.dumps(
            {
                "instances": [
                    {
                        "id": "automas",
                        "name": "AUTO-MAS",
                        "tasks": [
                            {
                                "id": name,
                                "taskName": name,
                                "enabled": True,
                                "optionValues": {},
                            }
                            for name in names
                        ],
                    }
                ],
                "settings": {"language": "zh-CN"},
            }
        )
    )
    proxy.maaend_config_file = source / "mxu-MaaEnd.json"
    attempts = []

    async def launch(*args, **kwargs):
        running = json.loads((root / "config/mxu-MaaEnd.json").read_text())
        attempts.append(
            (
                proxy.mode,
                deepcopy(
                    [
                        task
                        for task in running["instances"][0]["tasks"]
                        if task["enabled"]
                    ]
                ),
            )
        )

    process = SimpleNamespace(open_process=launch, kill=AsyncMock())
    monkeypatch.setattr(module, "ProcessManager", lambda: process)
    monkeypatch.setattr(module.process, "kill_process", AsyncMock())
    monkeypatch.setattr(module.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(module.Notify, "send_notice", AsyncMock())
    monkeypatch.setattr(proxy, "check", AsyncMock(return_value="Pass"))
    for name in [
        "_start_game",
        "_take_failure_shot",
        "_archive_failure_logs",
        "_update_after_first_stage",
        "kill_managed_process",
    ]:
        monkeypatch.setattr(proxy, name, AsyncMock())
    return proxy, attempts


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scope", ["global", "disabled", "matrix_only", "global_matrix", "pulls"]
)
async def test_ordinary_run_sends_statistics_to_subscribed_serverchan(
    proxy_fixture, monkeypatch, scope
):
    proxy, _ = proxy_fixture
    setting = await activate_config(
        GlobalConfig.build(
            Notify={
                "IfSendStatistic": scope in ("global", "global_matrix"),
                "IfServerChan": True,
                "ServerChanKey": "global-test-key",
                "SendTaskResultTime": "不推送",
            }
        )
    )
    monkeypatch.setattr(Config, "setting", setting)
    user = proxy.cur_user_config
    user.Notify.Enabled = True
    user.Notify.IfSendStatistic = scope in ("matrix_only", "global_matrix", "pulls")
    user.Notify.IfServerChan = True
    user.Notify.ServerChanKey = "user-test-key"
    user.Notify.IfSendInventory = False
    user.Task.IfProtocolSpace = False
    user.Task.IfAutoEssence = False
    await user.commit()
    lines = ["任务开始: SeizeDeliveryJobs\n"]
    if scope in ("matrix_only", "global_matrix", "pulls"):
        lines.extend(
            [
                "OCR到技能: 测试技能\n",
                "匹配到武器: 测试武器\n",
                "筛选完成！确认锁定物品: 1\n",
            ]
        )
    if scope == "pulls":
        lines.extend(
            [
                "资源折算: 10 抽\n",
                "可留到下版本的券: 2 抽\n",
                "下版本商店: 1 抽\n",
                "下版本签到: 3 抽\n",
                "当前池可用: 12 抽\n",
                "下版本池子总计: 16 抽\n",
            ]
        )
    lines.append("任务完成: SeizeDeliveryJobs\n")
    sent = []

    async def post(_client, url, *, json, headers):
        sent.append((url, json))
        return httpx.Response(200, json={"code": 0})

    async def finish_delivery(offsets):
        await proxy.check_log(
            lines,
            datetime.now().astimezone(),
            if_stream_end=True,
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    monkeypatch.setattr(proxy, "_wait_maaend_stage", finish_delivery)
    await proxy.execution.run()

    assert proxy.cur_user_item.status == "完成"
    expected = []
    if scope in ("global", "global_matrix", "pulls"):
        expected.append("https://sctapi.ftqq.com/global-test-key.send")
    if scope == "pulls":
        expected.append("https://sctapi.ftqq.com/user-test-key.send")
    assert sorted(url for url, _ in sent) == expected
    for _, payload in sent:
        assert payload["title"].endswith("的自动代理统计报告")
        assert "代理任务全部完成" in payload["desp"]
        assert ("抽数统计" in payload["desp"]) == (scope == "pulls")
        assert ("测试武器" in payload["desp"]) == (scope == "global_matrix")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario",
    [
        "delivery_failure",
        "both",
        "stock_completed",
        "essence_off",
        "native",
        "essence_retry",
    ],
)
async def test_native_tasks_run_independently_in_one_queue(
    proxy_fixture, monkeypatch, scenario
):
    proxy, attempts = proxy_fixture
    user = proxy.cur_user_config
    if scenario == "stock_completed":
        user.Data.PeriodTaskRecords = json.dumps(
            {"daily": {"ProtocolSpace": proxy.curdate}}
        )
        await user.commit()
    if scenario == "essence_off":
        user.Task.IfAutoEssence = False
        await user.commit()

    if scenario == "native":
        user.Info.SanityStrategy = "Native"
        user.Info.AutoEssenceMode = "Native"
        await user.commit()
        path = proxy.maaend_config_file
        original = json.loads(path.read_text())
        for task in original["instances"][0]["tasks"]:
            task["optionValues"] = {"preserved": {"type": "switch", "value": True}}
        path.write_text(json.dumps(original))

    async def upstream_result(offsets):
        lines = []
        for task in attempts[-1][1]:
            name = task["taskName"]
            failure = (scenario == "delivery_failure" and proxy.mode == "Delivery") or (
                scenario == "essence_retry"
                and proxy.mode == "Routine"
                and len(attempts) == 2
                and name == "AutoEssence"
            )
            result = "失败" if failure else "完成"
            lines.extend([f"任务开始: {name}\n", f"任务{result}: {name}\n"])
        await proxy.check_log(lines, datetime.now().astimezone(), if_stream_end=True)

    monkeypatch.setattr(proxy, "_wait_maaend_stage", upstream_result)
    await proxy.execution.run()
    assert proxy.cur_user_item.status == (
        "异常" if scenario == "delivery_failure" else "完成"
    )
    if scenario == "delivery_failure":
        assert [mode for mode, _ in attempts] == ["Delivery", "Delivery"]
    else:
        assert [mode for mode, _ in attempts] == (
            ["Delivery", "Routine", "Routine"]
            if scenario == "essence_retry"
            else ["Delivery", "Routine"]
        )
        expected = {
            "both": ["ProtocolSpace", "AutoEssence"],
            "stock_completed": ["AutoEssence"],
            "essence_off": ["ProtocolSpace"],
            "native": ["ProtocolSpace", "AutoEssence"],
            "essence_retry": ["ProtocolSpace", "AutoEssence"],
        }[scenario]
        tasks = attempts[1][1]
        assert [task["taskName"] for task in tasks] == expected
        if scenario == "native":
            assert all(
                task["optionValues"] == {"preserved": {"type": "switch", "value": True}}
                for task in tasks
            )
        elif tasks[0]["taskName"] == "ProtocolSpace":
            assert (
                tasks[0]["optionValues"]["ProtocolSpaceMode"]["caseName"]
                == "TargetInventory"
            )
        if scenario == "essence_retry":
            assert [task["taskName"] for task in attempts[2][1]] == ["AutoEssence"]


@pytest.mark.asyncio
async def test_old_plan_routes_each_native_task_and_unbinds_on_delete(monkeypatch):
    plans = ConfigCollection.build([MaaEndPlanConfig])
    monkeypatch.setitem(config_manager._collections, "PlanConfig", plans)
    await plans.activate()
    plan_id = plans.add(
        MaaEndPlanConfig,
        payload={
            "ALL": {
                "Key": {
                    "SanityTaskType": "Essence",
                    "AutoEssenceSpecifiedLocation": "test_location",
                }
            }
        },
    )
    await plans.commit()
    monkeypatch.setattr(MaaEndUserConfig, "related_config", {"PlanConfig": plans})
    users = ConfigCollection.build([MaaEndUserConfig])
    await users.activate()
    uid = users.add(
        MaaEndUserConfig,
        payload={
            "Info": {"SanityStrategy": "MAS", "SanityMode": str(plan_id)},
            "Task": {"IfSanity": True},
        },
    )
    await users.commit()
    user = users[uid]
    assert str(user.Info.AutoEssenceMode) == str(plan_id)
    assert (
        user.get_effective_essence_task_key()["AutoEssenceSpecifiedLocation"]
        == "test_location"
    )
    assert user.get_effective_sanity_task_key()[0]["SanityTaskType"] == "Essence"
    from app.models.schema import MaaEndProtocolSpacePlanKey

    plans[plan_id].ALL.Key = MaaEndProtocolSpacePlanKey()
    await plans[plan_id].commit()
    assert user.get_effective_essence_task_key() is None
    assert (
        user.get_effective_sanity_task_key()[0]["SanityTaskType"]
        == "OperatorProgression"
    )
    plans.remove(plan_id)
    await plans.commit()
    assert user.Info.SanityMode == "Fixed"
    assert user.Info.AutoEssenceMode == "Fixed"


_REAL_SLEEP = asyncio.sleep


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        "ordinary",
        "install_success",
        "install_failure",
        "install_timeout",
        "install_cancel",
        "download",
        "old",
    ],
)
async def test_queue_end_does_not_interrupt_active_mxu_install_beta1(
    proxy_fixture, monkeypatch, case
):
    from app.core import History
    from app.task.MaaEnd import update_takeover
    from app.utils import process_platform

    proxy, attempts = proxy_fixture
    module = importlib.import_module("app.task.MaaEnd.AutoProxy")
    root = proxy.script_config.Info.Path
    interface_path = root / "interface.json"
    interface = json.loads(interface_path.read_text(encoding="utf-8"))
    interface["version"] = "v3.5.0-beta.3"
    interface_path.write_text(json.dumps(interface), encoding="utf-8")
    user = proxy.cur_user_config
    user.Task.IfProtocolSpace = False
    user.Task.IfAutoEssence = False
    user.Notify.Enabled = False
    user.Notify.IfSendInventory = False
    user.Notify.IfSendStatistic = False
    await user.commit()
    if case == "old":
        old_log = root / "debug" / "2026-12-08-1.log"
        old_log.parent.mkdir(exist_ok=True)
        old_log.write_text(
            "2026-12-08 05:36:58 INFO [App] 开始安装更新: old.zip\n", encoding="utf-8"
        )
    events = []
    state = {"process": None, "installing": False}
    loop = asyncio.get_running_loop()
    install_observed = asyncio.Event()

    def finish_install():
        assert state["process"].returncode is None
        if case == "install_success":
            interface["version"] = "v3.5.0-beta.4"
            interface_path.write_text(json.dumps(interface), encoding="utf-8")
            result = "更新安装完成"
            events.append("install_complete")
        else:
            result = "更新安装失败: fixture permission denied"
            events.append("install_failure")
        with state["log"].open("a", encoding="utf-8") as log:
            log.write(f"2026-12-09 05:37:20 INFO [App] {result}\n")
        state["installing"] = False
        state["process"].returncode = 0
        state["process"].stdout.feed_eof()

    def running_mxu(executable):
        process = state["process"]
        if process is not None and process.returncode is None:
            if state["installing"]:
                events.append("observe_installing")
                loop.call_soon_threadsafe(install_observed.set)
                if case not in ("install_timeout", "install_cancel"):
                    loop.call_soon_threadsafe(finish_install)
            return [process]
        return []

    async def interrupted_update_session(**kwargs):
        events.append("replacement_update")
        raise update_takeover.MaaEndUpdateError("MXU 日志报告更新失败")

    # Preserve the original test fixture's native configuration injection,
    # task selection and production logging. Substitute native process and
    # installer only, and restore actual legacy lifecycle and update path.
    manager = module.ProcessManager()
    manager.launched_process = None
    fixture_launch = manager.open_process

    async def open_process(*args, **kwargs):
        await fixture_launch(*args, **kwargs)
        manager.launched_process = SimpleNamespace(
            returncode=None, stdout=asyncio.StreamReader(), pid=10
        )
        state["process"] = manager.launched_process
        state["installing"] = case.startswith("install_")
        state["log"] = root / "debug" / f"2026-12-09-{len(attempts)}.log"
        state["log"].parent.mkdir(exist_ok=True)
        records = [
            "2026-12-09 05:36:53 INFO [App] 收到 state-changed，已刷新运行时状态, kind: tasks-completed"
        ]
        if state["installing"]:
            records[:0] = [
                "2026-12-09 04:59:29 INFO [App] 已保存待安装更新信息: v3.5.0-beta.4",
                "2026-12-09 05:36:58 INFO [App] 开始安装更新: MaaEnd.zip",
            ]
        elif case == "download":
            records[:0] = ["2026-12-09 04:59:22 INFO [App] 开始下载更新: MaaEnd.zip"]
        state["log"].write_text("\n".join(records) + "\n", encoding="utf-8")
        for task in attempts[-1][1]:
            name = task["taskName"]
            manager.launched_process.stdout.feed_data(
                f"任务开始: {name}\n任务完成: {name}\n".encode()
            )

    async def kill():
        process = manager.launched_process
        if process is not None and process.returncode is None:
            events.append("killed_installing" if state["installing"] else "killed_hung")
            process.returncode = -1
            process.stdout.feed_eof()

    manager.open_process = open_process
    manager.kill.side_effect = kill
    monkeypatch.setattr(module, "ProcessManager", lambda: manager)
    monkeypatch.setattr(proxy, "kill_game_process", AsyncMock())
    monkeypatch.setattr(History, "record", AsyncMock())
    monkeypatch.setattr(
        proxy,
        "_update_after_first_stage",
        AutoProxyTask._update_after_first_stage.__get__(proxy),
    )
    monkeypatch.setattr(
        proxy, "kill_managed_process", AutoProxyTask.kill_managed_process.__get__(proxy)
    )
    monkeypatch.setattr(update_takeover, "_find_executable_processes", running_mxu)
    monkeypatch.setattr(
        update_takeover, "_run_update_session", interrupted_update_session
    )
    monkeypatch.setattr(
        process_platform.platform_process, "create_task_job", lambda: None
    )
    monkeypatch.setattr(
        httpx.AsyncClient,
        "post",
        AsyncMock(side_effect=AssertionError("no real notifications")),
    )
    if case == "install_timeout":
        monkeypatch.setattr(update_takeover, "_UPDATE_SESSION_TIMEOUT", 0.05)

    async def fast_sleep(delay, result=None):
        return await _REAL_SLEEP(0 if delay in (1, 3) else delay, result)

    monkeypatch.setattr(module.asyncio, "sleep", fast_sleep)

    if case == "install_cancel":
        job = asyncio.create_task(proxy.execution.run())
        try:
            await asyncio.wait_for(install_observed.wait(), timeout=10)
        finally:
            job.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(job, timeout=5)
    else:
        await asyncio.wait_for(proxy.execution.run(), timeout=15)

    assert len(attempts) == 1
    assert "replacement_update" not in events, events
    if case in ("install_failure", "install_timeout", "install_cancel"):
        assert proxy.update_failed
        (update_log,) = [
            record
            for record in proxy.cur_user_item.logs.values()
            if record.phase == "Update"
        ]
        if case == "install_failure":
            assert events == ["observe_installing", "install_failure"], events
            assert "MXU 日志报告安装失败" in update_log.status
            assert proxy.cur_user_item.status == "异常"
        else:
            assert events[-1] == "killed_installing", events
            assert events[:-1] and set(events[:-1]) == {"observe_installing"}, events
            if case == "install_timeout":
                assert "等待 MaaEnd 原进程完成安装超时" in update_log.status
                assert proxy.cur_user_item.status == "异常"
            else:
                assert update_log.status == "MaaEnd 更新被中止"
                assert proxy.stopped_manually
    else:
        assert not proxy.update_failed
        assert proxy.cur_user_item.status == "完成"
        if case == "install_success":
            assert events == ["observe_installing", "install_complete"], events
        else:
            assert events == ["killed_hung"], events
