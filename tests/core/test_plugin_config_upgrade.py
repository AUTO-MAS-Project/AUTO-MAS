"""主程序插件化升级的来源识别、配置迁移与重试语义。"""

import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from app.core.config.upgrade import (
    _prepare_active_documents,
    backup_legacy_adapter_users,
    backup_legacy_baah,
    backup_legacy_general_documents,
    backup_legacy_maafw_documents,
    backup_legacy_zzzod_users,
    legacy_tool_settings,
    migrate_account_webhooks,
    migrate_tool_settings,
    prepare_plugin_documents,
    required_adapter_plugins,
    required_host_libraries,
    retire_baah_plans,
)
from app.utils import io as config_io


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize(
    "kind",
    [
        "MaaConfig",
        "SrcConfig",
        "WhimboxConfig",
        "BetterGIConfig",
        "OkwwConfig",
        "OkNteConfig",
        "BAAHConfig",
        "ZzzOdConfig",
    ],
)
@pytest.mark.parametrize("group", ["run", "Run"])
def test_tool_upgrade_recovers_from_legacy_settings_after_retry(
    tmp_path, enabled, kind, group
):
    """旧设置根被重写后仍可恢复工具，已有开关优先，不影响其他托管。"""
    settings = tmp_path / "setting.yaml"
    tools = tmp_path / "plugin_tools.yaml"
    scripts = tmp_path / "scripts.yaml"
    config_io.write_file(
        settings,
        {
            "Replay": {"Enabled": enabled, "Port": 4477, "Password": "DPAPI:old"},
            "Display": {
                "IfEnableVirtualDisplay": enabled,
                "VirtualDisplayMode": "1920x1080@30",
            },
        },
    )
    first, second, other = (str(uuid4()) for _ in range(3))
    config_io.write_file(
        scripts,
        {
            "order": [
                {"uid": first, "type": kind},
                {"uid": second, "type": kind},
                {"uid": other, "type": "GeneralConfig"},
            ],
            "data": {
                first: {"Run": {"RunTimesLimit": 6}},
                second: {group: {"failure_replay_enabled": False}},
                other: {},
            },
        },
    )
    source = legacy_tool_settings(tmp_path, backup_dir=tmp_path / "backup/migrations")
    config_io.write_file(settings, {"History": {"VideoStorageLimitMiB": 1234}})
    migrate_tool_settings(
        tmp_path,
        legacy_tool_settings(tmp_path, backup_dir=tmp_path / "backup/migrations"),
    )
    doc = config_io.read_dict_file(tools)
    obs, display = [doc["data"][item["uid"]] for item in doc["order"]]
    assert obs["replay"] == {"enabled": enabled, "port": 4477, "password": "DPAPI:old"}
    assert display["display"] == {"auto_attach": enabled, "refresh": "30 Hz"}
    obs["replay"].update(enabled=False, password="", port=4466)
    config_io.write_file(tools, doc)
    migrate_tool_settings(tmp_path, source)
    assert config_io.read_dict_file(tools) == doc
    data = config_io.read_dict_file(scripts)["data"]
    assert data[first]["Run"]["RunTimesLimit"] == 6
    assert data[first].get("run", {}).get("failure_replay_enabled", False) is enabled
    assert data[second][group]["failure_replay_enabled"] is False
    assert "failure_replay_enabled" not in data[second].get(
        "run" if group == "Run" else "Run", {}
    )
    assert data[other] == {}


def test_default_tool_settings_do_not_require_plugins(tmp_path):
    config_io.write_file(
        tmp_path / "setting.yaml",
        {
            "Replay": {"Enabled": False, "Port": 4455, "Password": ""},
            "Display": {
                "IfEnableVirtualDisplay": False,
                "VirtualDisplayMode": "1920x1080@60",
            },
        },
    )
    assert (
        legacy_tool_settings(tmp_path, backup_dir=tmp_path / "backup/migrations") == {}
    )


