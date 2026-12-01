"""主程序插件化升级的来源识别、配置迁移与重试语义。"""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from maa_adapter.config.script import MaaConfig

from app.core.config.m9a_legacy import migration as m9a_migration
from app.core.config.plugin_upgrade import (
    backup_legacy_adapter_users,
    backup_legacy_baah,
    backup_legacy_maafw_documents,
    backup_legacy_zzzod_users,
    migrate_maa_update_channel,
    prepare_plugin_documents,
    required_adapter_plugins,
    required_host_libraries,
)
from app.utils import io as config_io
from app.utils.common.secret_format import MACOS_SECRET_PREFIX


@pytest.mark.parametrize("filename", ["scripts.yaml", "ScriptConfig.json"])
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
def test_upgrade_detects_only_collection_types(
    tmp_path, filename, config_type, name, package
):
    """仅实际旧托管触发安装，普通业务字符串不触发。"""
    path = tmp_path / filename
    config_io.write_file(path, {"order": [{"uid": str(uuid4()), "type": config_type}]})
    assert required_adapter_plugins(tmp_path) == {name: package}
    if config_type in {"MaaEndConfig", "OkNteConfig"}:
        assert required_host_libraries(tmp_path) == []
    config_io.write_file(path, {"order": [], "notes": config_type})
    assert required_adapter_plugins(tmp_path) == {}


@pytest.mark.parametrize("filename", ["ScriptConfig.json", "scripts.yaml"])
def test_hsr_upgrade_installs_only_engines_used_by_managed_scripts(tmp_path, filename):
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
        document = (
            {"order": order, "data": entries}
            if filename.endswith(".yaml")
            else {"instances": order, **entries}
        )
        config_io.write_file(tmp_path / filename, document)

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


