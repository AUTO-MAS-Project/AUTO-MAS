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


def test_confirmed_completed_tasks_excludes_project_stopped_indexes() -> None:
    from app.task.MaaFW.tools.embedded.runner_task import _confirmed_completed_tasks

    result = _result(
        success=False,
        completedTasks=["收取荒原", "每日心相", "常规作战", "领取奖励", "关闭游戏"],
        projectStoppedIndexes=[1, 2, 3],
    )
    assert _confirmed_completed_tasks(result) == ["收取荒原", "关闭游戏"]

    dup = _result(
        completedTasks=["常规作战", "常规作战"],
        projectStoppedIndexes=[1],
    )
    assert _confirmed_completed_tasks(dup) == ["常规作战"]

    legacy = SimpleNamespace(completedTasks=["收取荒原", "关闭游戏"])
    assert _confirmed_completed_tasks(legacy) == ["收取荒原", "关闭游戏"]


@pytest.mark.asyncio
async def test_project_stopped_tasks_not_skipped_on_retry_or_marked_period(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """回归 #2564：被项目 StopTask 拦停的任务不写入周期完成，重试计划保留补跑；
    同一轮真正完成的任务照旧跳过。"""

    from unittest.mock import AsyncMock

    from app.task.MaaFW.tools.embedded import runner_task as runner_task_mod
    from app.task.MaaFW.tools.embedded.runner_task import (
        MaaFWPluginAutoProxyTask,
        _confirmed_completed_tasks,
    )

    monkeypatch.setattr(
        runner_task_mod,
        "skip_on_retry_entries",
        lambda _flavor: frozenset({"Wilderness", "Psychube", "Combat", "Awards"}),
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
            MaaFWTaskRunPlan(name="每日心相", label="每日心相", entry="Psychube"),
            MaaFWTaskRunPlan(name="常规作战", label="常规作战", entry="Combat"),
            MaaFWTaskRunPlan(name="领取奖励", label="领取奖励", entry="Awards"),
            MaaFWTaskRunPlan(name="关闭游戏", label="关闭游戏", entry="Close1999"),
        ],
    )

    task = object.__new__(MaaFWPluginAutoProxyTask)
    task.base_run_plan = plan
    task.run_plan = plan
    task._completed_this_run = []
    task._retry_rerun_duplicates = []
    task.flavor = SimpleNamespace(
        retry_skip_entries=frozenset({"Wilderness", "Psychube", "Combat", "Awards"})
    )
    task.script_config = SimpleNamespace(
        Run=SimpleNamespace(
            RunTimeLimit=30,
            DailyOnceTasks='["每日心相", "常规作战", "领取奖励"]',
            WeeklyOnceTasks="[]",
            MonthlyOnceTasks="[]",
            TaskRunDays="{}",
        ),
    )
    user_data = SimpleNamespace(PeriodTaskRecords="")
    task.cur_user_config = SimpleNamespace(Data=user_data, commit=AsyncMock())

    first_result = _result(
        success=False,
        completedTasks=["收取荒原", "每日心相", "常规作战", "领取奖励", "关闭游戏"],
        projectStoppedIndexes=[1, 2, 3],
        failedTask="启动游戏",
    )
    confirmed = _confirmed_completed_tasks(first_result)
    await task._mark_period_tasks_completed(confirmed)
    await task._refresh_run_plan_after_period_update(confirmed)

    assert user_data.PeriodTaskRecords == ""
    task.cur_user_config.commit.assert_not_awaited()
    next_names = [t.name for t in task.run_plan.tasks]
    assert "收取荒原" not in next_names
    assert "每日心相" in next_names
    assert "常规作战" in next_names
    assert "领取奖励" in next_names
    assert [t.name for t in task.run_plan.skippedTasks] == ["收取荒原"]

    timeout_msg = task._timed_out_user_summary(
        _result(
            success=False,
            timedOut=True,
            completedTasks=["收取荒原", "每日心相", "常规作战", "领取奖励"],
            projectStoppedIndexes=[1, 2, 3],
            failedTask="关闭游戏",
        )
    )
    assert "已完成 1/5" in timeout_msg