@pytest.mark.parametrize(
    "kind", ["Maa", "Src", "Whimbox", "BetterGI", "Okww", "OkNte", "BAAH", "ZzzOd"]
)
def test_account_webhook_upgrade_only_removes_empty_shadow(tmp_path, kind):
    """旧账号有重复集合时保留实际数据，重试不覆盖备份或用户的新选择。"""
    sid, first, second, hook = (str(uuid4()) for _ in range(4))
    old = {
        "order": [{"uid": hook, "type": "Webhook"}],
        "data": {hook: {"Info": {"Name": "旧通知"}}},
    }
    current = {
        "order": old["order"],
        "data": {hook: {"Info": {"Name": "已编辑的通知"}}},
    }
    users = {
        "order": [{"uid": uid, "type": f"{kind}UserConfig"} for uid in (first, second)],
        "data": {
            first: {
                "Notify_CustomWebhooks": old,
                "custom_webhooks": {"order": [], "data": {}},
            },
            second: {"Notify_CustomWebhooks": old, "custom_webhooks": current},
        },
    }
    path = tmp_path / "scripts.yaml"
    config_io.write_file(
        path,
        {
            "order": [{"uid": sid, "type": f"{kind}Config"}],
            "data": {sid: {"users": users}},
        },
    )
    original = path.read_bytes()
    migrate_account_webhooks(tmp_path, backup_dir=tmp_path / "backup/migrations")
    migrated = config_io.read_dict_file(path)["data"][sid]["users"]["data"]
    assert migrated[first] == {"Notify_CustomWebhooks": old}
    assert migrated[second] == users["data"][second]
    once = path.read_bytes()
    migrate_account_webhooks(tmp_path, backup_dir=tmp_path / "backup/migrations")
    assert path.read_bytes() == once
    assert (
        tmp_path / "backup/migrations/legacy-json/v2.3-webhooks/scripts.yaml"
    ).read_bytes() == original


@pytest.mark.parametrize(
    ("config_type", "name", "package"),
    [
        ("GeneralConfig", "general_adapter", "auto-mas-general-adapter"),
        ("WhimboxConfig", "whimbox_adapter", "auto-mas-whimbox-adapter"),
        ("BetterGIConfig", "bettergi_adapter", "auto-mas-bettergi-adapter"),
        ("SrcConfig", "src_adapter", "auto-mas-src-adapter"),
        ("BAAHConfig", "baah_adapter", "auto-mas-baah-adapter"),
        ("SRAConfig", "sra_adapter", "auto-mas-sra-adapter"),
        ("M7AConfig", "m7a_adapter", "auto-mas-m7a-adapter"),
        ("OkApConfig", "okap_adapter", "auto-mas-okap-adapter"),
        ("OkwwConfig", "okww_adapter", "auto-mas-okww-adapter"),
        ("OkwwPlanConfig", "okww_adapter", "auto-mas-okww-adapter"),
        ("ZzzOdConfig", "zzzod_adapter", "auto-mas-zzzod-adapter"),
        ("MaaFWConfig", "maafw_adapter", "auto-mas-maafw-adapter"),
        ("M9AConfig", "m9a_adapter", "auto-mas-m9a-adapter"),
        ("MSSConfig", "mss_adapter", "auto-mas-mss-adapter"),
        ("MSSPlanConfig", "mss_adapter", "auto-mas-mss-adapter"),
        ("MaaEndConfig", "maaend_adapter", "auto-mas-maaend-adapter"),
        ("MaaEndPlanConfig", "maaend_adapter", "auto-mas-maaend-adapter"),
        ("OkNteConfig", "oknte_adapter", "auto-mas-oknte-adapter"),
        ("OkNtePlanConfig", "oknte_adapter", "auto-mas-oknte-adapter"),
    ],
)
def test_upgrade_detects_only_collection_types(tmp_path, config_type, name, package):
    """旧托管和计划的真实索引触发安装，普通业务字符串不触发。"""
    path = tmp_path / (
        "plans.yaml" if config_type.endswith("PlanConfig") else "scripts.yaml"
    )
    config_io.write_file(path, {"order": [{"uid": str(uuid4()), "type": config_type}]})
    assert required_adapter_plugins(tmp_path) == {name: package}
    if config_type in {"MaaEndConfig", "OkNteConfig"}:
        assert required_host_libraries(tmp_path) == []
    config_io.write_file(path, {"order": [], "notes": config_type})
    assert required_adapter_plugins(tmp_path) == {}


def test_general_directory_upgrade_needs_adapter_before_creating_entries(tmp_path):
    """旧分目录还没有集合索引，转换时就要有插件类型。"""
    script = tmp_path / "GeneralConfig" / "demo" / "config.json"
    script.parent.mkdir(parents=True)
    script.write_text("{}", encoding="utf-8")
    assert required_adapter_plugins(tmp_path) == {
        "general_adapter": "auto-mas-general-adapter"
    }


