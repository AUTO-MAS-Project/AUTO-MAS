"""真实配套专项接手旧配置及更新通道。"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from maa_adapter.config.script import MaaConfig

from app.core.config.upgrade import migrate_maa_update_channel


@pytest.mark.parametrize(
    ("failure", "current"),
    [("flush", False), ("install", True)],
    ids=["commit-fails", "bundled-source-removed"],
)
def test_startup_installs_before_loading_and_commits_upgrade(
    tmp_path, failure, current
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
current = sys.argv[3] == "True"
sys.path.insert(0, str(source / "plugins/auto_mas_core/src"))

from app.config import NodeState, config_manager
from app.core import Config, Plugin
from app.core.business_readiness import BusinessStartupError
from app.plugin import uv
from app.plugin.runtime import discover
from app.plugin.types import PluginState
from app.utils import io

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
fresh = not Config.database_path.exists()
if fresh:
    native = Path.cwd().with_name(Path.cwd().name + "-maa") / "config"
    native.mkdir(parents=True)
    io.write_file(native / "gui.new.json", {"Update": {"VersionType": "Beta"}})
    setting = {"Update": {"MirrorChyanCDK": "test-cdk"}}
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
        db.execute("INSERT INTO version VALUES (?)", ("v2.2" if current else "v2.1",))

script_file = Config.config_path / "scripts.yaml"
original = script_file.read_bytes()
installed_marker = Path.cwd() / "adapter-installed"
installed_before = installed_marker.exists()
with sqlite3.connect(Config.database_path) as db:
    pending = db.execute("SELECT v FROM version").fetchone()[0] == "v2.1"
installs = []
fixtures = source / ".test-plugins"
distribution = next(
    item for item in metadata.distributions(path=[str(fixtures)])
    if item.metadata["Name"] == "auto-mas-maa-adapter"
)
signflow = next(
    item for item in metadata.distributions(path=[str(fixtures)])
    if item.metadata["Name"] == "auto-mas-signflow"
)

async def install(spec, *, plugin_name, meta_id, dry_run=False, minimum=None, has_shared_environment_readers=None):
    assert spec == "auto-mas-maa-adapter>=0.1.4"
    installs.append(spec)
    if failure == "install":
        raise OSError("installation unavailable")
    site = uv.site_dir()
    info = f"auto_mas_maa_adapter-{distribution.version}.dist-info"
    # 真实安装会连同 MAA 声明的 SignFlow 服务提供方一起落盘。
    for name in ("maa_adapter", info, "signflow", f"auto_mas_signflow-{signflow.version}.dist-info"):
        shutil.copytree(
            fixtures / name, site / name, dirs_exist_ok=True,
            ignore=shutil.ignore_patterns("__pycache__"),
        )
    installed_marker.touch()

async def prepare():
    await Plugin.initialize()

async def run():
    flush = config_manager.flush if failure != "flush" else AsyncMock(side_effect=OSError("save unavailable"))
    # 迁移与生命周期走真实入口；依赖环境、装包传输及平台加解密在各自集成测试中覆盖。
    with (
        patch("app.utils.common.security.dpapi_encrypt", side_effect=lambda value: base64.b64encode(value.encode()).decode()),
        patch("app.utils.common.security.dpapi_decrypt", side_effect=lambda value: base64.b64decode(value).decode()),
        patch.object(uv, "install", install),
        patch.object(uv, "prepare_environment", AsyncMock()),
        patch.object(httpx.AsyncClient, "get", AsyncMock(return_value=httpx.Response(200, json={}))),
        patch.object(config_manager, "flush", flush),
    ):
        try:
            try:
                await Config.check_data(prepare_plugins=prepare)
            except (OSError, BusinessStartupError) as exc:
                if failure == "install":
                    # 首次从旧随附源码换到发行包失败时保持原配置；补装失败并入缺包清单。
                    assert isinstance(exc, BusinessStartupError), repr(exc)
                    assert str(exc.__cause__) == "installation unavailable"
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
                assert (backup / "scripts.yaml").is_file()
                with sqlite3.connect(backup / Config.database_path.name) as db:
                    assert db.execute("SELECT v FROM version").fetchone()[0] == "v2.1"
            assert installs == ([] if installed_before else ["auto-mas-maa-adapter>=0.1.4"])
            script = Config.ScriptConfig[sid]
            assert script.info.name == "原托管"
            assert list(map(str, script.users.keys())) == [uid]
            assert str(script.users[uid].stage.stage_mode) == pid
            assert list(map(str, Config.PlanConfig.keys())) == [pid]
            assert script.updates.takeover_migration_version == 1
            assert script.updates.channel_migration_version == 1
            assert script.updates.takeover_enabled == pending
            assert script.updates.channel == ("beta" if pending or current and not installed_before else "stable")
            info = Config.plugin_registry.by_name("maa_adapter").info
            assert info.state == PluginState.ENABLED
            assert info.source == "installed"
            assert info.version == distribution.version
            with sqlite3.connect(Config.database_path) as db:
                assert db.execute("SELECT v FROM version").fetchone()[0] == "v2.5"
            await script.update(type(script).model_validate({"updates": {"takeover_enabled": False, "channel": "stable"}}))
            await config_manager.flush()
        finally:
            await Plugin.shutdown()

asyncio.run(run())
"""
    for attempt in (failure, "none", "none"):
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                code,
                str(source_root),
                attempt,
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


