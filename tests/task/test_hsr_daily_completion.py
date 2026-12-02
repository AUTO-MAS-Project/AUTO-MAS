import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core import Config
from app.models.config import HSRConfig, HSRUserConfig
from app.models.task import TaskItem, TaskScriptItem, TaskUserItem
from app.task.HSR.AutoProxy import HSRAutoProxyTask
from app.task.HSR.manager import HSRManager
from app.task.HSR.tools.run_model import HSRRunItem
from tests.config_support import activate_config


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
        pytest.param(
            ("failed", "success"), (), "delayed", "完成", 1, id="delayed-game-stop"
        ),
        pytest.param(("failed",), (), "blocked", "异常", 0, id="blocked-game-stop"),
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
        HSRConfig(Game={"Enabled": game_stop is not None}, Run={"RunTimesLimit": 2})
    )
    user_id = script_config.UserData.add(
        HSRUserConfig, payload={"Info": {"Name": "Test user", "RemainedDay": -1}}
    )
    await script_config.UserData.commit()
    user_config = script_config.UserData[user_id]
    original_date = user_config.Data.LastProxyDate
    script_id = uuid.uuid4()
    monkeypatch.setattr(Config, "ScriptConfig", {script_id: script_config})
    root = TaskItem()
    await root.activate()
    script_key = root.scripts.add(
        TaskScriptItem, payload={"info": {"script_id": str(script_id), "name": "HSR"}}
    )
    await root.scripts.commit()
    script = root.scripts[script_key]
    user_key = script.users.add(
        TaskUserItem, payload={"info": {"user_id": str(user_id), "name": "Test user"}}
    )
    await script.users.commit()
    await root.set_current_index(0)
    user = script.users[user_key]
    manager = HSRManager(script)
    if game_stop is not None:
        game_path = tmp_path / "StarRail.exe"
        game_path.touch()
        old_process_running = True
        old_process_tracked = True
        kill_calls = 0

        async def kill_game(_path):
            nonlocal old_process_running, kill_calls
            kill_calls += 1
            if kill_calls == 1 or game_stop == "blocked":
                # 进程树终止后只等 1 秒，慢退出的游戏仍会被判为存活。
                raise TimeoutError("任务进程树强制终止后仍有进程存活")
            old_process_running = False
            return True

        async def clear_tracking():
            nonlocal old_process_tracked
            old_process_tracked = False

        async def start_game(*_args, **_kwargs):
            if old_process_tracked:
                raise RuntimeError("无法同时管理多个进程")

        start_process = AsyncMock(side_effect=start_game)
        manager._runtime.game_process_manager = SimpleNamespace(
            clear=AsyncMock(side_effect=clear_tracking), open_process=start_process
        )
        monkeypatch.setattr(
            "app.task.HSR.AutoProxy.process", SimpleNamespace(kill_process=kill_game)
        )
        for module in ("AutoProxy", "tools.account_switch"):
            monkeypatch.setattr(
                f"app.task.HSR.{module}.is_process_running",
                lambda *_args: old_process_running,
            )
            monkeypatch.setattr(
                f"app.task.HSR.{module}.resolve_game_executable_path",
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
                success=outcome == "success", error="外部脚本执行失败"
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
    if weekly_outcomes:
        queue.append(
            scripted_module(
                phase="weekly", key="DivergentUniverse", outcomes=weekly_outcomes
            )
        )
    monkeypatch.setattr(task, "_build_user_queue", lambda **_kwargs: queue)

    failure = None
    try:
        if expected_status == "异常":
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
        assert "任务进程树强制终止后仍有进程存活" in str(failure.value)
        start_process.assert_not_awaited()
