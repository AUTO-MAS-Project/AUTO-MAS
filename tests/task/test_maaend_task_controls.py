"""协议空间与基质独立控制，以及送货失败对后续任务的阻断。"""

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
    ("case", "expected"),
    [
        ("fixed_off", False),
        ("default_off", False),
        ("scaling1_off", False),
        ("location_explicit_true", True),
        ("location_explicit_false", False),
        ("native_location", None),
        ("discard", None),
        ("native_on", None),
        ("native_menu_missing", None),
        ("target_mode", None),
        ("default_missing", None),
        ("location_undeclared", None),
    ],
)
async def test_beta1_fixed_location_respects_native_engrave_ticket(
    proxy_fixture, monkeypatch, case, expected
):
    from app.core import History

    proxy, attempts = proxy_fixture
    user = proxy.cur_user_config
    root = proxy.script_config.Info.Path
    setting = await activate_config(
        GlobalConfig.build(
            Notify={"SendTaskResultTime": "不推送", "IfSendStatistic": False}
        )
    )
    monkeypatch.setattr(Config, "setting", setting)
    monkeypatch.setattr(History, "record", AsyncMock())
    monkeypatch.setattr(
        httpx.AsyncClient, "post", AsyncMock(side_effect=AssertionError("no real send"))
    )

    # Relevant option declarations are projected from the exact upstream
    # MaaEnd v3.5.0 tag, not inferred from a screenshot or user's private config.
    contract = json.loads(
        (
            Path(__file__).resolve().parents[1]
            / "fixtures/maaend_v350_ticket_options.json"
        ).read_text(encoding="utf-8")
    )["option"]
    default_location = contract["AutoEssenceSelectLocation"]["default_case"]
    assert default_location == "VFTheHub"
    location = "" if case in ("default_off", "default_missing") else "WLSwordVaultDale"
    menu = "Target" if case == "target_mode" else "Location"
    if case == "default_missing":
        contract["AutoEssenceSelectLocation"].pop("default_case")
    ticket_location = location or (
        default_location if case != "default_missing" else ""
    )
    tickets = {
        "AutoEssenceUseEngraveTicket_VFTheHub",
        "AutoEssenceUseEngraveTicket_WLSwordVaultDale",
    }
    ticket = f"AutoEssenceUseEngraveTicket_{ticket_location}"
    if ticket in contract:
        declaration = contract[ticket]
        assert declaration["default_case"] == "Yes"
        # The upstream "No" case keeps running when the ticket count is low.
        claim_off = next(v for v in declaration["cases"] if v["name"] == "No")
        assert not claim_off["pipeline_override"][
            "AutoEssenceDismissWarningEngravePermitInsufficientCancel"
        ]["enabled"]
    if case == "location_undeclared":
        contract.pop(ticket)
    interface_path = root / "interface.json"
    interface = json.loads(interface_path.read_text(encoding="utf-8"))
    # Keep the actual upstream split-file layout so the runtime's option
    # resource grouping and declared default lookup are exercised together.
    declarations = {
        "tasks/AutoEssence/Location/SelectLocation.json": {
            "AutoEssenceSelectLocation": contract.pop("AutoEssenceSelectLocation")
        },
    }
    for ticket_key in tickets:
        if ticket_key in contract:
            location_name = ticket_key.removeprefix("AutoEssenceUseEngraveTicket_")
            declarations[f"tasks/AutoEssence/Location/{location_name}.json"] = {
                ticket_key: contract.pop(ticket_key)
            }
    declarations["tasks/AutoEssence/AutoEssence.json"] = contract
    interface["import"].extend(declarations)
    interface_path.write_text(json.dumps(interface), encoding="utf-8")
    for relative_path, declared_options in declarations.items():
        file = root / relative_path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps({"option": declared_options}), encoding="utf-8")

    user.Info.AutoEssenceMode = "Fixed"
    user.Task.IfSeizeDeliveryJobs = False
    user.Task.IfProtocolSpace = False
    user.Task.IfAutoEssence = True
    user.Task.IfAutoCollect = False
    user.Task.AutoEssenceMenu = menu
    user.Task.AutoEssenceSpecifiedLocation = location
    user.Notify.Enabled = False
    user.Notify.IfSendInventory = False
    user.Notify.IfSendStatistic = False
    await user.commit()

    source_path = proxy.maaend_config_file
    source = json.loads(source_path.read_text(encoding="utf-8"))
    source_task = next(
        t for t in source["instances"][0]["tasks"] if t["taskName"] == "AutoEssence"
    )
    options = {
        "AutoEssenceMenu": {
            "type": "select",
            "caseName": "Location" if case == "native_location" else "Random",
        },
        "AutoEssenceObtainMode": {
            "type": "select",
            "caseName": {
                "discard": "Discard",
                "scaling1_off": "ObtainScaling1",
            }.get(case, "ObtainScaling2"),
        },
        "AutoEssenceDoOverride": {"type": "switch", "value": case == "native_on"},
    }
    if case == "native_menu_missing":
        options.pop("AutoEssenceMenu")
    if case in ("location_explicit_true", "location_explicit_false"):
        options[ticket] = {"type": "switch", "value": case == "location_explicit_true"}
    source_task["optionValues"] = options
    source_path.write_text(json.dumps(source), encoding="utf-8")

    async def upstream_result(offsets):
        lines = []
        for task in attempts[-1][1]:
            name = task["taskName"]
            lines.extend([f"任务开始: {name}\n", f"任务完成: {name}\n"])
        await proxy.check_log(lines, datetime.now().astimezone(), if_stream_end=True)

    monkeypatch.setattr(proxy, "_wait_maaend_stage", upstream_result)
    await proxy.execution.run()
    assert proxy.cur_user_item.status == "完成"
    [active] = [
        t for _, tasks in attempts for t in tasks if t["taskName"] == "AutoEssence"
    ]
    actual = active["optionValues"]
    assert actual["AutoEssenceMenu"]["caseName"] == menu
    if menu == "Location" and location:
        assert actual["AutoEssenceSelectLocation"]["caseName"] == location
    else:
        assert "AutoEssenceSelectLocation" not in actual
    expected_tickets = (
        {ticket: {"type": "switch", "value": expected}} if expected is not None else {}
    )
    assert {k: actual[k] for k in tickets if k in actual} == expected_tickets
    # The temporary working queue must never rewrite the user's source choice.
    assert json.loads(source_path.read_text(encoding="utf-8")) == source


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
