"""真实启动链：存量配置引用的专项插件缺失时按插件加载阶段失败，配置原样保留。"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

OPERATION_ID = "01K9T1S000B2C3D4E5F6G7H8J9"


@pytest.mark.parametrize("managed", [False, True], ids=["ordinary", "managed"])
def test_missing_referenced_plugin_fails_as_plugin_load(tmp_path, managed):
    source_root = Path(__file__).resolve().parents[2]
    code = r"""
import asyncio
import sqlite3
import sys
from unittest.mock import AsyncMock, patch

from app.core import Config, Plugin
from app.core.business_readiness import BusinessStartupError, settle_business_failure
from app.core.config.upgrade import _minimum_version
from app.plugin import uv
from app.plugin.runtime import discover
from app.models.config import GeneralConfig
from app.task.general.registration import build_config_handler
from app.utils import io

managed = sys.argv[1] == "True"
Config.bind_script_config_handler(GeneralConfig, build_config_handler())

# 源码目录里只留 core，模拟专项插件不在当前环境。
source_projects = discover._source_projects
checkout_plugins = (Config.source_path / "plugins").resolve()
discover._source_projects = lambda: {
    project for project in source_projects()
    if project.parent != checkout_plugins or project.name == "auto_mas_core"
}

maa = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a201"
general = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a202"
scripts = {
    "order": [{"uid": maa, "type": "MaaConfig"}, {"uid": general, "type": "GeneralConfig"}],
    "data": {maa: {"Info": {"Name": "MAA"}}, general: {"Info": {"Name": "通用"}}},
}
path = Config.config_path / "scripts.yaml"
io.write_file(path, scripts)
original = path.read_bytes()
with sqlite3.connect(Config.database_path) as db:
    db.execute("CREATE TABLE version(v text)")
    db.execute("INSERT INTO version VALUES (?)", ("v2.3",))
db.close()

async def forbidden(*args, **kwargs):
    raise AssertionError("不得在进程内装包")

async def run():
    try:
        with (
            patch.object(uv, "install", forbidden),
            patch.object(Plugin, "install", forbidden),
            patch.object(uv, "prepare_environment", AsyncMock()),
        ):
            await Config.check_data(prepare_plugins=Plugin.initialize)
        raise AssertionError("缺必需插件未中止启动")
    except BusinessStartupError as error:
        failure = settle_business_failure(error, operation_id="__OPERATION__")
        assert failure.stage == "plugin_load", failure
        assert failure.code == "BUSINESS_REQUIRED_PLUGIN_MISSING", failure
        assert [
            (item.plugin_name, item.reason, item.source) for item in failure.missing
        ] == [("maa_adapter", "not_installed", "config")], failure.missing
        assert failure.missing[0].required_version == (
            f">={_minimum_version('maa_adapter')}"
        )
        assert path.read_bytes() == original
        with sqlite3.connect(Config.database_path) as db:
            assert db.execute("SELECT v FROM version").fetchone()[0] == "v2.3"
    finally:
        await Plugin.shutdown()

asyncio.run(run())
""".replace("__OPERATION__", OPERATION_ID)
    env = {
        **os.environ,
        "PYTHONPATH": str(source_root),
        "PYTHONIOENCODING": "utf-8",
        "AUTO_MAS_ENV": "development",
    }
    env.pop("AUTO_MAS_OPERATION_ID", None)
    env.pop("AUTO_MAS_RESTORE_MANIFEST", None)
    if managed:
        env["AUTO_MAS_OPERATION_ID"] = OPERATION_ID
        env["AUTO_MAS_APP_ROOT"] = str(tmp_path / "app-root")
    result = subprocess.run(
        [sys.executable, "-c", code, str(managed)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_corrupt_config_fails_as_config_migration(tmp_path):
    """配置文件损坏不当作缺插件，经 init_config 结算为配置迁移失败，原文件不变。"""
    source_root = Path(__file__).resolve().parents[2]
    code = r"""
import asyncio
import sqlite3
from unittest.mock import AsyncMock, patch

from app.core import Config, Plugin
from app.core.business_readiness import BusinessStartupError, settle_business_failure
from app.plugin import uv
from app.plugin.runtime import discover

source_projects = discover._source_projects
checkout_plugins = (Config.source_path / "plugins").resolve()
discover._source_projects = lambda: {
    project for project in source_projects()
    if project.parent != checkout_plugins or project.name == "auto_mas_core"
}
path = Config.config_path / "scripts.yaml"
path.write_text("order: [\n", encoding="utf-8")
original = path.read_bytes()
with sqlite3.connect(Config.database_path) as db:
    db.execute("CREATE TABLE version(v text)")
    db.execute("INSERT INTO version VALUES (?)", ("v2.3",))
db.close()

async def run():
    try:
        with patch.object(uv, "prepare_environment", AsyncMock()):
            await Config.init_config(prepare_plugins=Plugin.initialize)
        raise AssertionError("损坏的配置未中止启动")
    except AssertionError:
        raise
    except Exception as error:
        assert not isinstance(error, BusinessStartupError), error
        failure = settle_business_failure(error, operation_id=None)
        assert failure.stage == "config_migration", (failure, repr(error))
        assert failure.code == "BUSINESS_MIGRATION_FAILED"
        assert path.read_bytes() == original
    finally:
        await Plugin.shutdown()

asyncio.run(run())
"""
    env = {
        **os.environ,
        "PYTHONPATH": str(source_root),
        "PYTHONIOENCODING": "utf-8",
        "AUTO_MAS_ENV": "development",
    }
    env.pop("AUTO_MAS_OPERATION_ID", None)
    env.pop("AUTO_MAS_RESTORE_MANIFEST", None)
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
