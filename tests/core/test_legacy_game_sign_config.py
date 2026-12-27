"""旧版 GameSign 设置与账号在宿主移除社区后仍可供 SignFlow 首次迁移。"""

import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from app.config import ConfigCollection
from app.core.config.upgrade import upgrade_json_configs
from app.models.config.tools import GameSignAccountGroup, ToolsConfig
from app.utils import io as config_io


def _run_config_script(profile: Path, code: str) -> None:
    source_root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=profile,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={
            **os.environ,
            "PYTHONPATH": str(source_root),
            "PYTHONIOENCODING": "utf-8",
            "AUTO_MAS_ENV": "development",
            "AUTO_MAS_SUPERVISED": "1",
        },
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _seed_current_data_version(profile: Path) -> None:
    (profile / "data").mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(profile / "data" / "data.db")) as database:
        database.execute("CREATE TABLE version(v text)")
        database.execute("INSERT INTO version VALUES ('v2.4')")
        database.commit()


def test_legacy_game_sign_switches_survive_host_startup(tmp_path):
    """旧版 tools.yaml 的签到开关跨宿主启动与落盘保留，但不再出现在宿主 API。"""
    _seed_current_data_version(tmp_path)
    config = tmp_path / "config"
    config.mkdir()
    config_io.write_file(
        config / "tools.yaml",
        {
            "GameSign": {
                "ActivityEnabled": True,
                "AutoStart": False,
                "Enabled": False,
                "LastSignDate": "2026-01-02",
                "NotifyEnabled": False,
                "RunOnStartup": True,
            }
        },
    )
    start = """
import asyncio
from app.config import config_manager
from app.core import Config

async def run():
    await Config.check_data()
    sign = Config.ToolsConfig.GameSign
    assert sign is not None
    assert sign.Enabled is False
    assert sign.NotifyEnabled is False
    assert sign.RunOnStartup is True
    api = Config.ToolsConfig.model_dump(context={'audience': 'api'})
    assert 'GameSign' not in api
    assert 'LegacyGameSign' not in api
    await config_manager.flush()

asyncio.run(run())
"""
    _run_config_script(tmp_path, start)
    saved = config_io.read_dict_file(config / "tools.yaml")
    assert saved["LegacyGameSign"]["LegacyPresent"] is True
    assert saved["LegacyGameSign"]["Enabled"] is False
    assert saved["LegacyGameSign"]["NotifyEnabled"] is False
    assert saved["LegacyGameSign"]["RunOnStartup"] is True
    assert "GameSign" not in saved

    # 升级落盘后再次启动，旧开关仍可被稍后启用的 SignFlow 读取。
    _run_config_script(
        tmp_path,
        """
import asyncio
from app.core import Config

async def run():
    await Config.check_data()
    sign = Config.ToolsConfig.GameSign
    assert sign is not None
    assert sign.Enabled is False
    assert sign.NotifyEnabled is False
    assert sign.RunOnStartup is True

asyncio.run(run())
""",
    )


def test_legacy_game_sign_accounts_load_for_plugin_migration(tmp_path):
    """旧版独立账号 YAML 仍可被宿主加载，供 SignFlow 迁移后删除旧配置。"""
    _seed_current_data_version(tmp_path)
    config = tmp_path / "config"
    config.mkdir()
    account_uid = "0f6f1e36-3c3f-4a5e-9c8a-5f5a3f6d1b21"
    config_io.write_file(
        config / "game_sign_accounts.yaml",
        {
            "order": [{"uid": account_uid, "type": "GameSignAccountGroup"}],
            "data": {
                account_uid: {
                    "GameSignAccount": {
                        "Name": "旧账号",
                        "Enabled": True,
                        "LastSignDate": "2026-01-02",
                    }
                }
            },
        },
    )
    _run_config_script(
        tmp_path,
        """
import asyncio
from app.config import config_manager
from app.core import Config

async def run():
    await Config.check_data()
    accounts = Config.ToolsConfig.GameSign_Accounts
    entries = list(accounts.items())
    assert len(entries) == 1
    uid, entry = entries[0]
    assert str(uid) == '0f6f1e36-3c3f-4a5e-9c8a-5f5a3f6d1b21'
    assert entry.GameSignAccount.Name == '旧账号'
    assert entry.GameSignAccount.Enabled is True
    await config_manager.flush()

asyncio.run(run())
""",
    )
    saved = config_io.read_dict_file(config / "game_sign_accounts.yaml")
    assert saved["order"] == [{"uid": account_uid, "type": "GameSignAccountGroup"}]
    assert saved["data"][account_uid]["GameSignAccount"]["Name"] == "旧账号"


