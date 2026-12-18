"""异环启动器与实际客户端的路径、进程边界。"""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from app.task.OkNte import AutoProxy as proxy
from app.task.OkNte.tools import launcher_start

REGIONS = (
    ("NTELauncher.exe", "NTELauncher", "NTEGame.exe"),
    ("NTEGlobalLauncher.exe", "NTEGlobal", "NTEGlobalGame.exe"),
    ("NTETWLauncher.exe", "NTETW", "NTETWGame.exe"),
)


@pytest.fixture
def task(tmp_path, monkeypatch):
    config = SimpleNamespace(
        Info=SimpleNamespace(RootPath=tmp_path),
        Script=SimpleNamespace(
            ScriptPath=tmp_path / "script.exe", LogPath=tmp_path, ConfigPath=tmp_path
        ),
        Game=SimpleNamespace(Enabled=True, Type="Client", LaunchBeforeTask=True),
        client=tmp_path / "Custom.exe",
        launcher=tmp_path / "explicit.exe",
    )
    config.Script.ScriptPath.touch()
    monkeypatch.setattr(proxy, "client_executable_path", lambda owner: owner.client)
    monkeypatch.setattr(proxy, "client_launcher_path", lambda owner: owner.launcher)
    task = SimpleNamespace(
        script_config=config,
        script_config_path=tmp_path,
        cur_user_config=SimpleNamespace(
            Info=SimpleNamespace(PlanMode="Fixed", RemainedDay=1)
        ),
        task_info=SimpleNamespace(is_queue_task=False),
        game_manager=object(),
        plan_active=True,
        native_base=False,
        _reset_daily_proxy_count=AsyncMock(),
        _push_dispatch_log=AsyncMock(),
        _note_launch_arguments_skipped=AsyncMock(),
    )
    resolve = proxy.AutoProxyTask._resolve_launcher_path
    task._resolve_launcher_path = resolve.__get__(task)
    return task


@pytest.mark.parametrize(("shell", "folder", "window"), REGIONS)
@pytest.mark.asyncio
async def test_launcher_processes(tmp_path, task, monkeypatch, shell, folder, window):
    entry = tmp_path / shell.upper()
    inner = tmp_path / folder / window
    nested = inner.parent / shell
    assert launcher_start.launcher_process_paths(entry) == (entry, inner)
    assert launcher_start.launcher_process_paths(nested) == (nested, inner)
    kill = AsyncMock()
    monkeypatch.setattr(proxy.process, "kill_process", kill)
    inner.parent.mkdir()
    for path, targets in [(entry, [entry, inner]), (inner, [inner])]:
        path.touch()
        task.script_config.launcher = path
        (tmp_path / "LauncherTask.json").write_text(
            json.dumps({"Launcher Path": str(path)}), encoding="utf-8"
        )
        assert proxy._load_nte_launcher_path(tmp_path) == path
        await proxy.AutoProxyTask._kill_launcher_process(
            task, use_script_fallback=False
        )
        assert kill.await_args_list == [
            call(target, kill_tree=False) for target in targets
        ]
        kill.reset_mock()


@pytest.mark.parametrize(("shell", "folder", "window"), REGIONS)
@pytest.mark.parametrize("layout", ["Client", "hd/Client"])
def test_launcher_priority(tmp_path, task, shell, folder, window, layout):
    client = tmp_path / layout / "bin/Custom.exe"
    client.parent.mkdir(parents=True)
    client.touch()
    task.script_config.client = client
    entry = tmp_path / shell
    entry.touch()
    assert task._resolve_launcher_path() == entry
    inner = tmp_path / folder / window
    inner.parent.mkdir()
    inner.touch()
    assert task._resolve_launcher_path() == inner
    task.script_config.launcher.touch()
    assert task._resolve_launcher_path() == task.script_config.launcher


@pytest.mark.parametrize(
    "name", [exe for shell, _, window in REGIONS for exe in (shell, window)]
)
@pytest.mark.asyncio
async def test_launcher_cannot_be_client(task, name):
    task.script_config.client = task.script_config.client.with_name(name.lower())
    assert "不能填异环启动器" in await proxy.AutoProxyTask.check(task)
    with pytest.raises(RuntimeError, match="不能填异环启动器"):
        await proxy.AutoProxyTask._mas_launch_game_before_task(task)


@pytest.mark.asyncio
async def test_custom_client(task, monkeypatch):
    client = task.script_config.client
    client.touch()
    task.script_config.launcher.touch()
    monkeypatch.setattr(proxy, "task_argument", lambda *_: "daily")
    running = AsyncMock(return_value=True)
    monkeypatch.setattr(proxy, "has_process_window", running)
    assert await proxy.AutoProxyTask.check(task) == "Pass"
    await proxy.AutoProxyTask._mas_launch_game_before_task(task)
    running.assert_awaited_with("Custom.exe", exe=str(client))

    find = Mock(return_value=42)
    monkeypatch.setattr(launcher_start, "_find_process_hwnd", find)
    assert launcher_start._find_game_hwnd(client) == 42
    find.assert_called_with("Custom.exe", exe_path=client)
    launcher_start._find_game_hwnd()
    find.assert_called_with("HTGame.exe", exe_path=None)


@pytest.mark.parametrize("window_name", ["NTEGlobalGame.exe", "NTETWGame.exe"])
def test_legacy_ntelauncher_dir_still_recognized(tmp_path, task, window_name):
    client = tmp_path / "Client/WindowsNoEditor/HT/Binaries/Win64/HTGame.exe"
    client.parent.mkdir(parents=True)
    client.touch()
    legacy = tmp_path / "NTELauncher" / window_name
    legacy.parent.mkdir()
    legacy.touch()
    task.script_config.client = client
    assert task._resolve_launcher_path(use_script_fallback=False) == legacy

    config = tmp_path / "LauncherTask.json"
    config.write_text(json.dumps({"Launcher Path": str(legacy)}), encoding="utf-8")
    assert proxy._load_nte_launcher_path(config) == legacy


@pytest.mark.asyncio
async def test_same_path_direct_launch_does_not_kill_game_on_cleanup(
    tmp_path, task, monkeypatch
):
    client = tmp_path / "hd/Client/WindowsNoEditor/HT/Binaries/Win64/HTGame.exe"
    client.parent.mkdir(parents=True)
    client.touch()
    task.script_config.client = client
    task.script_config.launcher = client
    task.oknte_process_manager = SimpleNamespace(
        kill=AsyncMock(),
        cleanup_executables=Mock(return_value=[]),
        confirm_stopped=AsyncMock(return_value=True),
    )
    task._kill_oknte_process = proxy.AutoProxyTask._kill_oknte_process.__get__(task)
    task._kill_launcher_process = proxy.AutoProxyTask._kill_launcher_process.__get__(
        task
    )
    kill = AsyncMock(return_value=True)
    monkeypatch.setattr(proxy.process, "kill_process", kill)

    assert task._resolve_launcher_path(use_script_fallback=False) is None
    await proxy.AutoProxyTask.kill_managed_process(task, kill_game=False)
    kill.assert_not_awaited()

    launcher = tmp_path / "NTELauncher/NTEGame.exe"
    launcher.parent.mkdir()
    launcher.touch()
    assert task._resolve_launcher_path(use_script_fallback=False) == launcher
    await proxy.AutoProxyTask.kill_managed_process(task, kill_game=False)
    assert kill.await_args_list == [call(launcher, kill_tree=False)]