@pytest.mark.parametrize("version", ["v2.1", "v2.2"])
@pytest.mark.parametrize(
    "adapter, config_key",
    [("zzzod", "ZzzOd"), ("baah", "BAAH"), ("okww", "Okww"), ("hsr", "HSR")],
)
def test_startup_fails_and_preserves_source_when_package_is_unavailable(
    tmp_path, version, adapter, config_key
):
    """升级所需插件安装失败时中止启动，原始配置和版本不变。"""
    source_root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            r"""
import asyncio
import sqlite3
import sys
import uuid
from contextlib import closing
from uuid import uuid4
from unittest.mock import patch

from app.core import Config
from app.models.config import GeneralConfig
from app.plugin.errors import PluginPrecheckError
from app.task.general.registration import build_config_handler
from app.utils import io

Config.bind_script_config_handler(GeneralConfig, build_config_handler())
sid, uid = str(uuid4()), str(uuid4())
general = str(uuid4())
queue, queued = str(uuid4()), str(uuid4())
version, adapter, config_key = sys.argv[1:]
original_script = {"UserData": {
    "order": [{"uid": uid, "type": f"{config_key}UserConfig"}],
    "data": {uid: {"Info": {"Name": "原账号"}}},
}}
if adapter == "okww":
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
    "order": [{"uid": sid, "type": f"{config_key}Config"},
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
with sqlite3.connect(Config.database_path) as db:
    db.execute("CREATE TABLE version(v text)")
    db.execute("INSERT INTO version VALUES (?)", (version,))
with patch("app.core.config.plugin_upgrade.install_adapter_plugin", side_effect=PluginPrecheckError("包源不可用")):
    try:
        asyncio.run(Config.check_data())
    except PluginPrecheckError:
        pass
    else:
        raise AssertionError("插件安装失败未中止启动")
assert path.read_bytes() == original
backup = path.parent / f"legacy-{adapter}-plugin"
if adapter in {"baah", "okww", "hsr"} and version == "v2.1":
    backup = path.parent / "legacy-json" / "pre-upgrade"
assert (backup / path.name).read_bytes() == original
if adapter == "okww":
    assert plans_path.read_bytes() == plans_before
    assert io.read_dict_file(plans_path)["data"][plan] == original_plan
    assert (backup / plans_path.name).read_bytes() == plans_before
if adapter in {"baah", "okww", "hsr"}:
    with closing(sqlite3.connect(backup / Config.database_path.name)) as snapshot:
        assert snapshot.execute("SELECT v FROM version").fetchone() == (version,)
with closing(sqlite3.connect(Config.database_path)) as db:
    assert db.execute("SELECT v FROM version").fetchone() == (version,)
""",
            version,
            adapter,
            config_key,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONPATH": str(source_root), "PYTHONIOENCODING": "utf-8"},
        timeout=45,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_offline_legacy_baah_preserves_nested_accounts(tmp_path):
    """旧 JSON 在插件安装失败时保持原文，不提前转换为 YAML。"""
    source_root = Path(__file__).resolve().parents[2]
    code = r"""
import asyncio
import sqlite3
from unittest.mock import patch
from uuid import uuid4

from app.core import Config
from app.utils import io

sid, uid, hook = map(str, (uuid4(), uuid4(), uuid4()))
user = {
    "Info": {"Name": "旧账号", "ActivityLineType": "Globle", "ConfigName": "custom"},
    "Data": {"LastProxyDate": "2025-02-01", "ProxyTimes": 7},
    "SubConfigsInfo": {"Notify_CustomWebhooks": {
        "instances": [{"uid": hook, "type": "Webhook"}], hook: {},
    }},
}
legacy = {"instances": [{"uid": sid, "type": "BAAHConfig"}], sid: {
    "Info": {"Name": "旧托管"},
    "SubConfigsInfo": {"UserData": {
        "instances": [{"uid": uid, "type": "BAAHUserConfig"}], uid: user,
    }},
}}
io.write_file(Config.config_path / "ScriptConfig.json", legacy)
with sqlite3.connect(Config.database_path) as db:
    db.execute("CREATE TABLE version(v text)")
    db.execute("INSERT INTO version VALUES ('v1.11')")
with patch("app.core.config.plugin_upgrade.install_adapter_plugin", side_effect=RuntimeError("offline")):
    original = (Config.config_path / "ScriptConfig.json").read_bytes()
    try:
        asyncio.run(Config.check_data())
    except RuntimeError as error:
        assert str(error) == "offline"
    else:
        raise AssertionError("插件安装失败未中止升级")
assert (Config.config_path / "ScriptConfig.json").read_bytes() == original
assert not (Config.config_path / "scripts.yaml").exists()
with sqlite3.connect(Config.database_path) as db:
    assert db.execute("SELECT v FROM version").fetchone() == ("v1.11",)

"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(source_root), "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
        encoding="utf-8",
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


def test_m9a_migrates_locked_cdk_and_retries_account_when_available(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    from app.config.fields.encrypted import EncryptedValue
    from app.utils.common.secret_format import SecretUnavailableError

    # 本例没有重复实例；切号和日常的 ID 就是任务名，实际解析库由专项插件提供。
    monkeypatch.setattr(
        m9a_migration, "resolve_task_instance_name", lambda task_id, _: task_id
    )
    cipher = MACOS_SECRET_PREFIX + "0" * 64 + ":" + "AAAA" * 10
    raw = {
        "Info": {"Name": "旧版 M9A"},
        "SubConfigsInfo": {
            "UserData": {
                "instances": [{"uid": "user"}],
                "user": {"Info": {"Id": cipher}, "Task": {"Queue": ["日常"]}},
            }
        },
    }

    def locked(self):
        raise SecretUnavailableError("钥匙串已锁定")

    with monkeypatch.context() as denied:
        denied.setattr(EncryptedValue, "_decrypt", locked)
        report = m9a_migration.MigrationReport()
        migrated = m9a_migration.migrate_legacy_script(
            raw, report, global_mirror_cdk=cipher
        )
        assert migrated["Update"]["Source"] == "MirrorChyan"
        assert migrated["Update"]["MirrorChyanCDK"] == cipher
        user = migrated["SubConfigsInfo"]["UserData"]["user"]
        assert user["Info"]["Id"] == cipher
        snapshot = {
            "taskOrder": ["切换账号", "日常"],
            "taskChecked": {"切换账号": True, "日常": True},
            "taskOptions": {"切换账号": {"账号": {"值": "目标账号"}}},
        }
        user["Task"]["TaskSnapshot"] = json.dumps(snapshot)
        # 插件第一次保存后，用户集合已转换为 YAML 的 users/order/data。
        path = tmp_path / "scripts.yaml"
        (tmp_path / "interface.json").write_text("{}", encoding="utf-8")
        config_io.write_file(
            path,
            {
                "order": [{"uid": "script", "type": "M9AConfig"}],
                "data": {
                    "script": {
                        "Info": {"Path": str(tmp_path)},
                        "users": {
                            "order": [{"uid": "user", "type": "M9AUserConfig"}],
                            "data": {"user": user},
                        },
                    }
                },
            },
        )
        interface = {
            "task": [
                {"name": "切换账号", "entry": "SwitchAccount"},
                {"name": "日常", "entry": "Daily"},
            ]
        }
        monkeypatch.setattr(m9a_migration, "mfw_interface_missing", lambda _: False)
        monkeypatch.setattr(
            m9a_migration,
            "_read_interface_model",
            lambda _: SimpleNamespace(model_dump=lambda **kw: interface),
        )
        monkeypatch.setattr(m9a_migration, "_run_resource", lambda *_: "官服")

        def normalize():
            return m9a_migration.normalize_m9a_managed_entries(
                path, registered_types={"M9AConfig"}
            )

        before = path.read_bytes()
        assert normalize().backup_path is None
        assert path.read_bytes() == before
    monkeypatch.setattr(EncryptedValue, "_decrypt", lambda self: "目标账号")
    assert normalize().backup_path is not None
    updated = config_io.read_dict_file(path)["data"]["script"]["users"]["data"]["user"]
    assert updated["Info"]["Id"] == cipher
    assert json.loads(updated["Task"]["TaskSnapshot"])["taskOrder"] == ["日常"]
    assert normalize().backup_path is None


@pytest.mark.parametrize(
    ("failure", "legacy", "current"),
    [
        ("none", False, False),
        ("install", False, False),
        ("flush", False, False),
        ("none", True, False),
        ("none", False, True),
        ("install", False, True),
    ],
)
def test_startup_installs_before_loading_and_commits_upgrade(
    tmp_path, failure, legacy, current
):
    """真实启动链在安装成功后迁移；失败保留旧版本，重启保留用户后续选择。"""
    source_root = Path(__file__).resolve().parents[2]
    code = r"""