@pytest.mark.parametrize(
    ("stem", "kind"),
    [
        ("scripts", "GeneralConfig"),
        ("plans", "UniversalPlanConfig"),
    ],
)
@pytest.mark.parametrize("body", [{}, {"Info": {"Name": "首次升级"}, "info": {}}])
def test_general_backup_follows_current_documents_and_preserves_first_original(
    tmp_path, stem, kind, body
):
    uid = str(uuid4())
    index = [{"uid": uid, "type": kind}]
    active = tmp_path / f"{stem}.yaml"
    old = tmp_path / ("ScriptConfig.json" if stem == "scripts" else "PlanConfig.json")
    # 已经写入新版配置，旧 JSON 副本和兼容分身字段都不应触发再次安装。
    config_io.write_file(old, {"instances": index, uid: {"Info": {"Name": "旧存档"}}})
    current = {"info": {"name": "已接手"}}
    if stem == "scripts":
        current.update(
            {"Run": {"ExecutionSession": "main"}, "run": {"proxy_times_limit": 0}}
        )
    config_io.write_file(active, {"order": index, "data": {uid: current}})
    assert not backup_legacy_general_documents(tmp_path, backup_dir=tmp_path / "backup")
    assert not (tmp_path / "backup" / "legacy-general-plugin").exists()
    original = {"order": index, "data": {uid: body}}
    config_io.write_file(active, original)
    raw = active.read_bytes()
    assert backup_legacy_general_documents(tmp_path, backup_dir=tmp_path / "backup")
    assert not (tmp_path / "backup" / "legacy-general-plugin" / old.name).exists()
    config_io.write_file(
        active, {"order": index, "data": {uid: {"Info": {"Name": "失败后重试"}}}}
    )
    assert backup_legacy_general_documents(tmp_path, backup_dir=tmp_path / "backup")
    assert (
        tmp_path / "backup" / "legacy-general-plugin" / active.name
    ).read_bytes() == raw


def test_general_legacy_json_backup_needs_no_yaml(tmp_path):
    uid = str(uuid4())
    path = tmp_path / "ScriptConfig.json"
    config_io.write_file(
        path,
        {
            "instances": [{"uid": uid, "type": "GeneralConfig"}],
            uid: {"Info": {"Name": "旧托管"}},
        },
    )
    assert backup_legacy_general_documents(tmp_path, backup_dir=tmp_path / "backup")
    assert (
        tmp_path / "backup" / "legacy-general-plugin" / path.name
    ).read_bytes() == path.read_bytes()


def test_retired_general_plan_alone_does_not_require_an_adapter(tmp_path):
    uid = str(uuid4())
    config_io.write_file(
        tmp_path / "plans.yaml",
        {"order": [{"uid": uid, "type": "UniversalPlanConfig"}], "data": {uid: {}}},
    )
    assert required_adapter_plugins(tmp_path) == {}


def test_legacy_hsr_paths_do_not_request_retired_engines(tmp_path):
    """旧星铁托管升级直接丢弃；只有新版 SRA/M7A 托管才需要对应插件。"""
    first, second, third = str(uuid4()), str(uuid4()), str(uuid4())
    path = tmp_path / "ScriptConfig.json"
    document = {
        "instances": [
            {"uid": first, "type": "HSRConfig"},
            {"uid": second, "type": "M7AConfig"},
            {"uid": third, "type": "SRAConfig"},
        ],
        first: {"Info": {"M7APath": "M7A", "SRAPath": "SRA"}},
        second: {},
        third: {},
    }
    config_io.write_file(path, document)
    before = path.read_bytes()
    assert required_adapter_plugins(tmp_path) == {
        "m7a_adapter": "auto-mas-m7a-adapter",
        "sra_adapter": "auto-mas-sra-adapter",
    }
    assert path.read_bytes() == before

    config_io.write_file(
        path,
        {
            "instances": [{"uid": first, "type": "HSRConfig"}],
            first: {"Info": {"M7APath": "M7A", "SRAPath": "SRA"}},
        },
    )
    assert required_adapter_plugins(tmp_path) == {}


