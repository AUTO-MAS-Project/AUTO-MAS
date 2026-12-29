"""任务结束后是否关闭游戏与启动总开关解耦。"""

import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.models.task import TaskMode
from app.task.client import ClientProcess
from app.task.general import AutoProxy
from app.task.general.AutoProxy import AutoProxyTask
from app.task.general.manager import GeneralManager
from app.utils import ProcessInfo
from tests.support.scheduler import create_runtime_tree
from tests.support.scheduler import scheduler as scheduler

GAME_NAME = "game.exe"


def _prepare_script_paths(tmp_path, script):
    for name in ("script.exe", "config.ini"):
        (tmp_path / name).touch()
    script.Script.ScriptPath = tmp_path / "script.exe"
    script.Script.ConfigPath = tmp_path / "config.ini"
    script.Script.LogPath = tmp_path / "run.log"


def _shorten_sleep(monkeypatch):
    sleep = asyncio.sleep

    async def fast_sleep(delay):
        await sleep(min(delay, 0.01))

    monkeypatch.setattr(asyncio, "sleep", fast_sleep)


async def _build_url_task(
    scheduler,
    isolated_app_paths,
    tmp_path,
    monkeypatch,
    *,
    enabled: bool,
    close_on_finish: bool,
    run_times: int = 1,
):
    """走 GeneralManager.prepare 的真实准备入口，得到 URL 模式的游戏进程管理器。"""

    _, scripts, _, sid = scheduler
    script = scripts[sid]
    exe = tmp_path / "script.exe"
    config_path = tmp_path / "config.ini"
    exe.touch()
    config_path.touch()
    log = tmp_path / "run.log"
    script.Script.ScriptPath = exe
    script.Script.ConfigPath = config_path
    script.Script.LogPath = log
    script.Script.LogPathFormat = ""
    script.Script.LogTimeFormat = "%Y-%m-%d %H:%M:%S.%f"
    script.Script.LogTimeEnd = 26
    script.Script.SuccessLog = "DONE"
    script.Script.ErrorLog = "FAIL"
    script.Script.UpdateConfigMode = "Never"
    script.Run.RunTimesLimit = run_times
    script.Game.Type = "URL"
    script.Game.URL = "game://launch" if enabled else ""
    script.Game.ProcessName = GAME_NAME
    script.Game.Enabled = enabled
    script.Game.CloseOnFinish = close_on_finish
    await script.commit()

    first = next(iter(script.UserData.values()))
    _root, script_item, _user = await create_runtime_tree(
        script_id=str(sid), user_id=str(first.uid)
    )
    monkeypatch.chdir(isolated_app_paths.work_path)
    manager = GeneralManager(script_item)
    assert await manager.check() == "Pass"
    config = await manager.prepare()
    await script_item.set_current_index(0)
    proxy = AutoProxyTask(
        script_item,
        config,
        script.UserData,
        getattr(manager, "game_process_manager", None),
    )
    await proxy.prepare()
    return proxy, log