@pytest.mark.asyncio
async def test_existing_channel_is_migrated_once(tmp_path):
    from tests.config_support import activate_config

    config_root = tmp_path / "maa" / "config"
    config_root.mkdir(parents=True)
    (config_root / "gui.new.json").write_text(
        json.dumps({"Update": {"VersionType": "Beta"}}), encoding="utf-8"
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
    assert config.updates.channel_migration_version == 0
    await migrate_maa_update_channel(config, data_path=tmp_path / "data")
    assert config.updates.channel == "beta"
    assert config.updates.channel_migration_version == 1
    # A later user choice is authoritative even if the native GUI still says Beta.
    await config.update(type(config).model_validate({"updates": {"channel": "stable"}}))
    await migrate_maa_update_channel(config, data_path=tmp_path / "data")
    assert config.updates.channel == "stable"


@pytest.mark.asyncio
async def test_explicit_channel_does_not_trigger_migration(tmp_path):
    from tests.config_support import activate_config

    config = MaaConfig.build(payload={"Update": {"Channel": "beta"}})
    await activate_config(config)
    assert config.updates.channel_migration_version == 1
    await migrate_maa_update_channel(config, data_path=tmp_path / "data")
    assert config.updates.channel == "beta"


def test_cold_start_rejects_legacy_oknte_without_plugin(tmp_path):
    """插件安装失败时中止启动并保留旧档，重试后由公开 wheel 接手。"""
    source_root = Path(__file__).resolve().parents[2]
    code = r"""
import asyncio
import shutil
import sqlite3
import sys
from importlib import metadata
from pathlib import Path
from unittest.mock import AsyncMock, patch

from app.config import config_manager
from app.core import Config, Plugin
from app.core.business_readiness import BusinessStartupError
from app.plugin import uv
from app.plugin.runtime import discover
from app.models.config import GeneralConfig
from app.task.general.registration import build_config_handler
from app.utils import io

Config.bind_script_config_handler(GeneralConfig, build_config_handler())
version = "v1.11"
script = "7f2b1f31-9a44-4d13-8b9e-19f7d2c3a201"
plan = "7f2b1f31-9a44-4d13-8b9e-19f7d2c3a202"
user = "7f2b1f31-9a44-4d13-8b9e-19f7d2c3a203"
general = "7f2b1f31-9a44-4d13-8b9e-19f7d2c3a204"
queue = "7f2b1f31-9a44-4d13-8b9e-19f7d2c3a205"
first = "7f2b1f31-9a44-4d13-8b9e-19f7d2c3a206"
second = "7f2b1f31-9a44-4d13-8b9e-19f7d2c3a207"
fixture = Path(sys.argv[1])
distribution = next(
    item for item in metadata.distributions(path=[str(fixture)])
    if item.metadata["Name"] == "auto-mas-oknte-adapter"
)

async def recover():
    # 只模拟装包传输。宿主发现、身份检查、启用和旧配置接手使用配套 wheel。
    assert not (uv.site_dir(activate=False) / "auto_mas_oknte_adapter").exists()
    calls = []

    async def install(spec, *, plugin_name, **kwargs):
        assert (spec, plugin_name) == ("auto-mas-oknte-adapter", "oknte_adapter")
        calls.append(spec)
        site = uv.site_dir()
        for name in (
            "auto_mas_oknte_adapter",
            f"auto_mas_oknte_adapter-{distribution.version}.dist-info",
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
            assert record.info.version == distribution.version
            assert Config.ScriptConfig[general].Info.Name == "原通用托管"
            adapter = Config.ScriptConfig[script]
            account = adapter.users[user]
            assert type(adapter).__module__.startswith("auto_mas_oknte_adapter.")
            assert account.info.name == "旧 OkNte 账号"
            assert str(account.info.plan_mode) == plan
            migrated_plan = Config.PlanConfig[plan]
            assert migrated_plan.info.name == "旧 OkNte 计划"
            assert migrated_plan.info.mode == "Weekly"
            assert migrated_plan.monday.key.configs["DailyRoutineTaskConfigs.json"]["daily_anomaly"]["目标消耗体力"] == 200
            assert [str(item.Info.ScriptId) for item in Config.QueueConfig[queue].QueueItem.values()] == [script, general]
            await Config.update_plan(plan, {"info": {"name": "恢复后的计划"}})
            await config_manager.flush()
            saved = io.read_dict_file(Config.config_path / "plans.yaml")
            assert saved["data"][plan]["info"]["name"] == "恢复后的计划"
        finally:
            await Plugin.shutdown()


source_projects = discover._source_projects
checkout_plugins = (Config.source_path / "plugins").resolve()
discover._source_projects = lambda: {
    project for project in source_projects()
    if project.parent != checkout_plugins or project.name == "auto_mas_core"
}

if sys.argv[2] == "recover":
    asyncio.run(recover())
    raise SystemExit(0)

def indexed(*entries):
    index = [{"uid": uid, "type": kind} for uid, kind, _ in entries]
    data = {uid: value for uid, _, value in entries}
    return {"instances": index, **data}

account = {"Info": {"Name": "旧 OkNte 账号", "PlanMode": plan}}
accounts = {"UserData": indexed((user, "OkNteUserConfig", account))}
items = {"QueueItem": indexed(
    (first, "QueueItem", {"Info": {"ScriptId": script}}),
    (second, "QueueItem", {"Info": {"ScriptId": general}}),
)}
scripts = indexed(
    (script, "OkNteConfig", {"Info": {"Name": "旧 OkNte 托管"},
        "SubConfigsInfo": accounts}),
    (general, "GeneralConfig", {"Info": {"Name": "原通用托管"}}),
)
plan_document = {
    "Info": {"Name": "旧 OkNte 计划", "Mode": "Weekly"},
    "Monday": {"Key": {"Configs": {
        "DailyRoutineTaskConfigs.json": {"daily_anomaly": {"目标消耗体力": 200}},
    }}},
}
plans = indexed((plan, "OkNtePlanConfig", plan_document))
queues = indexed((queue, "QueueConfig", {"SubConfigsInfo": items}))
originals = {}
for name, body in (
    ("ScriptConfig.json", scripts),
    ("PlanConfig.json", plans),
    ("QueueConfig.json", queues),
):
    path = Config.config_path / name
    io.write_file(path, body)
    originals[path.name] = path.read_bytes()
with sqlite3.connect(Config.database_path) as db:
    db.execute("CREATE TABLE version(v text)")
    db.execute("INSERT INTO version VALUES (?)", (version,))
db.close()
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
    except BusinessStartupError as error:
        # 补装失败并入缺包清单，原异常留在原因链里。
        assert "installation unavailable" in str(error.__cause__), repr(error.__cause__)
        assert attempted == ["auto-mas-oknte-adapter"]
        assert {name: (Config.config_path / name).read_bytes() for name in originals} == originals
        with sqlite3.connect(Config.database_path) as db:
            assert db.execute("SELECT v FROM version").fetchone()[0] == version
    finally:
        await Plugin.shutdown()

asyncio.run(run())
"""
    for phase in ("fail", "recover"):
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                code,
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
