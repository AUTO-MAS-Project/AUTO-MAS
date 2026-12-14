"""真实启动链：必需插件缺失或未就绪时按插件加载阶段失败，配置原样保留；就绪时照常启用。

每个用例在独立子进程里跑真实的 ``Config.check_data`` / ``init_config``。源码插件只留
core（``AUTO_MAS_DEV_PLUGINS``），已装插件来自临时目录或 ``.test-plugins`` 的锁定 wheel。
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
TEST_PLUGINS = REPO / ".test-plugins"
OPERATION_ID = "01K9T1S000B2C3D4E5F6G7H8J9"

# 各用例共用的子进程开头：受管 venv 发现范围、禁止进程内装包、读写数据版本。
_PRELUDE = r"""
import asyncio
import json
import os
import site
import sqlite3
import sys
from contextlib import ExitStack
from unittest.mock import AsyncMock, patch

if os.getenv("T11_MANAGED_SITE"):
    # 受管 venv 只发现它自己的 site-packages；这里换成给定目录。
    site.getsitepackages = lambda *a, **kw: [os.environ["T11_MANAGED_SITE"]]
    sys.path.insert(0, os.environ["T11_MANAGED_SITE"])

from app.core import Config, Plugin
from app.core.business_readiness import BusinessStartupError, settle_business_failure
from app.plugin import uv
from app.plugin.types import PluginState
from app.utils import io


def data_version(version=None):
    with sqlite3.connect(Config.database_path) as db:
        if version is not None:
            db.execute("CREATE TABLE version(v text)")
            db.execute("INSERT INTO version VALUES (?)", (version,))
        value = db.execute("SELECT v FROM version").fetchone()[0]
    db.close()
    return value


async def forbidden(*args, **kwargs):
    raise AssertionError("不得在进程内装包")


def no_install():
    stack = ExitStack()
    stack.enter_context(patch.object(uv, "install", forbidden))
    stack.enter_context(patch.object(Plugin, "install", forbidden))
    stack.enter_context(patch.object(uv, "prepare_environment", AsyncMock()))
    return stack


def failure_of(error):
    return settle_business_failure(error, operation_id=None)


def missing_of(failure):
    return [
        (item.plugin_name, item.package_name, item.reason, item.source)
        for item in failure.missing
    ]


async def main(run):
    try:
        await run()
    finally:
        await Plugin.shutdown()
"""


def _require_test_plugins() -> Path:
    if not (TEST_PLUGINS / "mumu_adapter").is_dir():
        pytest.fail("缺少 .test-plugins：先运行 scripts/prepare_test_plugins.py")
    return TEST_PLUGINS


def _run(
    tmp_path: Path,
    body: str,
    *,
    managed: bool = False,
    managed_site: Path | None = None,
    plugins_on_path: bool = False,
    args: tuple[str, ...] = (),
    timeout: float = 120,
) -> None:
    """在 ``tmp_path`` 里起子进程执行 ``_PRELUDE + body``，非零退出即失败。"""
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("AUTO_MAS_") or key == "AUTO_MAS_UV_EXE"
    }
    paths = [str(REPO)]
    if plugins_on_path:
        paths.append(str(_require_test_plugins()))
    env.update(
        PYTHONPATH=os.pathsep.join(paths),
        PYTHONIOENCODING="utf-8",
        AUTO_MAS_ENV="development",
        AUTO_MAS_DEV_PLUGINS="auto_mas_core",
    )
    if managed:
        env["AUTO_MAS_OPERATION_ID"] = OPERATION_ID
        env["AUTO_MAS_APP_ROOT"] = str(tmp_path / "app-root")
    if managed_site is not None:
        env["T11_MANAGED_SITE"] = str(managed_site)
    result = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", _PRELUDE + body, *args],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
    )
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-4000:]


def _fake_installed_plugin(site: Path, package: str, plugin_id: str, version: str):
    """只有元数据的已装发行包：启动在导入前就按版本拦下它。"""
    module = package.replace("-", "_")
    (site / module).mkdir(parents=True)
    (site / module / "__init__.py").write_text("", encoding="utf-8")
    info = site / f"{module}-{version}.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(
        "Metadata-Version: 2.1\n"
        f"Name: {package}\n"
        f"Version: {version}\n"
        f"Keywords: auto-mas-plugin,auto-mas-id:{plugin_id}\n"
        "Requires-Python: >=3.12\n\n",
        encoding="utf-8",
    )
    (info / "top_level.txt").write_text(f"{module}\n", encoding="utf-8")
    (info / "RECORD").write_text(f"{module}/__init__.py,,\n", encoding="utf-8")


@pytest.mark.parametrize("managed", [False, True], ids=["ordinary", "managed"])
def test_missing_referenced_plugin_fails_as_plugin_load(tmp_path, managed):
    body = r"""
