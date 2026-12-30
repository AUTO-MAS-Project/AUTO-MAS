"""云终末地网页版使用 MaaEnd 自带外壳，不依赖本地客户端。"""

import json
import shutil
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from app.models.config import MaaEndConfig, MaaEndUserConfig
from app.models.task import LogRecord
from app.services.common.maa_capture import capture_adb, capture_win32
from app.task.MaaEnd import AutoProxy as auto_proxy
from app.task.MaaEnd import manager as maaend_manager
from app.task.MaaEnd.resource_loader import MaaEndResourceLoader
from tests.runtime_support import RuntimeStub as SimpleNamespace
from tests.runtime_support import create_runtime_tree

LOGIN_MESSAGE = '<span style="color: red;">网页版尚未登录</span>'


def _write_maaend(root: Path) -> None:
    tasks = {
        "DailyRewards": ["Win32-Front", "CloudWeb"],
        "SeizeDeliveryJobs": ["Win32-Front"],
        "AccountSwitch": ["Win32-Front"],
        "CloseGamePC": ["Win32-Front"],
        "CloseGameCloudWeb": ["CloudWeb"],
    }
    files = {
        "MaaEnd.exe": "",
        "interface.json": {
            "name": "MaaEnd",
            "version": "v3.7.1",
            "languages": {"zh_cn": "zh_cn.json"},
            "controller": [
                {"name": "Win32-Front", "type": "Win32"},
                {"name": "CloudWeb", "type": "Win32"},
            ],
            "resource": [{"name": "官服", "path": ["./resource"]}],
            "import": ["tasks/all.json", "tasks/pc.json", "tasks/web.json"],
        },
        "zh_cn.json": {
            "task.SceneManager.focus.color_match_failed_prefix": "颜色失败",
            "task.SceneManager.focus.cloud_web_login_required": LOGIN_MESSAGE,
        },
        "tasks/all.json": {
            "task": [
                {"name": name, "label": name, "entry": name, "controller": controllers}
                for name, controllers in tasks.items()
            ]
        },
        "tasks/pc.json": {
            "pretask": {"name": "LaunchGamePC", "controller": ["Win32-Front"]}
        },
        "tasks/web.json": {
            "pretask": {"name": "LaunchCloudWeb", "controller": ["CloudWeb"]}
        },
        "config/mxu-MaaEnd.json": {
            "settings": {"language": "zh-CN"},
            "lastActiveInstanceId": "automas",
            "instances": [
                {
                    "id": "automas",
                    "name": "AUTO-MAS",
                    "controllerName": "Win32-Front",
                    "savedDevice": {"windowName": "Endfield"},
                    "tasks": [
                        {
                            "id": name,
                            "taskName": name,
                            "enabled": True,
                            "optionValues": {},
                        }
                        for name in (
                            "__MXU_PRETASK__LaunchGamePC",
                            "DailyRewards",
                            "SeizeDeliveryJobs",
                            "CloseGamePC",
                        )
                    ],
                }
            ],
        },
    }
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            content if isinstance(content, str) else json.dumps(content),
            encoding="utf-8",
        )


@pytest_asyncio.fixture
async def proxy(tmp_path, monkeypatch, isolated_app_paths):
    # 脚本路径不能位于 MAS 工作目录内。
    app_dir = tmp_path / "mas"
    app_dir.mkdir()
    monkeypatch.chdir(app_dir)
    root = tmp_path / "MaaEnd"
    _write_maaend(root)
    notices = AsyncMock()
    monkeypatch.setattr(auto_proxy.Publisher, "send", notices)
    config = MaaEndConfig(Info={"Path": root}, Game={"ControllerType": "CloudWeb"})
    await config.activate()
    uid = config.UserData.add(
        MaaEndUserConfig, payload={"Info": {"IfQuickConfig": False}}
    )
    await config.UserData.commit()
    _, script, user = await create_runtime_tree(
        script_id=str(config.uid), user_id=str(uid)
    )
    script._manager_controls_users = True
    await script.set_current_index(0)
    task = auto_proxy.AutoProxyTask(
        script_info=script,
        script_config=config,
        user_config=config.UserData,
        emulator_manager=None,
        capture_adb=capture_adb,
        capture_win32=capture_win32,
    )
    await task.prepare()
    source = app_dir / "data" / str(config.uid) / "Default/ConfigFile"
    shutil.copytree(root / "config", source)
    task.maaend_config_file = source / "mxu-MaaEnd.json"
    task.notices = notices
    task.test_user = user
    return task