@pytest.mark.parametrize(
    ("adapter", "config_type"), [("src", "SrcConfig"), ("bettergi", "BetterGIConfig")]
)
def test_adapter_backup_preserves_original_even_without_indexed_body(
    tmp_path, adapter, config_type
):
    path = tmp_path / "scripts.yaml"
    sid = str(uuid4())
    config_io.write_file(
        path, {"order": [{"uid": sid, "type": config_type}], "data": {}}
    )
    original = path.read_bytes()
    backup_legacy_adapter_users(tmp_path, adapter, config_type)
    config_io.write_file(
        path,
        {"order": [{"uid": sid, "type": config_type}], "data": {sid: {"users": {}}}},
    )
    backup_legacy_adapter_users(tmp_path, adapter, config_type)
    assert (tmp_path / f"legacy-{adapter}-plugin" / path.name).read_bytes() == original


@pytest.mark.parametrize(
    ("filename", "config_type"),
    [("scripts.yaml", "M9AConfig"), ("plans.yaml", "MSSPlanConfig")],
)
def test_maafw_backup_preserves_first_original(tmp_path, filename, config_type):
    """MFW 一族首次接手前按字节备份，重试不覆盖；别的类型不备份。"""
    path = tmp_path / filename
    sid = str(uuid4())
    config_io.write_file(path, {"order": [{"uid": sid, "type": "OkwwConfig"}]})
    backup_legacy_maafw_documents(tmp_path)
    assert not (tmp_path / "legacy-maafw-plugin").exists()
    config_io.write_file(
        path, {"order": [{"uid": sid, "type": config_type}], "data": {sid: {}}}
    )
    original = path.read_bytes()
    backup_legacy_maafw_documents(tmp_path)
    config_io.write_file(
        path,
        {"order": [{"uid": sid, "type": config_type}], "data": {sid: {"users": {}}}},
    )
    backup_legacy_maafw_documents(tmp_path)
    assert (tmp_path / "legacy-maafw-plugin" / filename).read_bytes() == original


@pytest.mark.parametrize("legacy", [{}, {"UserData": {}}])
def test_zzzod_backup_only_archives_pre_plugin_index(tmp_path, legacy):
    path = tmp_path / "scripts.yaml"
    backup = tmp_path / "legacy-zzzod-plugin" / path.name
    sid = str(uuid4())
    order = [{"uid": sid, "type": "ZzzOdConfig"}]
    config_io.write_file(path, {"order": order, "data": {sid: {"users": {}}}})
    backup_legacy_zzzod_users(tmp_path)
    assert not backup.exists()

    config_io.write_file(path, {"order": order, "data": {sid: legacy}})
    original = path.read_bytes()
    backup_legacy_zzzod_users(tmp_path)
    assert backup.read_bytes() == original


@pytest.mark.parametrize("legacy_account", [{"Info": {"Name": "旧账号"}}, None])
def test_baah_backup_only_for_legacy_or_missing_records(tmp_path, legacy_account):
    path = tmp_path / "scripts.yaml"
    database = tmp_path / "history.db"
    backup = tmp_path / "legacy-baah-plugin"
    sid, uid, old_uid = (str(uuid4()) for _ in range(3))
    users = {
        "order": [{"uid": uid, "type": "BAAHUserConfig"}],
        "data": {uid: {"Info": {"Name": "新账号"}, "info": {}}},
    }
    scripts = {
        "order": [{"uid": sid, "type": "BAAHConfig"}],
        "data": {sid: {"Info": {"Name": "BAAH"}, "info": {}, "UserData": users}},
    }
    config_io.write_file(path, scripts)
    backup_legacy_baah(tmp_path, database)
    assert not backup.exists()

    users["order"].append({"uid": old_uid, "type": "BAAHUserConfig"})
    if legacy_account is not None:
        users["data"][old_uid] = legacy_account
    config_io.write_file(path, scripts)
    original = path.read_bytes()
    backup_legacy_baah(tmp_path, database)
    assert (backup / path.name).read_bytes() == original


