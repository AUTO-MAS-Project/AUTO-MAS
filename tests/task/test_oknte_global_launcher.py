import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from app.task.OkNte.AutoProxy import AutoProxyTask, _load_nte_launcher_path, process
from app.task.OkNte.tools import launcher_start
from app.task.OkNte.tools.launcher_start import _action_items, _find_text

regions = pytest.mark.parametrize(
    "shell,subdir,window",
    [
        ("NTELauncher.exe", "NTELauncher", "NTEGame.exe"),
        ("NTEGlobalLauncher.exe", "NTEGlobal", "NTEGlobalGame.exe"),
        ("NTETWLauncher.exe", "NTETW", "NTETWGame.exe"),
    ],
    ids=["CN", "Global", "TW"],
)


def test_launcher_action_area_excludes_update_news():
    items = [
        ("1.4版本『祷歌为谁而诵』更新", (171, 914, 334, 26)),
        ("安装游戏", (1643, 940, 120, 30)),
    ]
    assert _find_text(items, ("更新",)) is not None  # 修复前会把新闻当按钮
    assert _find_text(_action_items(items), ("更新",)) is None
    assert _find_text(_action_items(items), ("安装游戏",)) == (1643, 940, 120, 30)
    assert _find_text(
        _action_items([("开始更新", (1642, 940, 121, 31))]), ("更新",)
    ) == (
        1642,
        940,
        121,
        31,
    )


@regions
@pytest.mark.parametrize("layout", ["Client", "hd/Client"])
def test_launcher_from_legacy_client(tmp_path: Path, shell, subdir, window, layout):
    root = tmp_path / "Neverness To Everness"
    client = root / layout / "HTGame.exe"
    client.parent.mkdir(parents=True)
    client.touch()
    launcher = root / shell
    launcher.touch()
    proxy = SimpleNamespace(
        script_config=SimpleNamespace(Game=SimpleNamespace(Path=client)),
        script_config_path=tmp_path,
    )
    assert AutoProxyTask._resolve_launcher_path(proxy) == launcher
    inner = root / subdir / window
    inner.parent.mkdir()
    inner.touch()
    assert AutoProxyTask._resolve_launcher_path(proxy) == inner


def test_manually_selected_launcher_is_used(tmp_path: Path):
    launcher = tmp_path / "CustomLauncher.exe"
    launcher.touch()
    proxy = SimpleNamespace(
        script_config=SimpleNamespace(Game=SimpleNamespace(Path=launcher)),
        script_config_path=tmp_path,
    )
    assert AutoProxyTask._resolve_launcher_path(proxy) == launcher


@regions
@pytest.mark.parametrize("nested", [False, True])
def test_launcher_window_path_for_installation(
    tmp_path: Path, nested: bool, shell, subdir, window
):
    window_dir = tmp_path / subdir
    launcher = (window_dir if nested else tmp_path) / shell
    assert launcher_start.launcher_process_paths(launcher) == (
        launcher,
        window_dir / window,
    )


@regions
def test_load_launcher_path(tmp_path: Path, shell, subdir, window):
    config = tmp_path / "LauncherTask.json"
    for path in (tmp_path / shell.lower(), tmp_path / subdir / window):
        config.write_text(json.dumps({"Launcher Path": str(path)}), encoding="utf-8")
        assert _load_nte_launcher_path(config) == path


def test_reject_invalid_launcher_path(tmp_path: Path):
    config = tmp_path / "LauncherTask.json"
    for path in (
        Path("NTELauncher.exe"),
        tmp_path / "NTEGlobal/NTEGame.exe",
        tmp_path / "Custom.exe",
    ):
        config.write_text(json.dumps({"Launcher Path": str(path)}), encoding="utf-8")
        assert _load_nte_launcher_path(config) is None


@pytest.mark.skipif(
    not launcher_start.IS_WINDOWS, reason="启动器窗口枚举仅支持 Windows"
)
def test_launcher_window_matches_selected_installation(tmp_path: Path, monkeypatch):
    selected = tmp_path / "selected" / "NTEGlobalLauncher.exe"
    selected_window = selected.parent / "NTEGlobal" / "NTEGlobalGame.exe"
    other_window = tmp_path / "other" / "NTEGlobal" / "NTEGlobalGame.exe"
    paths = {1: other_window, 2: selected_window}
    monkeypatch.setattr(
        launcher_start.win32gui,
        "EnumWindows",
        lambda cb, _: [cb(i, None) for i in paths],
    )
    monkeypatch.setattr(launcher_start.win32gui, "IsWindowVisible", lambda _: True)
    monkeypatch.setattr(
        launcher_start.win32process, "GetWindowThreadProcessId", lambda hwnd: (0, hwnd)
    )
    monkeypatch.setattr(
        launcher_start, "_window_area", lambda hwnd: 100 if hwnd == 1 else 1
    )
    monkeypatch.setattr(
        launcher_start.psutil,
        "Process",
        lambda pid: SimpleNamespace(
            name=lambda: "nteglobalgame.exe", exe=lambda: str(paths[pid])
        ),
    )

    assert launcher_start._wait_launcher_hwnd(selected, timeout=1) == 2