from app.core.config.upgrade import _minimum_version

maa = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a201"
general = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a202"
from app.models.config import GeneralConfig
from app.task.general.registration import build_config_handler

Config.bind_script_config_handler(GeneralConfig, build_config_handler())
path = Config.config_path / "scripts.yaml"
io.write_file(path, {
    "order": [{"uid": maa, "type": "MaaConfig"}, {"uid": general, "type": "GeneralConfig"}],
    "data": {maa: {"Info": {"Name": "MAA"}}, general: {"Info": {"Name": "通用"}}},
})
original = path.read_bytes()
data_version("v2.3")

async def run():
    try:
        with no_install():
            await Config.check_data(prepare_plugins=Plugin.initialize)
        raise AssertionError("缺必需插件未中止启动")
    except BusinessStartupError as error:
        failure = failure_of(error)
        assert (failure.stage, failure.code) == (
            "plugin_load", "BUSINESS_REQUIRED_PLUGIN_MISSING"
        ), failure
        assert [(m.plugin_name, m.reason, m.source) for m in failure.missing] == [
            ("maa_adapter", "not_installed", "config")
        ], failure.missing
        assert failure.missing[0].required_version == f">={_minimum_version('maa_adapter')}"
        assert path.read_bytes() == original
        assert data_version() == "v2.3"

asyncio.run(main(run))
"""
    _run(tmp_path, body, managed=managed)


def test_corrupt_config_fails_as_config_migration(tmp_path):
    """配置文件损坏不当作缺插件，经 init_config 结算为配置迁移失败，原文件不变。"""
    body = r"""
path = Config.config_path / "scripts.yaml"
path.write_text("order: [\n", encoding="utf-8")
original = path.read_bytes()
data_version("v2.3")

async def run():
    try:
        with no_install():
            await Config.init_config(prepare_plugins=Plugin.initialize)
        raise AssertionError("损坏的配置未中止启动")
    except AssertionError:
        raise
    except Exception as error:
        assert not isinstance(error, BusinessStartupError), error
        failure = failure_of(error)
        assert (failure.stage, failure.code) == (
            "config_migration", "BUSINESS_MIGRATION_FAILED"
        ), (failure, repr(error))
        assert path.read_bytes() == original

asyncio.run(main(run))
"""
    _run(tmp_path, body)


def test_v22_takeover_load_failure_lists_plugin(tmp_path):
    """T05 的 v2.2 MaaEnd 旧档接手时适配插件加载失败：缺包清单报出该插件，配置与库不变。"""
    fixture = REPO / "docs/testing/t05/legacy-maaend"
    body = r"""
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

from app.plugin.errors import PluginPrecheckError
from app.plugin.types import PluginCodeDrift

fixture = Path(sys.argv[1])
secret = r"C:\Users\t11-probe\secret\adapter.py key=T11-FAKE-SECRET-0123456789abcdef"

names = ("scripts.yaml", "plans.yaml", "queues.yaml")
for name in names:
    shutil.copyfile(fixture / name, Config.config_path / name)
originals = {name: (Config.config_path / name).read_bytes() for name in names}
data_version("v2.2")

