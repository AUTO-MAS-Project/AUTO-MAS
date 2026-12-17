"""主程序插件化升级的来源识别、配置迁移与重试语义。"""

import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from app.core.config.upgrade import (
    backup_legacy_adapter_users,
    backup_legacy_baah,
    backup_legacy_maafw_documents,
    backup_legacy_zzzod_users,
    migrate_account_webhooks,
    prepare_plugin_documents,
    required_adapter_plugins,
    required_host_libraries,
    retire_baah_plans,
)
from app.utils import io as config_io


@pytest.mark.parametrize("kind", ["Maa", "Src"])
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
    migrate_account_webhooks(tmp_path)
    migrated = config_io.read_dict_file(path)["data"][sid]["users"]["data"]
    assert migrated[first] == {"Notify_CustomWebhooks": old}
    assert migrated[second] == users["data"][second]
    once = path.read_bytes()
    migrate_account_webhooks(tmp_path)
    assert path.read_bytes() == once
    assert (
        tmp_path / "legacy-json/v2.3-webhooks/scripts.yaml"
    ).read_bytes() == original


@pytest.mark.parametrize(
    ("config_type", "name", "package"),
    [
        ("WhimboxConfig", "whimbox_adapter", "auto-mas-whimbox-adapter"),
        ("BetterGIConfig", "bettergi_adapter", "auto-mas-bettergi-adapter"),
        ("SrcConfig", "src_adapter", "auto-mas-src-adapter"),
        ("BAAHConfig", "baah_adapter", "auto-mas-baah-adapter"),
        ("HSRConfig", "hsr_adapter", "auto-mas-hsr-adapter"),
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


def test_hsr_upgrade_installs_only_engines_used_by_managed_scripts(tmp_path):
    """按真实 HSR 索引取托管路径的并集，其他类型和未索引正文不触发安装。"""
    first, second, general, extra = map(str, (uuid4() for _ in range(4)))
    order = [
        {"uid": first, "type": "HSRConfig"},
        {"uid": second, "type": "HSRConfig"},
        {"uid": general, "type": "GeneralConfig"},
    ]
    entries = {
        first: {"Info": {"M7APath": "M7A"}},
        second: {"Info": {"SRAPath": ""}},
        general: {"Info": {"SRAPath": "other"}},
        extra: {"Info": {"SRAPath": "orphan"}},
    }

    def save():
        config_io.write_file(
            tmp_path / "ScriptConfig.json", {"instances": order, **entries}
        )

    save()
    expected = {"hsr_adapter": "auto-mas-hsr-adapter", "hsr_m7a": "auto-mas-hsr-m7a"}
    assert required_adapter_plugins(tmp_path) == expected
    entries[second]["Info"]["SRAPath"] = "SRA"
    save()
    assert required_adapter_plugins(tmp_path) == {
        **expected,
        "hsr_sra": "auto-mas-hsr-sra",
    }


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


def test_zzzod_backup_only_archives_pre_plugin_index(tmp_path):
    path = tmp_path / "scripts.yaml"
    backup = tmp_path / "legacy-zzzod-plugin" / path.name
    sid = str(uuid4())
    order = [{"uid": sid, "type": "ZzzOdConfig"}]
    config_io.write_file(path, {"order": order, "data": {sid: {"users": {}}}})
    backup_legacy_zzzod_users(tmp_path)
    assert not backup.exists()

    config_io.write_file(path, {"order": order, "data": {sid: {"UserData": {}}}})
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
    """升级所需插件安装失败时中止启动，同时保留 Okww 原计划和同一版本的升级备份。"""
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
from unittest.mock import patch

from app.core import Config
from app.core.business_readiness import BusinessStartupError
from app.models.config import GeneralConfig
from app.plugin.errors import PluginPrecheckError
from app.task.general.registration import build_config_handler
from app.utils import io

Config.bind_script_config_handler(GeneralConfig, build_config_handler())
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
with patch("app.core.config.upgrade.install_adapter_plugin", side_effect=PluginPrecheckError("包源不可用")):
    try:
        asyncio.run(Config.check_data())
    except BusinessStartupError as error:
        # 补装失败并入缺包清单，原异常留在原因链里。
        assert isinstance(error.__cause__, PluginPrecheckError), repr(error.__cause__)
        assert str(error.__cause__) == "包源不可用"
        assert [(item.plugin_name, item.reason) for item in error.missing] == [
            ("okww_adapter", "not_installed")
        ], error.missing
    else:
        raise AssertionError("插件安装失败未中止启动")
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


@pytest.mark.parametrize(
    ("kind", "expected", "quiet"),
    [
        ("unknown_type", "GhostConfig", True),
        ("game_plugin", "installation unavailable", False),
    ],
)
def test_cold_start_rejects_unavailable_plugins_and_unknown_types(
    tmp_path, kind, expected, quiet
):
    """未知配置类型或其他必需插件不可用时中止启动。"""
    source_root = Path(__file__).resolve().parents[2]
    code = r"""
import asyncio
import sqlite3
import sys
from unittest.mock import AsyncMock, patch

from app.core import Config, Plugin
from app.core.business_readiness import BusinessStartupError
from app.plugin import uv
from app.plugin.runtime import discover
from app.utils import io

kind = sys.argv[1]
ghost = "0b7d1b71-6f2f-4c22-9c1e-5f43f4b7a101"
game = "0b7d1b71-6f2f-4c22-9c1e-5f43f4b7a103"

# 发行包安装测试不应命中开发者源码目录中的同名插件。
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

installed = []

async def install(spec, **kwargs):
    installed.append(spec)
    raise OSError("installation unavailable")

async def prepare():
    await Plugin.initialize()

async def run():
    with (
        patch.object(uv, "install", install),
        patch.object(uv, "prepare_environment", AsyncMock()),
    ):
        try:
            await Config.check_data(prepare_plugins=prepare)
        except BusinessStartupError as error:
            # 补装失败并入缺包清单，原异常留在原因链里。
            assert kind == "game_plugin", error
            assert str(error.__cause__) == "installation unavailable"
        except Exception as error:
            assert kind == "unknown_type", error
            assert __EXPECTED__ in str(error), str(error)
        else:
            raise AssertionError("没装上的插件被放行了")
        finally:
            with sqlite3.connect(Config.database_path) as db:
                # 拒绝推进时停在升级前版本，下次启动重跑这一段。
                assert db.execute("SELECT v FROM version").fetchone()[0] == "v2.1"
            if __QUIET__:
                assert installed == [], installed
            await Plugin.shutdown()

asyncio.run(run())
""".replace("__EXPECTED__", repr(expected)).replace("__QUIET__", repr(quiet))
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
    """缺插件只隔离 MaaEnd，原账号、计划、队列引用及其他托管均保留。"""
    source_root = Path(__file__).resolve().parents[2]
    code = r"""
import asyncio
import sqlite3
from unittest.mock import AsyncMock, patch

from app.config import config_manager
from app.config.errors import ConfigAggregateError
from app.core import Config, Plugin
from app.core.business_readiness import BusinessStartupError
from app.plugin import uv
from app.plugin.runtime import discover
from app.models.config import GeneralConfig
from app.task.general.registration import build_config_handler
from app.utils import io

Config.bind_script_config_handler(GeneralConfig, build_config_handler())
version = "v2.2"
script = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a101"
plan = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a102"
user = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a103"
general = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a104"
queue = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a105"
first = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a106"
second = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a107"

# 只隔离装包传输，实际使用宿主启动、迁移、激活和落盘入口。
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
attempted = []
async def install(spec, **kwargs):
    attempted.append(spec)
    raise OSError("installation unavailable")

async def run():
    try:
        with (
            patch.object(uv, "install", install),
            patch.object(uv, "prepare_environment", AsyncMock()),
        ):
            try:
                await Config.check_data(prepare_plugins=Plugin.initialize)
            except BusinessStartupError as error:
                # 补装失败并入缺包清单，原异常留在原因链里。
                assert version != "v2.3", error
                assert str(error.__cause__) == "installation unavailable"
            except ConfigAggregateError:
                assert version == "v2.3"
            else:
                raise AssertionError("缺少配置依赖却完成了启动")
        assert attempted == ([] if version == "v2.3" else ["auto-mas-maaend-adapter>=0.1.2"])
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


def test_migration_records_only_current_operation_before_plan_write(
    tmp_path, monkeypatch
):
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
        assert marker.read_bytes() == b"started"
        raise OSError("interrupted")

    monkeypatch.setattr(config_io, "atomic_write", fail)
    with pytest.raises(OSError, match="interrupted"):
        retire_baah_plans(config)
    assert "BAAHPlanConfig" in plans.read_text(encoding="utf8")