def _install_process_fakes(monkeypatch, log_path, *, lines, reopen_pid=None):
    """接管脚本启动与进程收尾，记录游戏是否被关闭、目标进程是否被确认。

    与真实 ProcessManager 一致：搜索命中后设置 target_process，kill 只关闭已跟踪的
    进程并清空跟踪；reopen_pid 用来模拟关闭后用户又打开了另一个同名实例。
    """

    killed: list[object] = []
    search_calls: list[tuple[ProcessInfo, dict]] = []
    started: list[tuple[str, int]] = []
    closed_pids: list[int] = []
    scanned = [4321]

    async def launch(manager, path, *args, **kwargs):
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")
        log_path.write_text("".join(f"{stamp} {line}\n" for line in lines))

    async def open_protocol(manager, url, target, *args, **kwargs):
        started.append(("protocol", scanned[0]))
        manager.target_process = SimpleNamespace(pid=scanned[0])

    async def kill(manager):
        if manager.target_process is None:
            return
        killed.append(manager)
        closed_pids.append(manager.target_process.pid)
        manager.target_process = None
        if reopen_pid is not None:
            scanned[0] = reopen_pid

    async def search(
        manager, target, *, timeout_seconds=60.0, min_create_time=None, owned=True
    ):
        search_calls.append(
            (
                target,
                {
                    "timeout_seconds": timeout_seconds,
                    "min_create_time": min_create_time,
                    "owned": owned,
                },
            )
        )
        manager.target_process = SimpleNamespace(pid=target.pid)

    monkeypatch.setattr(AutoProxy.ProcessManager, "open_process", launch)
    monkeypatch.setattr(AutoProxy.ProcessManager, "open_protocol", open_protocol)
    monkeypatch.setattr(AutoProxy.ProcessManager, "kill", kill)
    monkeypatch.setattr(AutoProxy.ProcessManager, "search_process", search)
    monkeypatch.setattr(
        AutoProxy,
        "iter_scoped_process_info",
        lambda attributes, current_session_only=False: iter(
            [
                (
                    SimpleNamespace(pid=scanned[0]),
                    {"name": GAME_NAME, "create_time": 100.0},
                )
            ]
        ),
    )
    monkeypatch.setattr(AutoProxy, "stop_previous_script", AsyncMock())
    monkeypatch.setattr(AutoProxy.process, "kill_process", AsyncMock())
    return killed, search_calls, started, closed_pids


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("enabled", "url", "process_name", "passes"),
    [
        (False, "", GAME_NAME, True),
        (False, "", "", False),
        (True, "", GAME_NAME, False),
        (True, "game://launch", "", False),
        (True, "game://launch", GAME_NAME, True),
    ],
)
async def test_url_check_requires_launch_link_only_for_startup(
    scheduler, tmp_path, enabled, url, process_name, passes
):
    _, scripts, _, sid = scheduler
    script = scripts[sid]
    _prepare_script_paths(tmp_path, script)
    script.Game.Type = "URL"
    script.Game.Enabled = enabled
    script.Game.CloseOnFinish = True
    script.Game.URL = url
    script.Game.ProcessName = process_name
    await script.commit()
    _root, script_item, _user = await create_runtime_tree(script_id=str(sid))
    result = await GeneralManager(script_item).check()
    assert (result == "Pass") is passes, result


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [TaskMode.SCRIPT_CONFIG, TaskMode.SCRIPT_VIEW])
async def test_config_without_game_binding_can_open(
    scheduler, tmp_path, isolated_app_paths, monkeypatch, mode
):
    _, scripts, _, sid = scheduler
    script = scripts[sid]
    _prepare_script_paths(tmp_path, script)
    script.Game.Type = "Emulator"
    script.Game.Enabled = False
    script.Game.CloseOnFinish = True
    await script.commit()
    root, script_item, _ = await create_runtime_tree(script_id=str(sid))
    root.info.mode = mode
    await root.commit()
    monkeypatch.chdir(isolated_app_paths.work_path)
    provider = AsyncMock(side_effect=AssertionError("查看或编辑配置不应连接模拟器"))
    manager = GeneralManager(script_item, device_provider=provider)
    assert await manager.check() == "Pass"
    assert await manager.prepare() is script
    provider.assert_not_awaited()


@pytest.mark.asyncio
async def test_check_requires_game_setup_when_only_close_on_finish_enabled(
    scheduler, tmp_path
):
    _, scripts, _, sid = scheduler
    script = scripts[sid]
    _prepare_script_paths(tmp_path, script)
    script.Game.Type = "Emulator"
    script.Game.Enabled = False
    script.Game.CloseOnFinish = True
    await script.commit()
    _root, script_item, _user = await create_runtime_tree(script_id=str(sid))
    manager = GeneralManager(script_item)
    assert await manager.check() == "未完成模拟器配置, 请检查托管配置中的模拟器设置！"

    script.Game.CloseOnFinish = False
    await script.commit()
    assert await manager.check() == "Pass"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("enabled", "close_on_finish", "closes"),
    [
        (False, True, True),
        (True, False, False),
        (False, False, False),
    ],
)
async def test_prepare_prepares_url_cleanup_target_by_close_on_finish(
    scheduler,
    isolated_app_paths,
    tmp_path,
    monkeypatch,
    enabled,
    close_on_finish,
    closes,
):
    proxy, log = await _build_url_task(
        scheduler,
        isolated_app_paths,
        tmp_path,
        monkeypatch,
        enabled=enabled,
        close_on_finish=close_on_finish,
    )
    killed, search_calls, _started, _closed_pids = _install_process_fakes(
        monkeypatch, log, lines=[]
    )

    if enabled or close_on_finish:
        assert isinstance(proxy.game_manager, ClientProcess)
    else:
        assert proxy.game_manager is None

    await proxy.kill_managed_process()

    if closes:
        assert search_calls == [
            (
                ProcessInfo(pid=4321, name=GAME_NAME),
                {
                    "timeout_seconds": 1,
                    "min_create_time": 100.0,
                    "owned": False,
                },
            )
        ]
        assert proxy.game_manager in killed
    else:
        assert search_calls == []
        if proxy.game_manager is not None:
            assert proxy.game_manager not in killed