def test_okww_offline_upgrade_keeps_original_files_and_backup(tmp_path):
    """升级所需插件缺失时中止启动，同时保留 Okww 原计划和同一版本的升级备份。"""
    source_root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            r"""
import asyncio
import sqlite3
from contextlib import closing
from uuid import uuid4

from app.core import Config
from app.core.business_readiness import BusinessStartupError
from app.utils import io

sid, uid = str(uuid4()), str(uuid4())
general = str(uuid4())
queue, queued = str(uuid4()), str(uuid4())
version = "v2.2"
original_script = {"UserData": {
    "order": [{"uid": uid, "type": "OkwwUserConfig"}],
    "data": {uid: {"Info": {"Name": "原账号"}}},
}}
plan = str(uuid4())
original_script["UserData"]["data"][uid]["Info"]["PlanMode"] = plan
original_plan = {"Info": {"Name": "周计划", "Mode": "Weekly"}, "Monday": {"Key": {}}}
plans_path = Config.config_path / "plans.yaml"
io.write_file(plans_path, {
    "order": [{"uid": plan, "type": "OkwwPlanConfig"}], "data": {plan: original_plan},
})
plans_before = plans_path.read_bytes()
path = Config.config_path / "scripts.yaml"
io.write_file(path, {
    "order": [{"uid": sid, "type": "OkwwConfig"},
              {"uid": general, "type": "GeneralConfig"}],
    "data": {sid: original_script, general: {}},
})
queue_path = Config.config_path / "queues.yaml"
io.write_file(queue_path, {
    "order": [{"uid": queue, "type": "QueueConfig"}],
    "data": {queue: {"QueueItem": {
        "order": [{"uid": queued, "type": "QueueItem"}],
        "data": {queued: {"Info": {"ScriptId": sid}}},
    }}},
})
original = path.read_bytes()
queues_before = queue_path.read_bytes()
with sqlite3.connect(Config.database_path) as db:
    db.execute("CREATE TABLE version(v text)")
    db.execute("INSERT INTO version VALUES (?)", (version,))
try:
    asyncio.run(Config.check_data())
except BusinessStartupError as error:
    assert [(item.plugin_name, item.reason) for item in error.missing] == [
        ("okww_adapter", "not_installed"), ("general_adapter", "not_installed")
    ], error.missing
else:
    raise AssertionError("缺包未中止升级")
assert not Config.managed_configs_loaded()
assert path.read_bytes() == original
assert queue_path.read_bytes() == queues_before
backup = path.parent / "legacy-okww-plugin"
assert (backup / path.name).read_bytes() == original
assert plans_path.read_bytes() == plans_before
assert (backup / plans_path.name).read_bytes() == plans_before
with closing(sqlite3.connect(backup / Config.database_path.name)) as snapshot:
    assert snapshot.execute("SELECT v FROM version").fetchone() == (version,)
with closing(sqlite3.connect(Config.database_path)) as db:
    assert db.execute("SELECT v FROM version").fetchone() == (version,)
""",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONPATH": str(source_root), "PYTHONIOENCODING": "utf-8"},
        timeout=45,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("legacy", [False, True])
def test_plugin_upgrade_preserves_documents_and_backup(tmp_path, legacy):
    """转换 JSON/YAML 类型索引并保留身份、用户输入及原始备份，重复准备不覆盖备份。"""
    sid, uid = str(uuid4()), str(uuid4())
    index = "instances" if legacy else "order"
    user: dict[str, Any] = {index: [{"uid": uid, "type": "MaaPluginUserConfig"}]}
    if legacy:
        user[uid] = {"Info": {"Name": "账号"}}
    else:
        user["data"] = {uid: {"Info": {"Name": "账号"}}}
    script = {"Info": {"Name": "MaaPluginConfig"}, "users": user}
    document: dict[str, Any] = {index: [{"uid": sid, "type": "MaaPluginConfig"}]}
    if legacy:
        document[sid] = script
    else:
        document["data"] = {sid: script}
    path = tmp_path / ("ScriptConfig.json" if legacy else "scripts.yaml")
    config_io.write_file(path, document)
    original = path.read_bytes()
    assert required_adapter_plugins(tmp_path) == {"maa_adapter": "auto-mas-maa-adapter"}
    prepare_plugin_documents(tmp_path)
    converted = config_io.read_dict_file(path)
    assert converted[index] == [{"uid": sid, "type": "MaaConfig"}]
    converted_script = (converted if legacy else converted["data"])[sid]
    assert converted_script["Info"]["Name"] == "MaaPluginConfig"
    assert converted_script["users"][index] == [{"uid": uid, "type": "MaaUserConfig"}]
    assert converted_script["Update"] == {
        "TakeoverMigrationVersion": 0,
        "ChannelMigrationVersion": 0,
    }
    once = path.read_bytes()
    prepare_plugin_documents(tmp_path)
    assert path.read_bytes() == once
    assert (tmp_path / "legacy-plugin" / path.name).read_bytes() == original
    config_io.write_file(path, {index: [], "notes": "MaaConfig"})
    assert required_adapter_plugins(tmp_path) == {}