import asyncio
import base64
import shutil
import sqlite3
import sys
from importlib import metadata
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

source = Path(sys.argv[1])
failure = sys.argv[2]
legacy = sys.argv[3] == "True"
current = sys.argv[4] == "True"
sys.path.insert(0, str(source / "plugins/auto_mas_core/src"))

from app.config import NodeState, config_manager
from app.core import Config, Plugin
from app.plugin import uv
from app.plugin.runtime import discover
from app.plugin.types import PluginState
from app.utils import io
from app.utils.common.secret_format import MACOS_SECRET_PREFIX, SecretUnavailableError

# 发行包安装测试不应命中开发者源码目录中的同名插件。
source_projects = discover._source_projects
checkout_plugins = (source / "plugins").resolve()
discover._source_projects = lambda: {
    project for project in source_projects()
    if project.parent != checkout_plugins or project.name == "auto_mas_core"
}

sid = "e1821d2b-bbb8-4ac5-ad7c-e445c8324aa0"
uid = "0896c0be-e2a8-4c38-bb3b-10eca7768405"
pid = "5924194a-fcc0-49b6-8a2b-f1d1875def93"
locked_cdk = MACOS_SECRET_PREFIX + "0" * 64 + ":" + "AAAA" * 10
fresh = not Config.database_path.exists()
if fresh:
    native = Path.cwd().with_name(Path.cwd().name + "-maa") / "config"
    native.mkdir(parents=True)
    io.write_file(native / "gui.new.json", {"Update": {"VersionType": "Beta"}})
    setting = {"Update": {"MirrorChyanCDK": locked_cdk if legacy else "test-cdk"}}
    io.write_file(Config.config_path / "setting.yaml", setting)
    io.write_file(Config.config_path / "scripts.yaml", {
        "order": [{"uid": sid, "type": "MaaConfig" if current else "MaaPluginConfig"}],
        "data": {sid: {
            "Info": {"Name": "原托管", "Path": str(native.parent)},
            **({"Update": {"TakeoverEnabled": False, "TakeoverMigrationVersion": 1, "Channel": "beta", "ChannelMigrationVersion": 1}} if current else {}),
            "users": {
                "order": [{"uid": uid, "type": "MaaUserConfig" if current else "MaaPluginUserConfig"}],
                "data": {uid: {"Info": {"Name": "原账号"}, "Stage": {"StageMode": pid}}},
            },
        }},
    })
    io.write_file(Config.config_path / "plans.yaml", {
        "order": [{"uid": pid, "type": "MaaPlanConfig" if current else "MaaPluginPlanConfig"}],
        "data": {pid: {"Info": {"Name": "原计划"}}},
    })
    if legacy:
        for old, new in (("Config.json", "setting.yaml"), ("ScriptConfig.json", "scripts.yaml"), ("PlanConfig.json", "plans.yaml")):
            document = io.read_dict_file(Config.config_path / new)
            if "order" in document:
                document = {"instances": document["order"], **document["data"]}
            if sid in document:
                user = document[sid].pop("users")
                document[sid]["SubConfigsInfo"] = {"UserData": {"instances": user["order"], **user["data"]}}
            io.write_file(Config.config_path / old, document)
            (Config.config_path / new).unlink()
    if failure == "install" or current:
        # 已升级用户曾使用随附源码，来源移除后也应保留配置并改用发行包。
        rid = "95a9f348-8d8e-4d09-9eb8-d954bfdb4cc3"
        io.write_file(Config.config_path / "plugin_registry.yaml", {
            "order": [{"uid": rid, "type": "PluginRecord"}],
            "data": {rid: {"info": {
                "plugin_name": "maa_adapter", "package_name": "auto-mas-maa-adapter",
                "import_name": "maa_adapter", "source": "local" if current else "installed", "enabled": current,
            }}},
        })
    with sqlite3.connect(Config.database_path) as db:
        db.execute("CREATE TABLE version(v text)")
        db.execute("INSERT INTO version VALUES (?)", ("v2.2" if current else "v1.11" if legacy else "v2.1",))