@regions
@pytest.mark.parametrize("has_mas_launcher", [True, False])
@pytest.mark.asyncio
async def test_cleanup_uses_mas_launcher_not_script_config(
    tmp_path: Path, monkeypatch, has_mas_launcher: bool, shell, subdir, window
):
    launcher = tmp_path / shell
    launcher.touch()
    window_process = tmp_path / subdir / window
    window_process.parent.mkdir()
    window_process.touch()
    other = tmp_path / "Neverness To Everness" / "NTELauncher" / "NTEGame.exe"
    other.parent.mkdir(parents=True)
    other.touch()
    script_config = tmp_path / "LauncherTask.json"
    script_config.write_text(
        json.dumps({"Launcher Path": str(other)}), encoding="utf-8"
    )
    proxy = object.__new__(AutoProxyTask)
    proxy.script_config = SimpleNamespace(
        Game=SimpleNamespace(
            Enabled=True, Type="Client", Path=launcher if has_mas_launcher else None
        )
    )
    proxy.script_config_path = script_config
    proxy.oknte_process_manager = SimpleNamespace(
        kill=AsyncMock(), cleanup_executables=Mock(return_value=[])
    )
    kill_process = AsyncMock(return_value=True)
    monkeypatch.setattr(process, "kill_process", kill_process)

    await proxy.kill_managed_process(kill_game=False)

    if has_mas_launcher:
        assert kill_process.await_args_list == [
            call(launcher, kill_tree=False),
            call(window_process, kill_tree=False),
        ]
    else:
        kill_process.assert_not_awaited()


@pytest.mark.asyncio
async def test_close_game_also_closes_native_launcher_without_game_management(
    tmp_path: Path, monkeypatch
):
    launcher = tmp_path / "Neverness To Everness" / "NTELauncher" / "NTEGame.exe"
    launcher.parent.mkdir(parents=True)
    launcher.touch()
    config = tmp_path / "LauncherTask.json"
    config.write_text(json.dumps({"Launcher Path": str(launcher)}), encoding="utf-8")
    proxy = object.__new__(AutoProxyTask)
    proxy.script_config = SimpleNamespace(
        Game=SimpleNamespace(Enabled=False, Type="Client", Path=None)
    )
    proxy.script_config_path = config
    proxy.game_manager = None
    proxy.oknte_process_manager = SimpleNamespace(
        kill=AsyncMock(), cleanup_executables=Mock(return_value=[])
    )
    kill_process = AsyncMock(return_value=True)
    kill_game = AsyncMock(return_value=0)
    monkeypatch.setattr(process, "kill_process", kill_process)
    monkeypatch.setattr("app.task.OkNte.AutoProxy.kill_pids_by_name", kill_game)

    await proxy.kill_managed_process(kill_game=True)

    kill_game.assert_awaited_once_with("HTGame.exe")
    assert kill_process.await_args_list == [call(launcher, kill_tree=False)]


@pytest.mark.parametrize("window_name", ["NTEGlobalGame.exe", "NTETWGame.exe"])
def test_legacy_ntelauncher_dir_still_recognized(tmp_path: Path, window_name: str):
    root = tmp_path / "Neverness To Everness"
    client = root / "Client" / "HTGame.exe"
    client.parent.mkdir(parents=True)
    client.touch()
    legacy = root / "NTELauncher" / window_name
    legacy.parent.mkdir()
    legacy.touch()
    proxy = SimpleNamespace(
        script_config=SimpleNamespace(Game=SimpleNamespace(Path=client)),
        script_config_path=tmp_path,
    )
    assert AutoProxyTask._resolve_launcher_path(proxy) == legacy

    config = tmp_path / "LauncherTask.json"
    config.write_text(json.dumps({"Launcher Path": str(legacy)}), encoding="utf-8")
    assert _load_nte_launcher_path(config) == legacy
