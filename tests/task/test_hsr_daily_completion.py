import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core import Config
from app.models.config import HSRConfig, HSRUserConfig
from app.task.HSR.AutoProxy import HSRAutoProxyTask
from app.task.HSR.manager import HSRManager
from app.task.HSR.tools.run_model import HSRModuleResult, HSRRunItem
from tests.config_support import activate_config
from tests.support.scheduler import create_runtime_tree


@pytest.mark.asyncio
@pytest.mark.parametrize(
    (
        "rewards_outcomes",
        "weekly_outcomes",
        "game_stop",
        "expected_status",
        "expected_proxy_times",
    ),
    [
        (("bad_config",), ("success",), None, "异常", 0),
        (("bad_config",), ("failed", "success"), None, "异常", 0),
        (("failed", "success"), ("success",), None, "完成", 1),
        (("success",), ("failed", "failed"), None, "异常", 1),
        (("silent", "silent"), (), None, "异常", 0),
        pytest.param(
            ("failed", "success"), (), "delayed", "完成", 1, id="delayed-game-stop"
        ),
        pytest.param(("failed",), (), "blocked", "异常", 0, id="blocked-game-stop"),
        pytest.param(
            ("failed",), (), "before_next", "异常", 0, id="blocked-before-next-daily"
        ),
        pytest.param(
            ("failed",),
            ("success",),
            "before_weekly",
            "异常",
            0,
            id="blocked-before-weekly",
        ),
        pytest.param(("failed",), (), "cancelled", "异常", 0, id="cancel-before-retry"),
    ],
)
async def test_hsr_daily_count_and_account_status_after_retries(
    monkeypatch,
    isolated_app_paths,
    tmp_path,
    rewards_outcomes,
    weekly_outcomes,
    game_stop,
    expected_status,
    expected_proxy_times,
):
    script_config = await activate_config(
        HSRConfig(
            Game={"Enabled": game_stop is not None},
            Run={"RunTimesLimit": 2},
        )
    )
    user_id = script_config.UserData.add(
        HSRUserConfig, payload={"Info": {"Name": "Test user", "RemainedDay": -1}}
    )
    await script_config.UserData.commit()
    user_config = script_config.UserData[user_id]
    original_date = user_config.Data.LastProxyDate
    script_id = uuid.uuid4()
    monkeypatch.setattr(Config, "ScriptConfig", {script_id: script_config})
    root, script, user = await create_runtime_tree(
        script_id=str(script_id), user_id=str(user_id)
    )
    manager = HSRManager(script)
    if game_stop is not None:
        game_path = tmp_path / "StarRail.exe"
        game_path.touch()
        old_process_running = True
        window_visible = True

        async def stop_game():
            nonlocal old_process_running, window_visible
            if game_stop == "cancelled":
                raise asyncio.CancelledError
            if window_visible or game_stop in (
                "blocked",
                "before_next",
                "before_weekly",
            ):
                # 退出期间窗口先消失，绑定适配器仍能找到旧进程。
                window_visible = False
                raise RuntimeError("无法确认游戏进程已经关闭")
            old_process_running = False

        async def start_game(*_args, **_kwargs):
            nonlocal window_visible
            if old_process_running:
                raise RuntimeError("无法同时管理多个进程")
            window_visible = True

        start_process = AsyncMock(side_effect=start_game)
        manager._runtime.game_process_manager = SimpleNamespace(
            kill=stop_game, clear=AsyncMock(), open_process=start_process
        )
        for module in ("AutoProxy", "tools.account_switch"):
            monkeypatch.setattr(
                f"app.task.HSR.{module}.has_process_window",
                AsyncMock(side_effect=lambda *_args: window_visible),
            )
        monkeypatch.setattr(
            "app.task.HSR.tools.account_switch.client_executable_path",
            lambda _config: game_path,
        )
        monkeypatch.setattr("app.task.HSR.AutoProxy.HSR_GAME_READY_DELAY_SECONDS", 0)

    task = HSRAutoProxyTask(
        script_info=script,
        script_config=script_config,
        user_config=script_config.UserData,
        user_item=user,
        runtime=manager._runtime,
        prepare_m7a_config=AsyncMock(),
    )
    if game_stop is not None:
        monkeypatch.setattr(
            task._account_switcher, "_wait_after_game_process_detected", AsyncMock()
        )
        monkeypatch.setattr(
            task._account_switcher, "_wait_for_game_process_after_launch", AsyncMock()
        )

    def scripted_module(*, phase, key, outcomes):
        results = iter(outcomes)

        async def run():
            outcome = next(results)
            if outcome == "bad_config":
                raise FileNotFoundError("三月七 config.yaml 不存在")
            return SimpleNamespace(
                success=outcome == "success",
                error="" if outcome == "silent" else "外部脚本执行失败",
            )

        return HSRRunItem(
            user_name=user.name,
            user_id=str(user_id),
            phase=phase,
            module_key=key,
            module_name=key,
            script="M7A",
            description="三月七执行结果",
            run=run,
        )

    queue = [
        scripted_module(phase="daily", key="Daily", outcomes=("success",)),
        scripted_module(phase="daily", key="ReceiveRewards", outcomes=rewards_outcomes),
    ]
    if game_stop == "before_next":
        queue.append(scripted_module(phase="daily", key="Rerun", outcomes=("success",)))
    if weekly_outcomes:
        queue.append(
            scripted_module(
                phase="weekly", key="DivergentUniverse", outcomes=weekly_outcomes
            )
        )
    monkeypatch.setattr(task, "_build_user_queue", lambda **_kwargs: queue)

    failure = None
    try:
        if game_stop == "cancelled":
            with pytest.raises(asyncio.CancelledError):
                await task.main_task()
        elif expected_status == "异常":
            with pytest.raises(RuntimeError) as failure:
                await task.main_task()
        else:
            await task.main_task()
    finally:
        await task.callbacks.drain()

    await manager._apply_completion_writebacks()
    assert user.status == expected_status
    assert user_config.Data.ProxyTimes == expected_proxy_times
    assert (user_config.Data.LastProxyDate != original_date) is bool(
        expected_proxy_times
    )
    if failure is not None and rewards_outcomes == ("bad_config",):
        assert "已尝试 1 次，不可补跑" in str(failure.value)
        assert "三月七 config.yaml 不存在" in str(failure.value)
    if game_stop == "delayed":
        start_process.assert_awaited_once_with(game_path, cwd=game_path.parent)
    elif game_stop == "blocked":
        assert failure is not None
        assert "无法确认游戏进程已经关闭" in str(failure.value)
        start_process.assert_not_awaited()

    manager.finalize_completion_details(script)
    await root.set_state(
        status="cancelled"
        if game_stop == "cancelled"
        else "success"
        if expected_status == "完成"
        else "error"
    )
    summary = root.compute_result()
    assert "Daily（三月七）：完成" in summary
    if game_stop == "blocked":
        # 环境故障中断了补跑。显示上次失败的模块和中断原因，不捏造最终状态。
        assert "HSR 账号任务部分失败：ReceiveRewards" in summary
        assert "无法确认游戏进程已经关闭" in summary
        assert queue[1].attempts == 1
        assert (
            "ReceiveRewards（三月七）：上次尝试失败，补跑未执行，外部脚本执行失败"
            in summary
        )
    elif game_stop == "cancelled":
        assert "任务被用户手动中止" in summary
        assert "ReceiveRewards（三月七）：" not in summary
        assert queue[1].attempts == 1
        start_process.assert_not_awaited()
    else:
        assert summary.count("ReceiveRewards（三月七）：") == 1
    if rewards_outcomes == ("bad_config",):
        assert "ReceiveRewards（三月七）：失败，三月七 config.yaml 不存在" in summary
    elif rewards_outcomes[-1] == "success" and game_stop != "blocked":
        assert "ReceiveRewards（三月七）：完成" in summary
        assert "ReceiveRewards（三月七）：失败" not in summary
    if rewards_outcomes == ("silent", "silent"):
        assert "ReceiveRewards（三月七）：失败，未知错误" in summary
    if weekly_outcomes == ("failed", "failed"):
        assert "DivergentUniverse（三月七）：失败，外部脚本执行失败" in summary

    notify = AsyncMock()
    monkeypatch.setattr("app.task.HSR.AutoProxy.Notify.push_statistics_report", notify)
    await task._push_user_statistics_notification()
    text = notify.await_args.kwargs["payload"].text
    assert "模块执行情况：" in text
    if game_stop == "blocked":
        assert "无法确认游戏进程已经关闭" in text
        assert (
            "ReceiveRewards（三月七）：上次尝试失败，补跑未执行，外部脚本执行失败"
            in text
        )
    if game_stop in ("before_next", "before_weekly"):
        assert [item.attempts for item in queue] == [1, 1, 0]
        for report in (summary, text):
            assert "无法确认游戏进程已经关闭" in report
            assert "ReceiveRewards（三月七）：失败，外部脚本执行失败" in report
            assert f"{queue[-1].module_key}（三月七）：未执行" in report
    if game_stop == "cancelled":
        assert "任务被用户手动中止" in text
        assert "ReceiveRewards（三月七）：" not in text
    for detail in user._completion_details:
        assert detail in text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("daily_errors", "weekly_error"),
    [
        (["登录界面未出现"], None),
        (["登录界面未出现", "登录超时"], None),
        (["登录界面未出现", ""], "周常登录失败"),
        (["登录界面未出现", ""], ""),
    ],
)
async def test_hsr_two_phase_login_summary(
    monkeypatch, isolated_app_paths, tmp_path, daily_errors, weekly_error
):
    config = await activate_config(
        HSRConfig(Game={"Enabled": False}, Run={"RunTimesLimit": len(daily_errors)})
    )
    uid = config.UserData.add(
        HSRUserConfig, payload={"Info": {"Name": "Test user", "RemainedDay": -1}}
    )
    await config.UserData.commit()
    script_id = uuid.uuid4()
    monkeypatch.setattr(Config, "ScriptConfig", {script_id: config})
    root, script, user = await create_runtime_tree(
        script_id=str(script_id), user_id=str(uid)
    )
    manager = HSRManager(script)
    task = HSRAutoProxyTask(
        script_info=script,
        script_config=config,
        user_config=config.UserData,
        user_item=user,
        runtime=manager._runtime,
        prepare_m7a_config=AsyncMock(),
    )

    # 使用真实队列构建与重试逻辑，分别在日常和到期周常之前创建 StartGame。
    (tmp_path / "SRA-cli.exe").touch()
    monkeypatch.setattr(
        "app.task.HSR.AutoProxy.resolve_script_path",
        lambda _config, engine: str(tmp_path) if engine == "SRA" else "",
    )
    monkeypatch.setattr(
        task, "_resolve_weekly_skip", lambda *_a, **_k: (False, "", True)
    )
    errors = [*daily_errors, *([] if weekly_error is None else [weekly_error])]
    login = AsyncMock(
        side_effect=[SimpleNamespace(success=not err, error=err) for err in errors]
    )
    monkeypatch.setattr(task._account_switcher, "run_start_game", login)
    external = {
        phase: AsyncMock(return_value=SimpleNamespace(success=True))
        for phase in ("daily", "weekly")
    }

    def phase_items(*, phase, **_kwargs):
        return [
            HSRRunItem(
                user_name=user.name,
                user_id=str(uid),
                phase=phase,
                module_key=phase,
                module_name=phase,
                script="M7A",
                description=phase,
                run=external[phase],
            )
        ]

    monkeypatch.setattr(task, "_build_phase_items", phase_items)
    try:
        if errors[-1]:
            with pytest.raises(RuntimeError, match=errors[-1]):
                await task.main_task()
        else:
            await task.main_task()
    finally:
        await task.callbacks.drain()

    assert [call.kwargs["module_key"] for call in login.await_args_list] == [
        *["daily_StartGame"] * len(daily_errors),
        *(["weekly_StartGame"] if weekly_error is not None else []),
    ]
    manager.finalize_completion_details(script)
    await root.set_state(status="error" if errors[-1] else "success")
    summary = root.compute_result()
    notify = AsyncMock()
    monkeypatch.setattr("app.task.HSR.AutoProxy.Notify.push_statistics_report", notify)
    await task._push_user_statistics_notification()
    for report in (summary, notify.await_args.kwargs["payload"].text):
        if errors[-1]:
            assert f"SRA 登录/切号（SRA）：失败，{errors[-1]}" in report
        assert "SRA 登录/切号（SRA）：未执行" not in report
        for phase, ran in (
            ("daily", weekly_error is not None),
            ("weekly", weekly_error == ""),
        ):
            assert external[phase].await_count == int(ran)
            assert f"{phase}（三月七）：{'完成' if ran else '未执行'}" in report
        if len(daily_errors) > 1:
            assert daily_errors[0] not in report


@pytest.mark.asyncio
async def test_hsr_summary_only_shows_recorded_outcomes_for_this_account():
    root, script, user = await create_runtime_tree()
    manager = HSRManager(script)
    await root.set_state(status="cancelled")
    await user.set_state(status="已取消")
    manager.finalize_completion_details(script)
    assert "模块执行情况：" not in root.compute_result()

    for uid, key, outcome, reason in (
        (user.user_id, "委托", "completed", ""),
        (user.user_id, "本周奖励", "incomplete", "脚本未返回周奖励结果"),
        (user.user_id, "活动", "skipped", "计划已关闭"),
        ("another-account", "其他账号的模块", "failed", "不可串号"),
    ):
        manager._runtime.record_module_result(
            HSRModuleResult(uid, uid, key, key, "SRA", outcome, reason)
        )
    manager.finalize_completion_details(script)
    summary = root.compute_result()
    assert "委托（SRA）：完成" in summary
    assert "本周奖励（SRA）：未完成，脚本未返回周奖励结果" in summary
    assert "活动（SRA）：跳过，计划已关闭" in summary
    assert "其他账号" not in summary
    assert "：失败" not in summary
