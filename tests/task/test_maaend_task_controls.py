"""协议空间与基质独立控制，以及送货失败对后续任务的阻断。"""

import asyncio
import importlib
import json
import uuid
from copy import deepcopy
from datetime import datetime
from pathlib import Path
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


_REPORT_REAL_SLEEP = asyncio.sleep


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case", "policy"),
    [
        ("full_with_later", "仅失败时"),
        ("full_single", "仅失败时"),
        ("full_single", "任何时刻"),
        ("full_single", "不推送"),
        ("partial_failure", "仅失败时"),
        ("ordinary", "仅失败时"),
        ("ordinary", "任何时刻"),
        ("update_cancel", "仅失败时"),
    ],
)
async def test_beta1_update_failure_reports_account_results(
    proxy_fixture, monkeypatch, case, policy
):
    from app.core import GameMaintenance, History, Notify, Publisher
    from app.core.notify.content import render_for_target
    from app.models.config.queue import Webhook
    from app.models.notification import resolve_content
    from app.models.notification.channel import DispatchResult
    from app.models.task import UserItem
    from app.task.history_core import TaskHistorySession
    from app.task.MaaEnd import manager as maaend_manager
    from app.task.MaaEnd import update_takeover
    from app.utils import process_platform

    proxy, _ = proxy_fixture
    module = importlib.import_module("app.task.MaaEnd.AutoProxy")
    config = proxy.script_config
    script = proxy.script_info
    root = config.Info.Path
    interface_file = root / "interface.json"
    interface = json.loads(interface_file.read_text("utf-8"))
    interface["version"] = "v3.5.0-beta.3"
    interface["pretask"] = [{"name": "LaunchGamePC", "controller": ["Win32-Front"]}]
    interface_file.write_text(json.dumps(interface), encoding="utf-8")
    import_file = root / "ProtocolSpace.json"
    import_data = json.loads(import_file.read_text("utf-8"))
    import_data["pretask"] = interface["pretask"]
    import_file.write_text(json.dumps(import_data), encoding="utf-8")
    (root / "MaaEnd.exe").write_bytes(b"fixture only")
    game = root / "Endfield.exe"
    game.write_bytes(b"fixture only")
    native = json.loads(proxy.maaend_config_file.read_text("utf-8"))
    for item in native["instances"][0]["tasks"]:
        item["enabled"] = item["taskName"] == "SeizeDeliveryJobs"
    script.info.script_id = str(config.uid)
    await script.commit()
    shared_config = Path.cwd() / "data" / script.script_id / "Default/ConfigFile"
    shared_config.mkdir(parents=True)
    (shared_config / "mxu-MaaEnd.json").write_text(json.dumps(native), encoding="utf-8")
    native_config = root / "config/mxu-MaaEnd.json"
    native_config.parent.mkdir()
    native_config.write_text(json.dumps(native), encoding="utf-8")
    config.Game.ControllerType = "Win32-Front"
    config.Game.LaunchMode = "MaaEnd"
    config.Game.IfAutoUpdate = False
    config.Update.TakeoverEnabled = False
    num_users = 2 if case in ("full_with_later", "update_cancel") else 1
    for index in range(num_users):
        config.UserData.add(
            MaaEndUserConfig,
            payload={
                "Info": {
                    "Name": f"fixture-{index}",
                    "IfQuickConfig": False,
                    "RemainedDay": 2,
                },
                "Notify": {
                    "Enabled": False,
                    "IfSendInventory": False,
                    "IfSendStatistic": False,
                },
            },
        )
    if case == "full_with_later":
        config.UserData.add(
            MaaEndUserConfig,
            payload={"Info": {"Name": "fixture-disabled", "Status": False}},
        )
    await config.UserData.commit()
    await config.commit()

    await script.set_users(
        [
            UserItem(user_id=str(uid), name=entry.Info.Name, status="等待")
            for uid, entry in config.UserData.items()
        ]
    )
    monkeypatch.setattr(
        Config, "ScriptConfig", {config.uid: config, str(config.uid): config}
    )
    setting = await activate_config(
        GlobalConfig.build(
            Notify={
                "SendTaskResultTime": policy,
                "IfSendStatistic": False,
                "IfPushPlyer": True,
            }
        )
    )
    webhook_uid = setting.Notify_CustomWebhooks.add(
        Webhook,
        payload={
            "Info": {"Name": "fixture-report"},
            "Data": {
                "Url": "https://fixture.invalid/never-send",
                "Template": '{"title": "{title}", "content": "{content}"}',
            },
        },
    )
    await setting.Notify_CustomWebhooks.commit()
    monkeypatch.setattr(Config, "setting", setting)
    monkeypatch.setattr(GameMaintenance, "get_active", AsyncMock(return_value=None))
    monkeypatch.setattr(maaend_manager, "client_executable_path", lambda _: game)
    monkeypatch.setattr(maaend_manager, "client_launcher_path", lambda _: None)
    monkeypatch.setattr(
        maaend_manager.MaaEndInstallAdapter, "recover_native", AsyncMock()
    )
    monkeypatch.setattr(maaend_manager, "close_emulator", AsyncMock())
    monkeypatch.setattr(Publisher, "send", AsyncMock())
    monkeypatch.setattr(History, "record", AsyncMock())
    sent, reports = [], []
    real_push = type(Notify).push_proxy_result.__get__(Notify)

    async def send(payload, targets, **kwargs):
        sent.append((payload, tuple(targets)))
        return DispatchResult()

    async def observe_report(**kwargs):
        reports.append(kwargs["report"])
        return await real_push(**kwargs)

    monkeypatch.setattr(Notify, "dispatch", send)
    monkeypatch.setattr(Notify, "push_proxy_result", observe_report)
    monkeypatch.setattr(
        httpx.AsyncClient,
        "post",
        AsyncMock(side_effect=AssertionError("no real notify")),
    )
    monkeypatch.setattr(
        process_platform.platform_process, "create_task_job", lambda: None
    )
    runner = maaend_manager.MaaEndManager(script)
    runner.history = TaskHistorySession(proxy.task_info)
    children, launches = [], []
    loop = asyncio.get_running_loop()
    waiting = asyncio.Event()
    state = {}
    manager = SimpleNamespace(launched_process=None, kill=AsyncMock())

    async def open_process(*args, **kwargs):
        process = SimpleNamespace(
            pid=10,
            returncode=None if case == "update_cancel" else 0,
            stdout=asyncio.StreamReader(),
        )
        state["process"] = manager.launched_process = process
        running = json.loads(native_config.read_text("utf-8"))
        names = [
            task["taskName"]
            for task in running["instances"][0]["tasks"]
            if task["enabled"]
        ]
        launches.append(names)
        for name in names:
            status = "失败" if case == "partial_failure" else "完成"
            process.stdout.feed_data(
                f"任务开始: {name}\n任务{status}: {name}\n".encode()
            )
        process.stdout.feed_eof()
        if case != "ordinary":
            log = root / "debug/2026-12-09-1.log"
            log.parent.mkdir(exist_ok=True)
            lines = [
                "2026-12-09 04:59:29 INFO [App] 已保存待安装更新信息: v3.5.0-beta.4",
                "2026-12-09 05:36:58 INFO [App] 开始安装更新: MaaEnd.zip",
            ]
            if case != "update_cancel":
                lines.append(
                    "2026-12-09 05:37:20 ERROR [App] 更新安装失败: fixture permission denied"
                )
            log.write_text("\n".join(lines) + "\n", encoding="utf-8")

    async def kill():
        if manager.launched_process:
            manager.launched_process.returncode = -1

    manager.open_process = open_process
    manager.kill.side_effect = kill

    def build_worker(**kwargs):
        child = AutoProxyTask(**kwargs)
        children.append(child)
        monkeypatch.setattr(child, "check", AsyncMock(return_value="Pass"))
        for name in (
            "_start_game",
            "_take_failure_shot",
            "_archive_failure_logs",
            "kill_game_process",
        ):
            monkeypatch.setattr(child, name, AsyncMock())
        return child

    monkeypatch.setitem(maaend_manager.METHOD_BOOK, "AutoProxy", build_worker)
    monkeypatch.setattr(module, "ProcessManager", lambda: manager)

    def running_mxu(executable):
        if case == "update_cancel":
            loop.call_soon_threadsafe(waiting.set)
            return [state["process"]]
        return []

    monkeypatch.setattr(update_takeover, "_find_executable_processes", running_mxu)
    monkeypatch.setattr(
        update_takeover,
        "_run_update_session",
        AsyncMock(side_effect=AssertionError("no actual updater")),
    )

    async def fast_sleep(delay, result=None):
        return await _REPORT_REAL_SLEEP(0 if delay in (1, 3) else delay, result)

    monkeypatch.setattr(module.asyncio, "sleep", fast_sleep)

    if case == "update_cancel":
        job = asyncio.create_task(runner.execution.run())
        try:
            await asyncio.wait_for(waiting.wait(), timeout=10)
        finally:
            job.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(job, timeout=5)
    else:
        await asyncio.wait_for(runner.execution.run(), timeout=12)

    users = script.user_list
    assert len(launches) == 1
    assert len(children) == 1
    assert launches[0] == ["SeizeDeliveryJobs"]
    first = users[0]
    account = config.UserData[uuid.UUID(first.user_id)]
    if case in ("full_with_later", "full_single"):
        assert first.status == "异常"
        assert account.Data.ProxyTimes == 0
        assert account.Data.LastProxyStatus == "失败"
        assert account.Info.RemainedDay == 2
        assert script.status == "异常"
        assert "游戏任务已完成" in first.result
        assert "MXU 日志报告安装失败" in first.result
        history = [call.args[0] for call in History.record.await_args_list]
        assert any(record.status == "success" for record in history)
        assert any(
            record.status == "error" and "MXU 日志报告安装失败" in record.message
            for record in history
        )
        if case == "full_with_later":
            assert len(users) == 2
            assert all(user.name != "fixture-disabled" for user in users)
            assert users[1].status == "跳过"
            assert "安装状态未确认" in users[1].result
            assert "未执行" in users[1].result
            assert (reports[0].completed_count, reports[0].uncompleted_count) == (1, 1)
            assert len(sent) == 1
        else:
            assert not reports
            assert len(sent) == int(policy != "不推送")
            if sent:
                payload, targets = sent[0]
                assert "更新失败" in payload.title
                assert "已完成用户数：1，未完成用户数：0" in payload.text
                assert "游戏任务已完成" in payload.text
                assert "MXU 日志报告安装失败" in payload.text
                assert "更新失败" in payload.summary.title
                html = resolve_content(payload.html)
                assert "MaaEnd 更新失败" in html
                assert "账号游戏任务已完成" in html
                assert "MXU 日志报告安装失败" in html
                target_list = [target for _, target in targets[0].channels]
                webhook = next(
                    t for t in target_list if t.id.endswith(str(webhook_uid))
                )
                rendered = render_for_target(
                    payload,
                    webhook.capabilities,
                    summary_policy=webhook.summary_policy,
                    use_summary_title=webhook.use_summary_title,
                )
                assert "MXU 日志报告安装失败" in rendered.content
                system = next(t for t in target_list if t.is_local)
                compact = render_for_target(
                    payload,
                    system.capabilities,
                    summary_policy=system.summary_policy,
                    use_summary_title=system.use_summary_title,
                )
                assert "更新失败" in compact.title
                assert "已完成用户数：1，未完成用户数：0" in compact.content
    elif case == "partial_failure":
        assert first.status == "异常"
        assert "游戏任务已完成" not in first.result
        assert (reports[0].completed_count, reports[0].uncompleted_count) == (0, 1)
        assert len(sent) == 1
    elif case == "ordinary":
        assert first.status == "完成"
        assert account.Data.ProxyTimes == 1
        assert (reports[0].completed_count, reports[0].uncompleted_count) == (1, 0)
        assert len(sent) == int(policy == "任何时刻")
    else:
        assert children[0].stopped_manually
        assert "MaaEnd 更新被中止" in first.result
        assert "游戏任务已完成" not in first.result
        assert "安装状态未确认" not in users[1].result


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
