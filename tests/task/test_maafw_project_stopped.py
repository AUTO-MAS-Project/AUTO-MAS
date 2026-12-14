"""项目自己用 StopTask 停下的任务：照旧算完成，但日志、完成清单和统计报告要标出来（#2363）。

场景：MFABD2 的 agent 发现账号不可用，在自定义动作里 ``context.run_action`` 一个
``action: "StopTask"`` 的节点。MaaFramework 把当前任务报成成功，以前 MAS 写成「任务完成」，
用户看不出任务其实没做。

通知形状照 MaaFramework 源码：``Context::run_action`` 起 ``ActionTask``，先发
``Node.ActionNode.Starting``，``TaskBase::run_action`` 发 ``Node.Action.Starting``（不带
``action_details``），动作做完发 ``Node.Action.Succeeded`` 并带上 ``ActionResult``
（``action_id`` / ``name`` / ``action`` / ``box`` / ``success`` / ``detail``），最后
``Node.ActionNode.Succeeded``。``Actuator::stop_task`` 的 ``ActionResult.action`` 是
``"StopTask"``。这些通知在任务线程上同步发出，早于 ``job.wait()`` 返回。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.task.MaaFW.tools.core.runner import runner as runner_module
from app.task.MaaFW.tools.core.runner.models import (
    MaaFWResourceBundlePlan,
    MaaFWRunPlan,
    MaaFWRunResult,
    MaaFWTaskRunPlan,
)
from app.task.MaaFW.tools.core.runner.runner import MaaFWRunner
from app.task.MaaFW.tools.embedded.run_record import MaaFWRunRecorder
from app.task.MaaFW.tools.embedded.run_report import (
    MaaFWAttemptReport,
    format_timeline,
)

STOP_NODE = "Env_AccountUnavailable_Stop"


def _action_notifications(
    *, task_id: int, node: str, action: str, action_id: int
) -> list[tuple[str, dict[str, Any]]]:
    starting = {"task_id": task_id, "action_id": action_id, "name": node, "focus": None}
    result = {
        "action_id": action_id,
        "name": node,
        "action": action,
        "box": [0, 0, 0, 0],
        "success": True,
        "detail": {},
    }
    return [
        ("Node.Action.Starting", starting),
        ("Node.Action.Succeeded", {**starting, "action_details": result}),
    ]


def _custom_action_running_stop_task(task_id: int) -> list[tuple[str, dict[str, Any]]]:
    """自定义动作节点里 ``context.run_action(STOP_NODE)``：子任务的 task_id 与主任务不同。"""

    outer = "AccountCheck"
    sub_task_id = task_id + 1000
    node_starting = {
        "task_id": sub_task_id,
        "node_id": 500000001,
        "name": STOP_NODE,
        "focus": None,
    }
    inner = _action_notifications(
        task_id=sub_task_id, node=STOP_NODE, action="StopTask", action_id=300000002
    )
    stop_result = inner[-1][1]["action_details"]
    outer_starting, outer_succeeded = _action_notifications(
        task_id=task_id, node=outer, action="Custom", action_id=300000001
    )
    return [
        outer_starting,
        ("Node.ActionNode.Starting", node_starting),
        *inner,
        (
            "Node.ActionNode.Succeeded",
            {
                **node_starting,
                "node_details": {
                    "node_id": 500000001,
                    "name": STOP_NODE,
                    "reco_id": 0,
                    "action_id": 300000002,
                    "completed": True,
                },
                "reco_details": {"reco_id": 0, "box": [0, 0, 0, 0], "detail": None},
                "action_details": stop_result,
            },
        ),
        outer_succeeded,
    ]


class _FakeJob:
    job_id = 1
    failed = False

    def __init__(self, deliver: list[tuple[str, dict[str, Any]]], sink: Any) -> None:
        self._deliver = deliver
        self._sink = sink

    def wait(self) -> None:
        for message, details in self._deliver:
            self._sink.on_raw_notification(None, message, details)


class _FakeTasker:
    """只替换 MaaFramework 的 Tasker（系统边界）：按入口回放事先给定的节点通知后报成功。"""

    stopping = False

    def __init__(
        self, runner: MaaFWRunner, script: dict[str, list[tuple[str, dict[str, Any]]]]
    ) -> None:
        # 与 runner 自己装进 tasker 的是同一个监听器类，通知走同一条路进 runner。
        self._sink = runner_module._MaaFWContextLogSink(runner._on_node_notification)
        self._script = script

    def post_task(self, entry: str, *_: Any) -> _FakeJob:
        deliver = self._script.get(entry, [])
        if isinstance(deliver, _PerPost):
            # 同一入口排了多份：按投递先后各取各的通知
            deliver = deliver.pop()
        return _FakeJob(deliver, self._sink)


class _PerPost:
    """同一入口每次投递回放不同的通知（同一任务排多份时用）。"""

    def __init__(self, *scripts: list[tuple[str, dict[str, Any]]]) -> None:
        self._scripts = list(scripts)

    def pop(self) -> list[tuple[str, dict[str, Any]]]:
        return self._scripts.pop(0)


def _plan(tmp_path: Path, *names: str) -> MaaFWRunPlan:
    return MaaFWRunPlan(
        path=str(tmp_path),
        projectName="MFABD2",
        controllerName="安卓端",
        controllerType="Adb",
        resourceName="官服",
        resource=MaaFWResourceBundlePlan(name="官服"),
        tasks=[
            MaaFWTaskRunPlan(name=name, label=f"{name}标签", entry=f"{name}_entry")
            for name in names
        ],
    )


def _run(
    tmp_path: Path,
    names: tuple[str, ...],
    script: dict[str, list[tuple[str, dict[str, Any]]]],
    *,
    on_log: Any = None,
) -> tuple[MaaFWRunResult, list[str], list[dict[str, Any]]]:
    logs: list[str] = []
    records: list[dict[str, Any]] = []
    runner: MaaFWRunner

    def send_log(message: str) -> None:
        logs.append(message)
        if on_log is not None:
            on_log(runner, message)

    runner = MaaFWRunner(
        _plan(tmp_path, *names), send_log=send_log, send_record=records.append
    )
    runner._initialized = True
    runner.tasker = _FakeTasker(runner, script)  # type: ignore[assignment]
    result = runner.run(SimpleNamespace())  # type: ignore[arg-type]
    return result, logs, records


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner_module.time, "sleep", lambda _seconds: None)


def test_task_stopped_by_project_is_completed_but_marked(tmp_path: Path) -> None:
    result, logs, records = _run(
        tmp_path,
        ("daily", "shop"),
        {
            "daily_entry": _custom_action_running_stop_task(task_id=2),
            "shop_entry": _action_notifications(
                task_id=3, node="ClickShop", action="Click", action_id=300000003
            ),
        },
    )

    assert "任务已被项目停止: daily标签" in logs
    assert "任务完成: daily标签" not in logs
    assert "任务完成: shop标签" in logs
    assert result.success is True
    assert result.completedTasks == ["daily", "shop"]
    assert result.projectStoppedIndexes == [0]
    ends = {item["name"]: item for item in records if item.get("kind") == "task_end"}
    assert (ends["daily"]["outcome"], ends["daily"]["category"]) == (
        "succeeded",
        "project_stopped",
    )
    assert (ends["shop"]["outcome"], ends["shop"]["category"]) == ("succeeded", None)

    # 宿主按 worker 回传的形状收（model_dump → model_validate），统计报告时间线从运行记录来
    received = MaaFWRunResult.model_validate(result.model_dump(mode="json"))
    assert received.projectStoppedIndexes == [0]
    recorder = MaaFWRunRecorder()
    recorder.begin_attempt(
        1,
        attempt=1,
        title="第 1 次尝试",
        planned=[("daily", "daily标签"), ("shop", "shop标签")],
        now=0.0,
    )
    for item in records:
        recorder.apply(item)
    recorder.finish_attempt(outcome="success")
    timeline = format_timeline(
        [MaaFWAttemptReport(record=recorder.attempts()[0])]
    ).splitlines()
    assert timeline[0].endswith("成功：daily标签（被项目停止）")
    assert timeline[1].endswith("成功：shop标签")


def test_stop_task_notified_after_task_returned_not_charged_to_next(
    tmp_path: Path,
) -> None:
    """任务已经回来之后才到的 StopTask 通知，不算到下一个任务头上。"""

    late = _action_notifications(
        task_id=2, node=STOP_NODE, action="StopTask", action_id=300000009
    )
    state: dict[str, Any] = {}

    def deliver_late(runner: MaaFWRunner, message: str) -> None:
        if message == "任务完成: daily标签" and "sent" not in state:
            state["sent"] = True
            for message_name, details in late:
                runner._on_node_notification(message_name, details)

    result, logs, records = _run(
        tmp_path,
        ("daily", "shop"),
        {},
        on_log=deliver_late,
    )

    assert state.get("sent") is True
    assert result.success is True
    assert result.completedTasks == ["daily", "shop"]
    assert result.projectStoppedIndexes == []
    assert "任务完成: shop标签" in logs
    assert not any(line.startswith("任务已被项目停止") for line in logs)
    assert all(
        item.get("category") is None
        for item in records
        if item.get("kind") == "task_end"
    )


def test_duplicate_task_second_copy_stopped_is_the_one_marked(tmp_path: Path) -> None:
    """同一任务排两份、第一份正常跑完、第二份被 StopTask 停下：标注落在第二份上。

    worker 回传的是下标；只回传任务名时，宿主分不清两份，会把标注贴到第一份。
    """

    result, logs, _records = _run(
        tmp_path,
        ("daily", "daily"),
        {
            "daily_entry": _PerPost(
                _action_notifications(
                    task_id=2, node="ClickDaily", action="Click", action_id=300000001
                ),
                _custom_action_running_stop_task(task_id=3),
            ),
        },
    )

    assert result.success is True
    assert result.completedTasks == ["daily", "daily"]
    assert result.projectStoppedIndexes == [1]
    assert logs.index("任务完成: daily标签") < logs.index("任务已被项目停止: daily标签")

    from app.task.MaaFW.tools.embedded.runner_task import (
        _completed_result_log_lines,
        _result_task_labels,
    )

    received = MaaFWRunResult.model_validate(result.model_dump(mode="json"))
    plan = _plan(tmp_path, "daily", "daily")
    assert _result_task_labels(plan, received) == [
        "daily标签",
        "daily标签（被项目停止）",
    ]
    assert _completed_result_log_lines(plan, received) == [
        "MaaFW 任务完成: daily标签",
        "MaaFW 任务已被项目停止: daily标签",
    ]


def _host_plan() -> MaaFWRunPlan:
    return _plan(Path("."), "daily", "shop")


def _result(**extra: Any) -> MaaFWRunResult:
    # 宿主收到的是 worker 的 JSON；旧 worker 不带 projectStoppedIndexes
    return MaaFWRunResult.model_validate(
        {
            "success": True,
            "projectName": "MFABD2",
            "controllerName": "安卓端",
            "resourceName": "官服",
            "completedTasks": ["daily", "shop"],
            **extra,
        }
    )


def test_host_log_lines_and_labels_mark_project_stopped_tasks() -> None:
    from app.task.MaaFW.tools.embedded.runner_task import (
        _completed_result_log_lines,
        _result_task_labels,
    )

    some = _result(projectStoppedIndexes=[0])
    assert _completed_result_log_lines(_host_plan(), some) == [
        "MaaFW 任务完成: shop标签",
        "MaaFW 任务已被项目停止: daily标签",
    ]
    assert _result_task_labels(_host_plan(), some) == [
        "daily标签（被项目停止）",
        "shop标签",
    ]

    every = _result(projectStoppedIndexes=[0, 1])
    assert _completed_result_log_lines(_host_plan(), every) == [
        "MaaFW 任务已被项目停止: daily标签, shop标签"
    ]


def test_host_old_result_without_field_unchanged() -> None:
    """旧 worker 的结果（没有 projectStoppedIndexes）与改动前一样：一行完成、清单不带标注。"""

    from app.task.MaaFW.tools.embedded.runner_task import (
        _completed_result_log_lines,
        _result_task_labels,
    )

    old = _result()
    assert _completed_result_log_lines(_host_plan(), old) == [
        "MaaFW 任务完成: daily标签, shop标签"
    ]
    assert _result_task_labels(_host_plan(), old) == ["daily标签", "shop标签"]


def _direct_stop_notifications(
    *,
    task_id: int,
    node: str,
    action_id: int,
    end_event: str = "Node.Action.Succeeded",
) -> list[tuple[str, dict[str, Any]]]:
    """照 MaaFramework 真实通知形状：顶层 name 为空，合成名只放在 action_details.name。"""

    starting = {"task_id": task_id, "action_id": action_id, "name": "", "focus": None}
    result = {
        "action_id": action_id,
        "name": node,
        "action": "StopTask",
        "box": [0, 0, 0, 0],
        "success": True,
        "detail": {},
    }
    return [
        ("Node.Action.Starting", starting),
        (end_event, {**starting, "action_details": result}),
    ]


def test_direct_stop_task_excluded_while_named_stop_node_preserved(
    tmp_path: Path,
) -> None:
    """回归 #2564：Context::run_action_direct(StopTask) 合成节点 ``action/StopTask/<uuid>``
    触发的保护性拦停（含 5.x Succeeded 与 6.x Cancelled）不进入 completedTasks；
    命名 pipeline 节点（如 ODR_CombatUnsupported）按设计正常收尾，照旧进入 completedTasks。"""

    result, logs, records = _run(
        tmp_path,
        ("wilderness", "rapid", "combat", "awards", "close"),
        {
            "wilderness_entry": _action_notifications(
                task_id=2, node="ClickWilderness", action="Click", action_id=300000010
            ),
            "rapid_entry": _action_notifications(
                task_id=3,
                node="ODR_CombatUnsupported",
                action="StopTask",
                action_id=300000011,
            ),
            "combat_entry": _direct_stop_notifications(
                task_id=4,
                node="action/StopTask/00000000-0000-0000-0000-000000000001",
                action_id=300000012,
                end_event="Node.Action.Succeeded",
            ),
            "awards_entry": _direct_stop_notifications(
                task_id=5,
                node="action/StopTask/00000000-0000-0000-0000-000000000002",
                action_id=300000013,
                end_event="Node.Action.Cancelled",
            ),
            "close_entry": _action_notifications(
                task_id=6, node="ClickClose", action="Click", action_id=300000014
            ),
        },
    )

    assert result.success is True
    assert result.completedTasks == ["wilderness", "rapid", "close"]
    assert result.projectStoppedIndexes == [1]
    assert "任务已被项目停止: rapid标签" in logs
    assert "任务已被项目停止: combat标签" in logs
    assert "任务已被项目停止: awards标签" in logs
    assert "任务完成: combat标签" not in logs
    assert "任务完成: awards标签" not in logs

    ends = {item["name"]: item for item in records if item.get("kind") == "task_end"}
    assert (ends["rapid"]["outcome"], ends["rapid"]["category"]) == (
        "succeeded",
        "project_stopped",
    )
    assert (ends["combat"]["outcome"], ends["combat"]["category"]) == (
        "succeeded",
        "project_stopped",
    )
    assert (ends["awards"]["outcome"], ends["awards"]["category"]) == (
        "succeeded",
        "project_stopped",
    )


@pytest.mark.asyncio
async def test_direct_stop_retry_and_period_persistence_end_to_end(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """端到端回归 #2564：经真实 MaaFWRunner 产出结果并走宿主 main_task 与真实 .yaml 落盘：
    - run_action_direct(StopTask) 保护性拦停的任务留在下一轮重试计划、未写入周期完成；
    - 命名节点 ODR_CombatUnsupported 正常收尾与真正完成的任务照旧去重跳过并落盘周期记录。"""

    import json
    from unittest.mock import AsyncMock
    from uuid import uuid4

    import yaml

    from app.config import ConfigCollection, config_manager
    from app.models.config import MaaFWConfig, MaaFWUserConfig
    from app.task.M9A.flavor import M9AFlavor
    from app.task.MaaFW.tools.embedded import runner_task as runner_task_mod
    from app.task.MaaFW.tools.embedded.runner_task import MaaFWPluginAutoProxyTask
    from tests.config_support import activate_config

    monkeypatch.setattr(runner_task_mod, "resolve_flavor", lambda _cfg: M9AFlavor())

    persist_path = tmp_path / "m9a_users.yaml"
    users = ConfigCollection.build([MaaFWUserConfig])
    await activate_config(users, persist_path)
    uid = users.add(MaaFWUserConfig, payload={"Info": {"Name": "测试账号"}})
    await users.commit()
    await config_manager.flush()

    script_cfg = MaaFWConfig()
    script_cfg.Run.RunTimesLimit = 2
    script_cfg.Run.RunTimeLimit = 30
    script_cfg.Run.DailyOnceTasks = (
        '["收取荒原", "黄昏的音序", "常规作战", "领取奖励"]'
    )
    script_cfg.Run.WeeklyOnceTasks = "[]"
    script_cfg.Run.MonthlyOnceTasks = "[]"

    script_item = SimpleNamespace(
        task_info=SimpleNamespace(task_id=str(uuid4())),
        script_id=str(uuid4()),
        current_index=0,
        user_list=[
            SimpleNamespace(
                user_id=str(uid),
                name="测试账号",
                set_state=AsyncMock(),
                add_log_record=AsyncMock(side_effect=lambda _t, rec: rec),
                log_record=None,
            )
        ],
    )
    plan = MaaFWRunPlan(
        path=str(tmp_path),
        projectName="M9A",
        controllerName="安卓端",
        controllerType="Adb",
        resourceName="官服",
        resource=MaaFWResourceBundlePlan(name="官服", paths=[]),
        tasks=[
            MaaFWTaskRunPlan(name="启动游戏", label="启动游戏", entry="StartUp"),
            MaaFWTaskRunPlan(name="收取荒原", label="收取荒原", entry="Wilderness"),
            MaaFWTaskRunPlan(
                name="黄昏的音序", label="黄昏的音序", entry="SeriesOfDusks"
            ),
            MaaFWTaskRunPlan(name="常规作战", label="常规作战", entry="Combat"),
            MaaFWTaskRunPlan(name="领取奖励", label="领取奖励", entry="Awards"),
            MaaFWTaskRunPlan(name="关闭游戏", label="关闭游戏", entry="Close1999"),
        ],
    )

    runner_plan = plan.model_copy(update={"tasks": plan.tasks[1:]})
    real_runner = MaaFWRunner(runner_plan, send_log=lambda _msg: None)
    real_runner._initialized = True
    real_runner.tasker = _FakeTasker(
        real_runner,
        {
            "Wilderness": _action_notifications(
                task_id=2, node="ClickWilderness", action="Click", action_id=10
            ),
            "SeriesOfDusks": _action_notifications(
                task_id=3,
                node="ODR_CombatUnsupported",
                action="StopTask",
                action_id=11,
            ),
            "Combat": _direct_stop_notifications(
                task_id=4,
                node="action/StopTask/11111111-1111-1111-1111-111111111111",
                action_id=12,
                end_event="Node.Action.Succeeded",
            ),
            "Awards": _direct_stop_notifications(
                task_id=5,
                node="action/StopTask/22222222-2222-2222-2222-222222222222",
                action_id=13,
                end_event="Node.Action.Cancelled",
            ),
            "Close1999": _action_notifications(
                task_id=6, node="ClickClose", action="Click", action_id=14
            ),
        },
    )  # type: ignore[assignment]
    runner_round1 = real_runner.run(SimpleNamespace())  # type: ignore[arg-type]
    assert runner_round1.completedTasks == ["收取荒原", "黄昏的音序", "关闭游戏"]
    assert runner_round1.projectStoppedIndexes == [1]

    first_attempt_result = runner_round1.model_copy(
        update={
            "success": False,
            "failedTask": "启动游戏",
            "errorMessage": "启动游戏失败",
        }
    )

    task = MaaFWPluginAutoProxyTask(script_item, script_cfg, {uid: users[uid]}, None)
    task.base_run_plan = plan
    task.run_plan = plan
    task.interface_model = SimpleNamespace()  # type: ignore[assignment]
    task.check = AsyncMock(return_value="Pass")  # type: ignore[method-assign]
    task._mark_run_started = AsyncMock()  # type: ignore[method-assign]
    task._start_attempt_log = AsyncMock()  # type: ignore[method-assign]
    task._ensure_display_hold = lambda: None  # type: ignore[method-assign]
    task._ensure_workstation_unlocked = AsyncMock()  # type: ignore[method-assign]
    task._pretasks_need_rerun = AsyncMock(return_value=False)  # type: ignore[method-assign]
    task._run_pretasks = AsyncMock()  # type: ignore[method-assign]
    task._ensure_desktop_game_started = AsyncMock()  # type: ignore[method-assign]
    task._build_device_config = AsyncMock(return_value=SimpleNamespace())  # type: ignore[method-assign]
    task._reset_client_for_retry = AsyncMock(return_value=(False, False))  # type: ignore[method-assign]
    task._log_retry_skipped_tasks = lambda: None  # type: ignore[method-assign]

    attempt_plans: list[list[str]] = []
    reloaded_daily_after_attempt_1: dict[str, str] = {}

    async def fake_run_maafw(_device_config: Any) -> MaaFWRunResult:
        assert task.run_plan is not None
        attempt_plans.append([t.name for t in task.run_plan.tasks])
        if len(attempt_plans) == 1:
            return first_attempt_result
        await config_manager.flush()
        disk_payload = yaml.safe_load(persist_path.read_text(encoding="utf-8"))
        raw = disk_payload["data"][str(uid)]["Data"]["PeriodTaskRecords"]
        reloaded_daily_after_attempt_1.update(json.loads(raw).get("daily", {}))
        return _result(
            success=True,
            completedTasks=["启动游戏", "常规作战", "领取奖励", "关闭游戏"],
            projectStoppedIndexes=[],
        )

    task._run_maafw = fake_run_maafw  # type: ignore[method-assign]

    try:
        await task.main_task()
        await config_manager.flush()

        assert task.run_complete is True
        assert len(attempt_plans) == 2

        assert "收取荒原" in reloaded_daily_after_attempt_1
        assert "黄昏的音序" in reloaded_daily_after_attempt_1
        assert "常规作战" not in reloaded_daily_after_attempt_1
        assert "领取奖励" not in reloaded_daily_after_attempt_1

        assert "收取荒原" not in attempt_plans[1]
        assert "黄昏的音序" not in attempt_plans[1]
        assert "常规作战" in attempt_plans[1]
        assert "领取奖励" in attempt_plans[1]

        reloaded_final = ConfigCollection.build([MaaFWUserConfig])
        await activate_config(reloaded_final, persist_path)
        final_daily = json.loads(reloaded_final[uid].Data.PeriodTaskRecords).get(
            "daily", {}
        )
        assert {"收取荒原", "黄昏的音序", "常规作战", "领取奖励"} <= set(final_daily)
    finally:
        await config_manager.flush()
        for root in list(config_manager.iter_persist_roots()):
            if root.persist_path == persist_path:
                config_manager.unregister_root(root)