# MaaEnd 记为已装好的发行包，加载时被拒。
project = Path.cwd() / "site-packages"
(project / "auto_mas_maaend_adapter").mkdir(parents=True)
record = SimpleNamespace(
    info=SimpleNamespace(
        plugin_name="maaend_adapter",
        package_name="auto-mas-maaend-adapter",
        version="1.0.0",
        source="installed",
        state=PluginState.UNLOADED,
        code_drift=PluginCodeDrift.NORMAL,
        import_name="auto_mas_maaend_adapter",
    ),
    _plugin_cls=None,
    _project_dir=project,
)
registry = type(Config.plugin_registry)
real_by_name = registry.by_name
real_load = Plugin.load

def by_name(self, name):
    return record if name == "maaend_adapter" else real_by_name(self, name)

async def load(target, *args, **kwargs):
    if target is record:
        raise PluginPrecheckError(f"无法导入插件包: {secret}")
    return await real_load(target, *args, **kwargs)

async def run():
    try:
        with no_install(), patch.object(Plugin, "load", load), patch.object(
            registry, "by_name", by_name
        ):
            await Config.check_data(prepare_plugins=Plugin.initialize)
        raise AssertionError("必需插件加载失败未中止启动")
    except BusinessStartupError as error:
        failure = failure_of(error)
        assert (failure.stage, failure.code) == (
            "plugin_load", "BUSINESS_REQUIRED_PLUGIN_MISSING"
        ), failure
        assert [
            (m.plugin_name, m.reason, m.source, m.error_type) for m in failure.missing
        ] == [("maaend_adapter", "load_failed", "config", "PluginPrecheckError")]
        health = json.dumps([m.to_health() for m in failure.missing], ensure_ascii=False)
        assert "t11-probe" not in health and "T11-FAKE" not in health, health
        for name in names:
            assert (Config.config_path / name).read_bytes() == originals[name], name
        assert data_version() == "v2.2"

asyncio.run(main(run))
"""
    _run(tmp_path, body, args=(str(fixture),))


@pytest.mark.parametrize("managed", [False, True], ids=["ordinary", "managed"])
def test_v23_configured_game_adapter_missing_fails_as_plugin_load(tmp_path, managed):
    """v2.3 的 games.yaml 配了 MuMu 但没装游戏适配器：按插件加载阶段列出该包，配置不变。"""
    body = r"""
game = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a301"
io.write_file(Config.config_path / "scripts.yaml", {"order": [], "data": {}})
io.write_file(Config.config_path / "games.yaml", {
    "order": [{"uid": game, "type": "MuMuGame"}],
    "data": {game: {"Info": {"Name": "MuMu 模拟器"}}},
})
names = ("scripts.yaml", "games.yaml")
originals = {name: (Config.config_path / name).read_bytes() for name in names}
data_version("v2.3")

async def run():
    try:
        with no_install():
            await Config.init_config(prepare_plugins=Plugin.initialize)
        raise AssertionError("已配置游戏的适配器缺失未中止启动")
    except AssertionError:
        raise
    except Exception as error:
        failure = failure_of(error)
        assert isinstance(error, BusinessStartupError), (failure, repr(error))
        assert (failure.stage, failure.code) == (
            "plugin_load", "BUSINESS_REQUIRED_PLUGIN_MISSING"
        ), failure
        assert missing_of(failure) == [
            ("mumu_adapter", "auto-mas-mumu-adapter", "not_installed", "config")
        ], failure.missing
        for name in names:
            assert (Config.config_path / name).read_bytes() == originals[name], name
        assert data_version() == "v2.3"

asyncio.run(main(run))
"""
    _run(tmp_path, body, managed=managed)


def test_managed_first_start_enables_preset_adapters(tmp_path):
    """受管首次启动：Runtime 换入的预置游戏适配器由 Python 加载并启用，不在进程内装包。"""
    body = r"""
from app.core.config.upgrade import default_game_plugins

async def run():
    with no_install():
        await Config.init_config(prepare_plugins=Plugin.initialize)
    presets = [name for name, _ in default_game_plugins()]
    assert presets
    states = {}
    for name in presets:
        record = Config.plugin_registry.by_name(name)
        states[name] = record and (record.info.enabled, record.info.state)
    assert all(state == (True, PluginState.ENABLED) for state in states.values()), states
    # 预置清单以外的已装插件维持默认停用。
    other = Config.plugin_registry.by_name("maa_adapter")
    assert other is not None and not other.info.enabled