@pytest.mark.asyncio
async def test_close_only_url_closes_preexisting_game_once_after_success(
    scheduler, isolated_app_paths, tmp_path, monkeypatch
):
    proxy, log = await _build_url_task(
        scheduler,
        isolated_app_paths,
        tmp_path,
        monkeypatch,
        enabled=False,
        close_on_finish=True,
    )
    killed, search_calls, started, _closed_pids = _install_process_fakes(
        monkeypatch, log, lines=["DONE"]
    )
    monkeypatch.setattr(AutoProxy, "Notify", AsyncMock())
    monkeypatch.setattr(AutoProxy, "History", AsyncMock())
    _shorten_sleep(monkeypatch)

    await proxy.main_task()

    assert started == []
    assert killed == []

    await proxy.final_task()

    assert len(search_calls) == 1
    assert killed.count(proxy.game_manager) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("enabled", "after_attempts", "after_final"),
    [
        (False, 0, 1),
        (True, 2, 2),
    ],
)
async def test_close_on_finish_game_closed_only_at_final_cleanup(
    scheduler,
    isolated_app_paths,
    tmp_path,
    monkeypatch,
    enabled,
    after_attempts,
    after_final,
):
    proxy, log = await _build_url_task(
        scheduler,
        isolated_app_paths,
        tmp_path,
        monkeypatch,
        enabled=enabled,
        close_on_finish=True,
        run_times=2,
    )
    killed, _search_calls, _started, _closed_pids = _install_process_fakes(
        monkeypatch, log, lines=["FAIL"]
    )
    monkeypatch.setattr(AutoProxy, "has_process_window", AsyncMock(return_value=False))
    monkeypatch.setattr(AutoProxy, "wait_process_window_ready", AsyncMock())
    monkeypatch.setattr(AutoProxy, "Notify", AsyncMock())
    monkeypatch.setattr(AutoProxy, "History", AsyncMock())
    _shorten_sleep(monkeypatch)

    await proxy.main_task()

    assert killed.count(proxy.game_manager) == after_attempts

    await proxy.final_task()

    assert killed.count(proxy.game_manager) == after_final


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("enabled", "after_attempts", "final_searches"),
    [
        (False, 0, [4321]),
        (True, 1, []),
    ],
)
async def test_reopened_game_is_not_adopted_again_at_final_cleanup(
    scheduler,
    isolated_app_paths,
    tmp_path,
    monkeypatch,
    enabled,
    after_attempts,
    final_searches,
):
    """成功收尾后用户重开同名游戏，最终结算不能再次认领并关闭新实例。"""

    proxy, log = await _build_url_task(
        scheduler,
        isolated_app_paths,
        tmp_path,
        monkeypatch,
        enabled=enabled,
        close_on_finish=True,
    )
    killed, search_calls, started, closed_pids = _install_process_fakes(
        monkeypatch, log, lines=["DONE"], reopen_pid=9999
    )
    monkeypatch.setattr(AutoProxy, "has_process_window", AsyncMock(return_value=False))
    monkeypatch.setattr(AutoProxy, "wait_process_window_ready", AsyncMock())
    monkeypatch.setattr(AutoProxy, "Notify", AsyncMock())
    monkeypatch.setattr(AutoProxy, "History", AsyncMock())
    _shorten_sleep(monkeypatch)

    await proxy.main_task()

    assert killed.count(proxy.game_manager) == after_attempts
    assert search_calls == []
    assert started == ([("protocol", 4321)] if after_attempts else [])

    await proxy.final_task()

    assert killed.count(proxy.game_manager) == 1
    assert closed_pids == [4321]
    assert [call[0].pid for call in search_calls] == final_searches