script_file = Config.config_path / ("ScriptConfig.json" if fresh and legacy else "scripts.yaml")
original = script_file.read_bytes()
original_document = io.read_dict_file(script_file)
installed_marker = Path.cwd() / "adapter-installed"
visible = installed_marker.exists()
installed_before = visible
with sqlite3.connect(Config.database_path) as db:
    pending = db.execute("SELECT v FROM version").fetchone()[0] not in {"v2.2", "v2.3"}
installs = []

async def install(spec, *, plugin_name, meta_id, dry_run=False, minimum=None, has_shared_environment_readers=None):
    global visible
    assert spec == "auto-mas-maa-adapter>=0.1.4"
    installs.append(spec)
    if failure == "install":
        raise OSError("installation unavailable")
    site = uv.site_dir()
    shutil.copytree(source / ".test-plugins/maa_adapter", site / "maa_adapter", dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
    distribution = next(item for item in metadata.distributions(path=[str(source / ".test-plugins")]) if item.metadata["Name"] == "auto-mas-maa-adapter")
    project = {"version": distribution.version, "dependencies": distribution.requires or []}
    info = site / f"auto_mas_maa_adapter-{project['version']}.dist-info"
    info.mkdir(exist_ok=True)
    (info / "METADATA").write_text("\n".join([
        "Metadata-Version: 2.1", "Name: auto-mas-maa-adapter", f"Version: {project['version']}",
        "Keywords: auto-mas-plugin, auto-mas-id:maa_adapter",
        *[f"Requires-Dist: {item}" for item in project["dependencies"]], "", "",
    ]), encoding="utf-8")
    (info / "RECORD").write_text("maa_adapter/__init__.py,,\n", encoding="utf-8")
    visible = True
    installed_marker.touch()

async def prepare():
    await Plugin.initialize()

async def run():
    flush = config_manager.flush if failure != "flush" else AsyncMock(side_effect=OSError("save unavailable"))
    # 迁移与生命周期走真实入口；依赖环境、装包传输及平台加解密在各自集成测试中覆盖。
    def decrypt(value):
        if value == locked_cdk:
            raise SecretUnavailableError("locked")
        return base64.b64decode(value).decode()

    with (
        patch("app.config.fields.encrypted.dpapi_encrypt", side_effect=lambda value: base64.b64encode(value.encode()).decode()),
        patch("app.config.fields.encrypted.dpapi_decrypt", side_effect=decrypt),
        patch.object(uv, "install", install),
        patch.object(uv, "prepare_environment", AsyncMock()),
        patch.object(httpx.AsyncClient, "get", AsyncMock(return_value=httpx.Response(200, json={}))),
        patch.object(config_manager, "flush", flush),
    ):
        try:
            try:
                await Config.check_data(prepare_plugins=prepare)
            except OSError as exc:
                if failure == "install":
                    # 旧 YAML 仍按 dev 策略中止，不能继续加载部分配置。
                    assert str(exc) == "installation unavailable"
                    assert Config.ScriptConfig.activation_state == NodeState.INACTIVE
                    assert script_file.read_bytes() == original
                else:
                    assert failure == "flush"
                    assert str(exc) == "save unavailable"
                with sqlite3.connect(Config.database_path) as db:
                    assert db.execute("SELECT v FROM version").fetchone()[0] == ("v2.2" if current else "v2.1")
                return

            assert failure == "none"
            if not current:
                backup = Config.config_path / "legacy-json/pre-upgrade"
                assert (backup / ("ScriptConfig.json" if legacy else "scripts.yaml")).is_file()
                with sqlite3.connect(backup / Config.database_path.name) as db:
                    assert db.execute("SELECT v FROM version").fetchone()[0] in ("v1.11", "v2.1")
            assert installs == ([] if installed_before else ["auto-mas-maa-adapter>=0.1.4"])
            script = Config.ScriptConfig[sid]
            assert script.Info.Name == "原托管"
            assert list(map(str, script.users.keys())) == [uid]
            assert str(script.users[uid].Stage.StageMode) == pid
            assert list(map(str, Config.PlanConfig.keys())) == [pid]
            if legacy:
                assert Config.setting.stored_secret("Update", "MirrorChyanCDK").ciphertext() == locked_cdk
            assert script.Update.TakeoverMigrationVersion == 1
            assert script.Update.ChannelMigrationVersion == 1
            assert script.Update.TakeoverEnabled == pending
            assert script.Update.Channel == ("beta" if pending or current and not installed_before else "stable")
            assert Config.plugin_registry.by_name("maa_adapter").info.state == PluginState.ENABLED
            assert Config.plugin_registry.by_name("maa_adapter").info.source == "installed"
            with sqlite3.connect(Config.database_path) as db:
                assert db.execute("SELECT v FROM version").fetchone()[0] == "v2.3"
            await script.update(type(script).model_validate({"Update": {"TakeoverEnabled": False, "Channel": "stable"}}))
            await config_manager.flush()
        finally:
            await Plugin.shutdown()

asyncio.run(run())
"""
    attempts = ["none", "none"] if failure == "none" else [failure, "none", "none"]
    for attempt in attempts:
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                code,
                str(source_root),
                attempt,
                str(legacy),
                str(current),
            ],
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


@pytest.mark.parametrize(
    ("kind", "expected", "quiet"),
    [
        ("unknown_type", "GhostConfig", True),
        ("mixed", "installation unavailable", False),
        ("game_plugin", "installation unavailable", False),
    ],
)
def test_cold_start_still_blocks_on_plugins_without_hold(
    tmp_path, kind, expected, quiet
):
    """未知配置类型或任何必需插件不可用时均中止启动。"""
    source_root = Path(__file__).resolve().parents[2]
    code = r"""
import asyncio
import sqlite3
import sys
from unittest.mock import AsyncMock, patch

from app.core import Config, Plugin
from app.plugin import uv
from app.plugin.runtime import discover
from app.utils import io

kind = sys.argv[1]
ghost = "0b7d1b71-6f2f-4c22-9c1e-5f43f4b7a101"
clash = "0b7d1b71-6f2f-4c22-9c1e-5f43f4b7a102"
game = "0b7d1b71-6f2f-4c22-9c1e-5f43f4b7a103"

# 发行包安装测试不应命中开发者源码目录中的同名插件。
source_projects = discover._source_projects
checkout_plugins = (Config.source_path / "plugins").resolve()
discover._source_projects = lambda: {
    project for project in source_projects()
    if project.parent != checkout_plugins or project.name == "auto_mas_core"
}
scripts = {"order": [], "data": {}}
if kind in ("unknown_type", "mixed"):
    scripts["order"].append({"uid": ghost, "type": "GhostConfig"})
    scripts["data"][ghost] = {"Info": {"Name": "没人认领的托管"}}
if kind == "mixed":
    # MaaEnd 装不上仍不能放行另外那条未知托管。
    scripts["order"].append({"uid": clash, "type": "MaaEndConfig"})
    scripts["data"][clash] = {"Info": {"Name": "抢手的托管"}}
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
        except OSError as error:
            assert kind in ("game_plugin", "mixed"), error
            assert str(error) == "installation unavailable"
        except Exception as error:
            assert kind == "unknown_type", error
            assert __EXPECTED__ in str(error), str(error)
            if kind == "mixed":
                assert "MaaEndConfig" not in str(error), str(error)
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


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", ["stable", "beta"])
async def test_existing_channel_is_migrated_once(tmp_path, channel):
    from tests.config_support import activate_config

    config_root = tmp_path / "maa" / "config"
    config_root.mkdir(parents=True)
    (config_root / "gui.new.json").write_text(
        json.dumps({"Update": {"VersionType": channel.title()}}), encoding="utf-8"
    )
    config = MaaConfig.build(
        payload={
            "Info": {"Path": str(config_root.parent)},
            "Update": {
                "TakeoverEnabled": True,
                "TakeoverMigrationVersion": 1,
                "ChannelMigrationVersion": 0,
            },
        }
    )
    await activate_config(config)
    assert config.Update.ChannelMigrationVersion == 0
    await migrate_maa_update_channel(config, data_path=tmp_path / "data")
    assert config.Update.Channel == channel
    assert config.Update.ChannelMigrationVersion == 1
    # A later user choice is authoritative even if the native GUI still says Beta.
    await config.update(type(config).model_validate({"Update": {"Channel": "stable"}}))
    await migrate_maa_update_channel(config, data_path=tmp_path / "data")
    assert config.Update.Channel == "stable"


@pytest.mark.asyncio
async def test_explicit_channel_does_not_trigger_migration(tmp_path):
    from tests.config_support import activate_config

    config = MaaConfig.build(payload={"Update": {"Channel": "beta"}})
    await activate_config(config)
    assert config.Update.ChannelMigrationVersion == 1
    await migrate_maa_update_channel(config, data_path=tmp_path / "data")
    assert config.Update.Channel == "beta"


@pytest.mark.parametrize("version", ["v1.11", "v2.1", "v2.2"])
def test_cold_start_rejects_legacy_maaend_without_plugin(tmp_path, version):
    """缺插件只隔离 MaaEnd，原账号、计划、队列引用及其他托管均保留。"""
    source_root = Path(__file__).resolve().parents[2]
    code = r"""
import asyncio
import json
import sqlite3
import sys
from unittest.mock import AsyncMock, patch

from app.core import Config, Plugin
from app.plugin import uv
from app.plugin.runtime import discover
from app.models.config import GeneralConfig
from app.task.general.registration import build_config_handler
from app.utils import io

Config.bind_script_config_handler(GeneralConfig, build_config_handler())
version = sys.argv[1]
legacy = version == "v1.11"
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
    return {"instances": index, **data} if legacy else {"order": index, "data": data}

account = {"Info": {"Name": "旧 MaaEnd 账号", "SanityMode": plan}}
accounts = {"UserData": indexed((user, "MaaEndUserConfig", account))}
items = {"QueueItem": indexed(
    (first, "QueueItem", {"Info": {"ScriptId": script}}),
    (second, "QueueItem", {"Info": {"ScriptId": general}}),
)}
scripts = indexed(
    (script, "MaaEndConfig", {"Info": {"Name": "旧 MaaEnd 托管"},
        **({"SubConfigsInfo": accounts} if legacy else accounts)}),
    (general, "GeneralConfig", {"Info": {"Name": "原通用托管"}}),
)
plans = indexed((plan, "MaaEndPlanConfig", {"Info": {"Name": "旧 MaaEnd 计划"}}))
queues = indexed((queue, "QueueConfig", {"SubConfigsInfo": items} if legacy else items))
originals = {}
for old, new, body in (
    ("ScriptConfig.json", "scripts.yaml", scripts),
    ("PlanConfig.json", "plans.yaml", plans),
    ("QueueConfig.json", "queues.yaml", queues),
):
    path = Config.config_path / (old if legacy else new)
    io.write_file(path, body)
    originals[path.name] = path.read_bytes()
with sqlite3.connect(Config.database_path) as db:
    db.execute("CREATE TABLE version(v text)")
    db.execute("INSERT INTO version VALUES (?)", (version,))
db.close()
if legacy:
    # 旧历史库还用整数编号，正常启动时也要完成宿主自己的升级。
    with sqlite3.connect(Config.data_path / "history.db") as db:
        db.execute("CREATE TABLE records(id INTEGER PRIMARY KEY)")
    db.close()

async def install(spec, **kwargs):
    assert spec == "auto-mas-maaend-adapter", spec
    raise OSError("installation unavailable")

async def run():
    try:
        with (
            patch.object(uv, "install", install),
            patch.object(uv, "prepare_environment", AsyncMock()),
        ):
            await Config.check_data(prepare_plugins=Plugin.initialize)
        raise AssertionError("插件安装失败未中止启动")
    except OSError as error:
        assert "installation unavailable" in str(error), error
        assert {name: (Config.config_path / name).read_bytes() for name in originals} == originals
        with sqlite3.connect(Config.database_path) as db:
            assert db.execute("SELECT v FROM version").fetchone()[0] == version
    finally:
        await Plugin.shutdown()

asyncio.run(run())
"""
    result = subprocess.run(
        [sys.executable, "-c", code, version],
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


@pytest.mark.parametrize(
    ("version", "include_hsr"),
    [
        ("v1.11", False),
        ("v2.1", False),
        ("v2.2", False),
        ("v2.1", True),
        ("v2.2", True),
    ],
)
def test_cold_start_rejects_legacy_oknte_without_plugin(tmp_path, version, include_hsr):
    """插件安装失败时中止启动并保留旧档，重试后由公开 wheel 接手。"""
    source_root = Path(__file__).resolve().parents[2]
    code = r"""
import asyncio
import json
import shutil
import sqlite3
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

from app.config import config_manager
from app.core import Config, Plugin
from app.plugin import uv
from app.plugin.runtime import discover
from app.models.config import GeneralConfig
from app.task.general.registration import build_config_handler
from app.utils import io

Config.bind_script_config_handler(GeneralConfig, build_config_handler())
version = sys.argv[1]
include_hsr = sys.argv[2] == "True"
legacy = version == "v1.11"
script = "7f2b1f31-9a44-4d13-8b9e-19f7d2c3a201"
plan = "7f2b1f31-9a44-4d13-8b9e-19f7d2c3a202"
user = "7f2b1f31-9a44-4d13-8b9e-19f7d2c3a203"
general = "7f2b1f31-9a44-4d13-8b9e-19f7d2c3a204"
queue = "7f2b1f31-9a44-4d13-8b9e-19f7d2c3a205"
first = "7f2b1f31-9a44-4d13-8b9e-19f7d2c3a206"
second = "7f2b1f31-9a44-4d13-8b9e-19f7d2c3a207"
hsr = "7f2b1f31-9a44-4d13-8b9e-19f7d2c3a208"
hsr_user = "7f2b1f31-9a44-4d13-8b9e-19f7d2c3a209"
third = "7f2b1f31-9a44-4d13-8b9e-19f7d2c3a210"
fixture = Path(sys.argv[3])

async def recover():
    # 只模拟装包传输。宿主发现、身份检查、加载、启用和旧配置接手使用正式 wheel。
    assert not (uv.site_dir(activate=False) / "auto_mas_oknte_adapter").exists()
    calls = []

    async def install(spec, *, plugin_name, **kwargs):
        assert (spec, plugin_name) == ("auto-mas-oknte-adapter", "oknte_adapter")
        calls.append(spec)
        site = uv.site_dir()
        for name in (
            "auto_mas_oknte_adapter",
            "auto_mas_oknte_adapter-0.1.0.dist-info",
        ):
            shutil.copytree(fixture / name, site / name)
        return False

    with (
        patch.object(Config, "VERSION", "v5.10.0-beta.2"),
        patch.object(uv, "install", install),
        patch.object(uv, "prepare_environment", AsyncMock()),
    ):
        try:
            await Config.check_data(prepare_plugins=Plugin.initialize)
            assert calls == ["auto-mas-oknte-adapter"]
            record = Config.plugin_registry.by_name("oknte_adapter")
            assert record.info.version == "0.1.0"
            assert Config.ScriptConfig[general].Info.Name == "原通用托管"
            adapter = Config.ScriptConfig[script]
            account = adapter.UserData[user]
            assert type(adapter).__module__.startswith("auto_mas_oknte_adapter.")
            assert account.Info.Name == "旧 OkNte 账号"
            assert str(account.Info.PlanMode) == plan
            migrated_plan = Config.PlanConfig[plan]
            assert migrated_plan.Info.Name == "旧 OkNte 计划"
            assert migrated_plan.Info.Mode == "Weekly"
            assert migrated_plan.Monday.Key.Configs["DailyRoutineTaskConfigs.json"]["daily_anomaly"]["目标消耗体力"] == 200
            assert [str(item.Info.ScriptId) for item in Config.QueueConfig[queue].QueueItem.values()] == [script, general]
            await Config.update_plan(plan, {"Info": {"Name": "恢复后的计划"}})
            await config_manager.flush()
            saved = io.read_dict_file(Config.config_path / "plans.yaml")
            assert saved["data"][plan]["Info"]["Name"] == "恢复后的计划"
        finally:
            await Plugin.shutdown()


source_projects = discover._source_projects
checkout_plugins = (Config.source_path / "plugins").resolve()
discover._source_projects = lambda: {
    project for project in source_projects()
    if project.parent != checkout_plugins or project.name == "auto_mas_core"
}

if sys.argv[4] == "recover":
    asyncio.run(recover())
    raise SystemExit(0)

def indexed(*entries):
    index = [{"uid": uid, "type": kind} for uid, kind, _ in entries]
    data = {uid: value for uid, _, value in entries}
    return {"instances": index, **data} if legacy else {"order": index, "data": data}

account = {"Info": {"Name": "旧 OkNte 账号", "PlanMode": plan}}
accounts = {"UserData": indexed((user, "OkNteUserConfig", account))}
hsr_entry = {
    "Info": {"Name": "旧星铁托管", "M7APath": "M7A", "SRAPath": "SRA"},
    "UserData": indexed((hsr_user, "HSRUserConfig", {"Info": {"Name": "旧星铁账号"}})),
}
items = {"QueueItem": indexed(
    (first, "QueueItem", {"Info": {"ScriptId": script}}),
    (second, "QueueItem", {"Info": {"ScriptId": general}}),
    *([(third, "QueueItem", {"Info": {"ScriptId": hsr}})] if include_hsr else []),
)}
scripts = indexed(
    (script, "OkNteConfig", {"Info": {"Name": "旧 OkNte 托管"},
        **({"SubConfigsInfo": accounts} if legacy else accounts)}),
    (general, "GeneralConfig", {"Info": {"Name": "原通用托管"}}),
    *([(hsr, "HSRConfig", hsr_entry)] if include_hsr else []),
)
plan_document = {
    "Info": {"Name": "旧 OkNte 计划", "Mode": "Weekly"},
    "Monday": {"Key": {"Configs": {
        "DailyRoutineTaskConfigs.json": {"daily_anomaly": {"目标消耗体力": 200}},
    }}},
}
plans = indexed((plan, "OkNtePlanConfig", plan_document))
queues = indexed((queue, "QueueConfig", {"SubConfigsInfo": items} if legacy else items))
originals = {}
for old, new, body in (
    ("ScriptConfig.json", "scripts.yaml", scripts),
    ("PlanConfig.json", "plans.yaml", plans),
    ("QueueConfig.json", "queues.yaml", queues),
):
    path = Config.config_path / (old if legacy else new)
    io.write_file(path, body)
    originals[path.name] = path.read_bytes()
with sqlite3.connect(Config.database_path) as db:
    db.execute("CREATE TABLE version(v text)")
    db.execute("INSERT INTO version VALUES (?)", (version,))
db.close()
if legacy:
    with sqlite3.connect(Config.data_path / "history.db") as db:
        db.execute("CREATE TABLE records(id INTEGER PRIMARY KEY)")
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
            await Config.check_data(prepare_plugins=Plugin.initialize)
        raise AssertionError("插件安装失败未中止启动")
    except OSError as error:
        assert "installation unavailable" in str(error), error
        assert len(attempted) == 1, attempted
        assert attempted[0] in {"auto-mas-oknte-adapter", "auto-mas-hsr-adapter"}
        assert {name: (Config.config_path / name).read_bytes() for name in originals} == originals
        with sqlite3.connect(Config.database_path) as db:
            assert db.execute("SELECT v FROM version").fetchone()[0] == version
    finally:
        await Plugin.shutdown()

asyncio.run(run())
"""
    phases = ["fail"]
    if not include_hsr and version in {"v1.11", "v2.2"}:
        phases.append("recover")
    for phase in phases:
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                code,
                version,
                str(include_hsr),
                str(source_root / ".test-plugins"),
                phase,
            ],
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
        assert result.returncode == 0, f"{phase}: {result.stdout}{result.stderr}"