asyncio.run(main(run))
"""
    _run(tmp_path, body, managed=True, managed_site=_require_test_plugins())


@pytest.mark.parametrize("managed", [False, True], ids=["ordinary", "managed"])
def test_v23_newly_discovered_game_adapter_is_enabled(tmp_path, managed):
    """v2.3 注册表里没有 MuMu 的记录（例如补包后重启）：按存量配置要求启用后照常就绪。"""
    body = r"""
game = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a301"
io.write_file(Config.config_path / "scripts.yaml", {"order": [], "data": {}})
io.write_file(Config.config_path / "games.yaml", {
    "order": [{"uid": game, "type": "MuMuGame"}],
    "data": {game: {"Info": {"Name": "MuMu 模拟器"}}},
})
data_version("v2.3")

async def run():
    with no_install():
        await Config.check_data(prepare_plugins=Plugin.initialize)
    record = Config.plugin_registry.by_name("mumu_adapter")
    assert (record.info.enabled, record.info.state) == (True, PluginState.ENABLED)
    # 只启用配置要求的那一个，其余新发现的已装插件维持默认停用。
    other = Config.plugin_registry.by_name("ldplayer_adapter")
    assert other is not None and not other.info.enabled
    assert data_version() == "v2.3"

asyncio.run(main(run))
"""
    if managed:
        _run(tmp_path, body, managed=True, managed_site=_require_test_plugins())
    else:
        _run(tmp_path, body, plugins_on_path=True)


def test_user_disabled_game_adapter_is_reported_disabled(tmp_path):
    """用户自己停用了配置仍在引用的适配器：不替用户启用，按 disabled 报告，配置不变。"""
    site = _require_test_plugins()
    setup = r"""
game = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a301"
io.write_file(Config.config_path / "scripts.yaml", {"order": [], "data": {}})
io.write_file(Config.config_path / "games.yaml", {
    "order": [{"uid": game, "type": "MuMuGame"}],
    "data": {game: {"Info": {"Name": "MuMu 模拟器"}}},
})
data_version("v2.3")

async def run():
    with no_install():
        await Config.check_data(prepare_plugins=Plugin.initialize)

asyncio.run(main(run))
"""
    _run(tmp_path, setup, managed=True, managed_site=site)
    check = r"""
# 用户之前在插件中心停用了它：注册表里留着 enabled: false 的记录。
registry = Config.config_path / "plugin_registry.yaml"
document = io.read_dict_file(registry)
for entry in document["data"].values():
    if entry["info"]["plugin_name"] == "mumu_adapter":
        entry["info"].update(enabled=False, state="disabled")
io.write_file(registry, document)
names = ("scripts.yaml", "games.yaml")
originals = {name: (Config.config_path / name).read_bytes() for name in names}

async def run():
    try:
        with no_install():
            await Config.check_data(prepare_plugins=Plugin.initialize)
        raise AssertionError("用户停用的必需插件未中止启动")
    except BusinessStartupError as error:
        assert missing_of(failure_of(error)) == [
            ("mumu_adapter", "auto-mas-mumu-adapter", "disabled", "config")
        ], error.missing
        for name in names:
            assert (Config.config_path / name).read_bytes() == originals[name], name

asyncio.run(main(run))
"""
    _run(tmp_path, check, managed=True, managed_site=site)


def test_below_minimum_adapter_lists_version_mismatch(tmp_path):
    """受管启动时存量配置要的专项低于迁移期下限：列入缺包清单，不在导入前笼统失败。"""
    site = tmp_path / "managed-site"
    _fake_installed_plugin(site, "auto-mas-maa-adapter", "maa_adapter", "0.1.0")
    body = r"""
from app.core.config.upgrade import _minimum_version

maa = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a201"
path = Config.config_path / "scripts.yaml"
io.write_file(path, {
    "order": [{"uid": maa, "type": "MaaConfig"}],
    "data": {maa: {"Info": {"Name": "MAA"}}},
})
original = path.read_bytes()
data_version("v2.3")