def test_embedded_game_sign_accounts_convert_from_legacy_json(tmp_path):
    """早期 JSON 配置内嵌在 ToolsConfig 的账号一并迁入独立账号文件。"""
    config = tmp_path / "config"
    account_uid = "82d5f0bc-1e3d-4a9a-a1a8-4d5e6f7a8b9c"
    config_io.write_file(
        config / "ToolsConfig.json",
        {
            "GameSign": {
                "Enabled": False,
                "NotifyEnabled": True,
                "RunOnStartup": False,
                "LastSignDate": "2026-01-02",
            },
            "SubConfigsInfo": {
                "GameSign_Accounts": {
                    "instances": [{"uid": account_uid, "type": "GameSignAccountGroup"}],
                    account_uid: {
                        "GameSignAccount": {
                            "Name": "内嵌旧账号",
                            "Enabled": True,
                            "LastSignDate": "2026-01-02",
                        }
                    },
                }
            },
        },
    )
    nodes = {
        "setting": object(),
        "EmulatorConfig": object(),
        "PlanConfig": object(),
        "ScriptConfig": object(),
        "QueueConfig": object(),
        "ToolsConfig": ToolsConfig.build(),
        "GameSignAccounts": ConfigCollection[GameSignAccountGroup].build(
            [GameSignAccountGroup]
        ),
    }
    prepared = {
        key: {}
        for key in (
            "setting",
            "EmulatorConfig",
            "PlanConfig",
            "ScriptConfig",
            "QueueConfig",
        )
    }
    upgrade_json_configs(config, nodes, prepared_documents=prepared)

    accounts = config_io.read_dict_file(config / "game_sign_accounts.yaml")
    assert accounts["order"] == [{"uid": account_uid, "type": "GameSignAccountGroup"}]
    account = accounts["data"][account_uid]["GameSignAccount"]
    assert account["Name"] == "内嵌旧账号"
    assert account["Enabled"] is True

    tools = config_io.read_dict_file(config / "tools.yaml")
    assert tools["LegacyGameSign"]["LegacyPresent"] is True
    assert tools["LegacyGameSign"]["Enabled"] is False
    assert tools["LegacyGameSign"]["NotifyEnabled"] is True
    assert tools["LegacyGameSign"]["RunOnStartup"] is False
    assert "GameSign" not in tools


def test_legacy_game_sign_available_when_plugins_initialize(tmp_path):
    """插件启用回调首次接管前，旧签到开关与账号已可读取。"""
    _seed_current_data_version(tmp_path)
    config = tmp_path / "config"
    config.mkdir()
    account_uid = "0f6f1e36-3c3f-4a5e-9c8a-5f5a3f6d1b21"
    config_io.write_file(
        config / "tools.yaml",
        {
            "GameSign": {
                "Enabled": False,
                "NotifyEnabled": False,
                "RunOnStartup": True,
                "LastSignDate": "2026-01-02",
            }
        },
    )
    config_io.write_file(
        config / "game_sign_accounts.yaml",
        {
            "order": [{"uid": account_uid, "type": "GameSignAccountGroup"}],
            "data": {
                account_uid: {
                    "GameSignAccount": {
                        "Name": "旧账号",
                        "Enabled": True,
                    }
                }
            },
        },
    )
    script = """
import asyncio
from app.core import Config

async def run():
    called = False

    async def prepare():
        nonlocal called
        called = True
        sign = Config.ToolsConfig.GameSign
        assert sign is not None
        assert sign.Enabled is False
        assert sign.NotifyEnabled is False
        assert sign.RunOnStartup is True
        accounts = list(Config.ToolsConfig.GameSign_Accounts.items())
        assert len(accounts) == 1
        assert accounts[0][1].GameSignAccount.Name == '旧账号'

    await Config.check_data(prepare_plugins=prepare)
    assert called

asyncio.run(run())
"""
    _run_config_script(tmp_path, script)


def test_community_handoff_only_enables_requested_features():
    from types import SimpleNamespace

    from app.core.config.upgrade import _legacy_community_plugins

    old = SimpleNamespace(Enabled=False, ActivityEnabled=True)
    account = SimpleNamespace(Enabled=True, MiyousheToken="", SklandToken="")
    disabled = {}
    config = SimpleNamespace(
        ToolsConfig=SimpleNamespace(
            GameSign=old,
            GameSign_Accounts={"one": SimpleNamespace(GameSignAccount=account)},
        ),
        plugin_registry=SimpleNamespace(by_name=disabled.get),
    )
    assert _legacy_community_plugins(config) == {}
    account.SklandToken = "fixture"
    assert _legacy_community_plugins(config) == {
        "signflow": "auto-mas-signflow",
        "signflow_notes": "auto-mas-signflow-notes",
    }
    account.Enabled = False
    assert _legacy_community_plugins(config) == {}
    old.Enabled = True
    assert _legacy_community_plugins(config) == {"signflow": "auto-mas-signflow"}
    account.Enabled = True
    opted_out = SimpleNamespace(
        info=SimpleNamespace(enabled=False, auto_registered=False)
    )
    disabled["signflow_notes"] = opted_out
    assert _legacy_community_plugins(config) == {"signflow": "auto-mas-signflow"}
    disabled["signflow"] = opted_out
    assert _legacy_community_plugins(config) == {}