@pytest.mark.parametrize("kind", ["unknown_type", "game_plugin"])
def test_cold_start_rejects_unavailable_plugins_and_unknown_types(tmp_path, kind):
    """未知配置类型或其他必需插件不可用时中止启动。"""
    source_root = Path(__file__).resolve().parents[2]
    code = r"""
import asyncio
import sqlite3
import sys
from unittest.mock import patch

from app.core import Config, Plugin
from app.core.business_readiness import BusinessStartupError
from app.plugin.runtime import discover
from app.utils import io

kind = sys.argv[1]
ghost = "0b7d1b71-6f2f-4c22-9c1e-5f43f4b7a101"
game = "0b7d1b71-6f2f-4c22-9c1e-5f43f4b7a103"

# 缺包测试不应命中开发者源码目录中的同名插件。
source_projects = discover._source_projects
checkout_plugins = (Config.source_path / "plugins").resolve()
discover._source_projects = lambda: {
    project for project in source_projects()
    if project.parent != checkout_plugins or project.name == "auto_mas_core"
}
scripts = {"order": [], "data": {}}
if kind == "unknown_type":
    scripts["order"].append({"uid": ghost, "type": "GhostConfig"})
    scripts["data"][ghost] = {"Info": {"Name": "没人认领的托管"}}
io.write_file(Config.config_path / "scripts.yaml", scripts)
if kind == "game_plugin":
    io.write_file(Config.config_path / "games.yaml", {
        "order": [{"uid": game, "type": "MuMuGame"}],
        "data": {game: {"Info": {"Name": "空的模拟器"}}},
    })
with sqlite3.connect(Config.database_path) as db:
    db.execute("CREATE TABLE version(v text)")
    db.execute("INSERT INTO version VALUES (?)", ("v2.1",))

async def run():
    with patch.object(discover.site, "getsitepackages", return_value=[]):
        try:
            await Config.check_data(prepare_plugins=Plugin.initialize)
        except BusinessStartupError as error:
            assert kind == "game_plugin", error
            assert [(item.plugin_name, item.reason) for item in error.missing] == [("mumu_adapter", "not_installed")]
        except Exception as error:
            assert kind == "unknown_type", error
            assert "GhostConfig" in str(error), str(error)
        else:
            raise AssertionError("没装上的插件被放行了")
        finally:
            with sqlite3.connect(Config.database_path) as db:
                # 拒绝推进时停在升级前版本，下次启动重跑这一段。
                assert db.execute("SELECT v FROM version").fetchone()[0] == "v2.1"
            await Plugin.shutdown()

asyncio.run(run())
"""
    result = subprocess.run(
        [sys.executable, "-c", code, kind],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={
            **os.environ,
            "PYTHONPATH": str(source_root),
            "PYTHONIOENCODING": "utf-8",
            "AUTO_MAS_ENV": "development",
        },
        timeout=45,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_cold_start_rejects_legacy_maaend_without_plugin(tmp_path):
    """缺少 MaaEnd 插件时阻断升级，原账号、计划、队列引用及其他托管均保留。"""
    source_root = Path(__file__).resolve().parents[2]
    code = r"""
import asyncio
import sqlite3
from unittest.mock import patch

from app.config import config_manager
from app.core import Config, Plugin
from app.core.business_readiness import BusinessStartupError
from app.plugin.runtime import discover
from app.utils import io

version = "v2.2"
script = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a101"
plan = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a102"
user = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a103"
general = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a104"
queue = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a105"
first = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a106"
second = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a107"

# 隔离本地专项源码，实际使用宿主启动、迁移、激活和落盘入口。
source_projects = discover._source_projects
checkout_plugins = (Config.source_path / "plugins").resolve()
discover._source_projects = lambda: {
    project for project in source_projects()
    if project.parent != checkout_plugins or project.name == "auto_mas_core"
}

def indexed(*entries):
    index = [{"uid": uid, "type": kind} for uid, kind, _ in entries]
    data = {uid: value for uid, _, value in entries}
    return {"order": index, "data": data}

account = {"Info": {"Name": "旧 MaaEnd 账号", "SanityMode": plan}}
accounts = {"UserData": indexed((user, "MaaEndUserConfig", account))}
items = {"QueueItem": indexed(
    (first, "QueueItem", {"Info": {"ScriptId": script}}),
    (second, "QueueItem", {"Info": {"ScriptId": general}}),
)}
scripts = indexed(
    (script, "MaaEndConfig", {"Info": {"Name": "旧 MaaEnd 托管"},
        **accounts}),
    (general, "GeneralConfig", {"Info": {"Name": "原通用托管"}}),
)
plans = indexed((plan, "MaaEndPlanConfig", {"Info": {"Name": "旧 MaaEnd 计划"}}))
queues = indexed((queue, "QueueConfig", items))
originals = {}
for name, body in (
    ("scripts.yaml", scripts),
    ("plans.yaml", plans),
    ("queues.yaml", queues),
):
    path = Config.config_path / name
    io.write_file(path, body)
    originals[path.name] = path.read_bytes()
with sqlite3.connect(Config.database_path) as db:
    db.execute("CREATE TABLE version(v text)")
    db.execute("INSERT INTO version VALUES (?)", (version,))
db.close()

async def run():
    try:
        with patch.object(discover.site, "getsitepackages", return_value=[]):
            try:
                await Config.check_data(prepare_plugins=Plugin.initialize)
            except BusinessStartupError as error:
                assert [(item.plugin_name, item.reason) for item in error.missing] == [("maaend_adapter", "not_installed"), ("general_adapter", "not_installed")]
            else:
                raise AssertionError("缺少配置依赖却完成了启动")
        assert not Config.managed_configs_loaded()
    finally:
        await Plugin.shutdown()
        await config_manager.flush()
    for name, contents in originals.items():
        assert (Config.config_path / name).read_bytes() == contents
    with sqlite3.connect(Config.database_path) as db:
        assert db.execute("SELECT v FROM version").fetchone()[0] == version

asyncio.run(run())
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=tmp_path,
        env={
            **os.environ,
            "PYTHONPATH": str(source_root),
            "PYTHONIOENCODING": "utf-8",
            "AUTO_MAS_ENV": "development",
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=45,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_interrupted_plan_write_does_not_leave_migration_marker(tmp_path, monkeypatch):
    operation = "01K9T1B000A1B2C3D4E5F6G7H8"
    monkeypatch.setenv("AUTO_MAS_OPERATION_ID", operation)
    config = tmp_path / "config"
    config.mkdir()
    marker = tmp_path / "backup" / (operation + ".migration")
    retire_baah_plans(config)
    assert not marker.exists()
    plans = config / "plans.yaml"
    plans.write_text(
        "order: [{uid: x, type: BAAHPlanConfig}]\ndata: {x: {}}\n", encoding="utf8"
    )

    def fail(*args, **kwargs):
        assert not marker.exists()
        raise OSError("interrupted")

    monkeypatch.setattr(config_io, "atomic_write", fail)
    with pytest.raises(OSError, match="interrupted"):
        retire_baah_plans(config)
    assert "BAAHPlanConfig" in plans.read_text(encoding="utf8")


@pytest.mark.parametrize("config_type", ["GeneralConfig", "UniversalPlanConfig"])
def test_legacy_backup_reports_invalid_script(tmp_path, config_type):
    sid = str(uuid4())
    config_io.write_file(
        tmp_path / ("scripts.yaml" if config_type == "GeneralConfig" else "plans.yaml"),
        {"order": [{"uid": sid, "type": config_type}], "data": {sid: None}},
    )
    with pytest.raises(ValueError, match=config_type):
        backup_legacy_general_documents(tmp_path, backup_dir=tmp_path / "backup")


@pytest.mark.parametrize("builtin", [False, True])
def test_general_upgrade_reuses_retirement_documents(tmp_path, monkeypatch, builtin):
    uid = str(uuid4())
    payload = {"Info": {"Name": "旧托管"}} if builtin else {"info": {"name": "已迁移"}}
    config_io.write_file(
        tmp_path / "scripts.yaml",
        {"order": [{"uid": uid, "type": "GeneralConfig"}], "data": {uid: payload}},
    )
    config_io.write_file(tmp_path / "plans.yaml", {"order": [], "data": {}})
    config_io.write_file(tmp_path / "queues.yaml", {"order": [], "data": {}})
    (tmp_path / "ScriptConfig.json").write_text("{}", encoding="utf-8")
    read = config_io.read_dict_file
    reads = []

    def record(path, **kwargs):
        reads.append(path.name)
        return read(path, **kwargs)

    monkeypatch.setattr(config_io, "read_dict_file", record)
    assert _prepare_active_documents(
        tmp_path, backup_dir=tmp_path / "backup", check_general=True
    ) == ([], False)
    assert sorted(reads) == ["plans.yaml", "scripts.yaml"]
    backup = tmp_path / "backup" / "legacy-general-plugin"
    assert backup.exists() == builtin
    if builtin:
        assert {file.name for file in backup.iterdir()} == {
            "scripts.yaml",
            "plans.yaml",
            "queues.yaml",
        }


@pytest.mark.parametrize("legacy_json", [True, False])
def test_weekly_configs_are_independent_and_other_plans_survive(tmp_path, legacy_json):
    from app.core.config.upgrade import retire_general_plans

    def collection(entries):
        order = [{"uid": key, "type": kind} for key, kind, _ in entries]
        data = {key: body for key, _, body in entries}
        return (
            {"instances": order, **data}
            if legacy_json
            else {"order": order, "data": data}
        )

    sid, first, second, third, weekly, rotate, other = [str(uuid4()) for _ in range(7)]
    users = collection(
        [
            (uid, "GeneralUserConfig", {"Info": {"PlanMode": pid}})
            for uid, pid in ((first, weekly), (second, weekly), (third, rotate))
        ]
    )
    script = (
        {"SubConfigsInfo": {"UserData": users}} if legacy_json else {"UserData": users}
    )
    scripts = tmp_path / ("ScriptConfig.json" if legacy_json else "scripts.yaml")
    plans = tmp_path / ("PlanConfig.json" if legacy_json else "plans.yaml")
    config_io.write_file(scripts, collection([(sid, "GeneralConfig", script)]))
    config_io.write_file(
        plans,
        collection(
            [
                (
                    weekly,
                    "UniversalPlanConfig",
                    {
                        "Info": {
                            "ScriptId": sid,
                            "Mode": "Weekly",
                            "ResetHour": 0,
                            "ResetMinute": 15,
                        }
                    },
                ),
                (
                    rotate,
                    "UniversalPlanConfig",
                    {"Info": {"ScriptId": sid, "Mode": "Rotate"}},
                ),
                (other, "MaaEndPlanConfig", {"name": "other"}),
            ]
        ),
    )
    original = plans.read_bytes()
    data = tmp_path / "data" / sid
    source = data / "Plans" / weekly / "Monday" / "ConfigFile" / "opaque.bin"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"\x00\xff")

    def upgrade(*plan_types):
        retire_general_plans(
            tmp_path,
            registered_plan_types=plan_types,
            data_path=data.parent,
            backup_dir=tmp_path / "backup",
            legacy_json=legacy_json,
        )

    original_scripts = scripts.read_bytes()
    with pytest.raises(RuntimeError, match="更新插件"):
        upgrade("UniversalPlanConfig")
    assert scripts.read_bytes() == original_scripts and plans.read_bytes() == original

    if not legacy_json:
        # 删除托管刚移走数据、尚未提交索引就中断。两边都有目录时须保留旧档供重试。
        staged = data.parent / ".script-removals" / sid
        staged.parent.mkdir()
        data.rename(staged)
        data.mkdir()
        with pytest.raises(OSError, match="待恢复目录"):
            upgrade()
        assert plans.read_bytes() == original
        assert scripts.read_bytes() == original_scripts
        data.rmdir()

    upgrade()
    document = config_io.read_dict_file(scripts)
    owner = document.get("data", document)[sid]
    accounts = (
        owner["SubConfigsInfo"]["UserData"]
        if legacy_json
        else owner["UserData"]["data"]
    )
    assert accounts[first]["weekly"] == {
        "enabled": True,
        "reset_hour": 0,
        "reset_minute": 15,
    }
    assert "weekly" not in accounts[third] and "PlanMode" not in accounts[third]["Info"]
    assert config_io.read_dict_file(plans) == collection(
        [(other, "MaaEndPlanConfig", {"name": "other"})]
    )
    assert (
        tmp_path / "backup" / "legacy-general-plugin" / plans.name
    ).read_bytes() == original
    day = "Weekly/Monday/ConfigFile/opaque.bin"
    (data / first / day).write_bytes(b"edited")
    upgrade()
    assert (data / first / day).read_bytes() == b"edited"
    assert (data / second / day).read_bytes() == source.read_bytes() == b"\x00\xff"