async def run():
    try:
        with no_install():
            await Config.check_data(prepare_plugins=Plugin.initialize)
        raise AssertionError("低于下限的专项未中止启动")
    except BusinessStartupError as error:
        failure = failure_of(error)
        assert (failure.stage, failure.code) == (
            "plugin_load", "BUSINESS_REQUIRED_PLUGIN_MISSING"
        ), failure
        assert [
            (m.plugin_name, m.reason, m.installed_version, m.required_version, m.source)
            for m in failure.missing
        ] == [(
            "maa_adapter", "version_mismatch", "0.1.0",
            f">={_minimum_version('maa_adapter')}", "config",
        )], failure.missing
        assert path.read_bytes() == original
        assert data_version() == "v2.3"

asyncio.run(main(run))
"""
    _run(tmp_path, body, managed=True, managed_site=site)


# 经真实 main.main() 与应用 lifespan 读健康接口；各场景在后台初始化的不同位置注入失败。
_MAIN_CODE = r"""
import asyncio, json, sys, time
from pathlib import Path

import httpx
import uvicorn

out, scenario = Path(sys.argv[1]), sys.argv[2]


def boom(*args, **kwargs):
    raise OSError("injected")


async def serve(self, sockets=None):
    from app.core import Config, Downloads
    from app.core.config.upgrade_backup import UpgradeBackup

    if scenario == "long_error":
        async def explode(**kwargs):
            raise RuntimeError("x" * 200_000)

        Config.init_config = explode
    elif scenario == "downloads":
        Downloads.initialize = boom
    elif scenario == "begin_migration":
        UpgradeBackup.prepare = lambda self, on_backup=None: None
        UpgradeBackup.begin_migration = boom
    app = self.config.app
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t11"
        ) as client:
            deadline = time.monotonic() + 60
            while True:
                response = await client.get("/api/core/health")
                health = response.json()
                if health["businessStatus"] not in ("starting", "running"):
                    break
                assert time.monotonic() < deadline, health
                await asyncio.sleep(0.2)
    out.write_text(json.dumps({"health": health, "size": len(response.content)}))

uvicorn.Server.serve = serve
import main
main.main()
"""


@pytest.mark.parametrize(
    ("scenario", "stage"),
    [
        # 超长异常：后台错误与结算摘要都截断，健康响应整体远低于 64 KiB。
        ("long_error", "business_start"),
        # 触发器与下载中心不是插件，即使在插件准备里初始化，也不归 plugin_load。
        ("downloads", "business_start"),
        # 整包升级记不下迁移边界，迁移无法开始，归 config_migration。
        ("begin_migration", "config_migration"),
    ],
)
def test_background_failure_settles_in_health(tmp_path, scenario, stage):
    out = tmp_path / "health.json"
    root = tmp_path / "root"
    root.mkdir()
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("AUTO_MAS_") or key == "AUTO_MAS_UV_EXE"
    }
    env.update(
        PYTHONPATH=str(REPO),
        PYTHONIOENCODING="utf-8",
        AUTO_MAS_ENV="development",
        AUTO_MAS_SUPERVISED="1",
        AUTO_MAS_DEV_PLUGINS="auto_mas_core",
    )
    if scenario == "begin_migration":
        # 升级前备份只在发行态、由桌面带版本号拉起的非受管启动里进行。
        env.update(AUTO_MAS_ENV="production", AUTO_MAS_DESKTOP_VERSION="5.10.0")
    result = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", _MAIN_CODE, str(out), scenario],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert result.returncode == 0 and out.is_file(), result.stderr[-4000:]
    report = json.loads(out.read_text(encoding="utf-8"))
    health = report["health"]
    assert health["businessStatus"] == "failed", health
    assert health["businessFailure"]["stage"] == stage, health["businessFailure"]
    assert len(health["backgroundError"]) <= 301, len(health["backgroundError"])
    assert len(health["businessFailure"]["message"]) <= 301
    assert report["size"] < 64 * 1024