async def _written_instance(proxy) -> dict:
    await proxy.set_maaend(None)
    path = proxy.maaend_root_path / "config/mxu-MaaEnd.json"
    return json.loads(path.read_text(encoding="utf-8"))["instances"][0]


@pytest.mark.asyncio
async def test_cloud_web_is_launched_and_closed_by_maaend(proxy):
    instance = await _written_instance(proxy)
    tasks = {task["taskName"]: task["enabled"] for task in instance["tasks"]}

    assert instance["controllerName"] == "CloudWeb"
    # 残留的本地窗口名会让 MXU 找不到网页外壳。
    assert "savedDevice" not in instance
    assert list(tasks)[0] == "__MXU_PRETASK__LaunchCloudWeb"
    assert list(tasks)[-1] == "CloseGameCloudWeb"
    assert tasks == {
        "__MXU_PRETASK__LaunchCloudWeb": True,
        "__MXU_PRETASK__LaunchGamePC": False,
        "DailyRewards": True,
        "SeizeDeliveryJobs": False,
        "CloseGamePC": False,
        "CloseGameCloudWeb": True,
    }


@pytest.mark.asyncio
async def test_unsupported_tasks_are_reported_once_and_not_retried(proxy):
    await proxy.set_maaend(None)
    assert proxy.task_dict == {"DailyRewards": {"DailyRewards": True}}
    await proxy.set_maaend(None)

    messages = [call.kwargs["data"].message for call in proxy.notices.await_args_list]
    assert len(messages) == 1
    assert "SeizeDeliveryJobs" in messages[0]
    assert "CloseGamePC" not in messages[0]


@pytest.mark.asyncio
async def test_local_client_config_is_unchanged(proxy):
    proxy.script_config.Game.ControllerType = "Win32-Front"
    await proxy.script_config.commit()
    instance = await _written_instance(proxy)
    tasks = {task["taskName"]: task["enabled"] for task in instance["tasks"]}

    assert instance["savedDevice"] == {"windowName": "Endfield"}
    assert "__MXU_PRETASK__LaunchCloudWeb" not in tasks
    assert "CloseGameCloudWeb" not in tasks
    assert tasks["SeizeDeliveryJobs"] and tasks["CloseGamePC"]
    assert proxy.notices.await_count == 0


@pytest.mark.asyncio
async def test_cleanup_only_closes_the_web_shell(proxy, monkeypatch):
    kill = AsyncMock()
    monkeypatch.setattr(auto_proxy.process, "kill_process", kill)
    await proxy.kill_game_process()
    kill.assert_awaited_once_with(
        proxy.maaend_root_path / "cloud-shell/maaend-cloud.exe"
    )


@pytest.mark.asyncio
async def test_missing_login_stops_retrying(proxy):
    await proxy.set_maaend(None)
    now = datetime.now().astimezone()
    proxy.cur_user_log = await proxy.test_user.add_log_record(
        now, LogRecord(phase="Routine")
    )
    await proxy.check_log([f"[2026-12-30 10:00:00.000] {LOGIN_MESSAGE}\n"], now)
    assert "尚未登录" in proxy.cur_user_log.status
    assert proxy.retryable is False


@pytest.mark.parametrize(
    ("controller", "expected"),
    [("CloudWeb", "Pass"), ("Win32-Front", "未完成游戏配置")],
)
@pytest.mark.asyncio
async def test_only_local_client_requires_game_path(
    proxy, monkeypatch, controller, expected
):
    proxy.script_config.Game.ControllerType = controller
    await proxy.script_config.commit()
    script_id = proxy.script_info.script_id
    monkeypatch.setattr(
        maaend_manager,
        "Config",
        SimpleNamespace(ScriptConfig={proxy.script_config.uid: proxy.script_config}),
    )
    task = maaend_manager.MaaEndManager.__new__(maaend_manager.MaaEndManager)
    task.__dict__.update(
        script_info=SimpleNamespace(script_id=script_id),
        task_info=SimpleNamespace(mode="AutoProxy"),
        maintenance=False,
    )
    assert (await task.check()).startswith(expected)


def test_tasks_without_controller_limit_support_every_controller(tmp_path):
    _write_maaend(tmp_path)
    path = tmp_path / "tasks/all.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["task"][0]["controller"]
    path.write_text(json.dumps(data), encoding="utf-8")
    loader = MaaEndResourceLoader.get_cached(tmp_path, force_reload=True)
    assert loader.task_supports_controller("DailyRewards", "CloudWeb")
    assert not loader.task_supports_controller("SeizeDeliveryJobs", "CloudWeb")
