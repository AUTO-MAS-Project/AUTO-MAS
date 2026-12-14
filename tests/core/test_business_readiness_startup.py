"""真实启动链：必需插件缺失或未就绪时按插件加载阶段失败，配置原样保留；就绪时照常启用。

每个用例在独立子进程里跑真实的 ``Config.check_data`` / ``init_config``（见
``tests/support/business_startup.py``）。已装插件来自临时目录或 ``.test-plugins``。
"""

import shutil
import sqlite3
import sysconfig
from contextlib import closing
from pathlib import Path

import pytest

from tests.support.business_startup import REPO, run_startup

TEST_PLUGINS = REPO / ".test-plugins"
T05 = REPO / "docs/testing/t05/legacy-maaend"
T05_NAMES = ("scripts.yaml", "plans.yaml", "queues.yaml")
SCRIPT, PLAN, ACCOUNT, GENERAL, QUEUE, ITEM, CONTROL = (
    f"6f2b1f31-9a44-4d13-8b9e-19f7d2c3a10{i}" for i in range(1, 8)
)

MODES = pytest.mark.parametrize("managed", [False, True], ids=["ordinary", "managed"])


def require_test_plugins() -> Path:
    if not (TEST_PLUGINS / "auto_mas_maaend_adapter").is_dir():
        raise AssertionError(
            "缺少 .test-plugins：先运行 scripts/prepare_test_plugins.py"
        )
    return TEST_PLUGINS


def legacy_root(root: Path, version: str = "v2.2") -> Path:
    """在 ``root`` 下放好 T05 的三份配置和只记录 ``version`` 的数据库。"""
    shutil.copytree(T05, root / "config")
    (root / "data").mkdir()
    with closing(sqlite3.connect(root / "data/data.db")) as db, db:
        db.execute("CREATE TABLE version(v text)")
        db.execute("INSERT INTO version VALUES (?)", (version,))
    return root


def data_version(root: Path) -> str:
    with closing(sqlite3.connect(root / "data/data.db")) as db:
        return db.execute("SELECT v FROM version").fetchone()[0]


def snapshot(root: Path) -> dict[str, bytes]:
    return {name: (root / "config" / name).read_bytes() for name in T05_NAMES}


def check_references(root: Path) -> None:
    """迁移后 UID、账号、计划和队列引用仍能互相定位。"""
    import yaml

    scripts, plans, queues = (
        yaml.safe_load((root / "config" / name).read_text(encoding="utf-8"))["data"]
        for name in T05_NAMES
    )
    account = scripts[SCRIPT]["UserData"]["data"][ACCOUNT]
    assert account["Info"]["SanityMode"] == PLAN, account
    assert plans[PLAN]["ALL"]["Key"]["OperatorProgression"] == "T-Creds"
    assert GENERAL in scripts
    items = queues[QUEUE]["QueueItem"]
    assert [item["uid"] for item in items["order"]] == [ITEM, CONTROL]
    assert items["data"][ITEM]["Info"]["ScriptId"] == SCRIPT
    assert items["data"][CONTROL]["Info"]["ScriptId"] == GENERAL


def site_of(root: Path, managed: bool) -> Path:
    """普通启动的插件目录，或按当前平台 venv 布局的受管 site-packages。"""
    if managed:
        venv = root / "app-root/runtime/environment/venv"
        return Path(
            sysconfig.get_path(
                "purelib", "venv", vars={"base": str(venv), "platbase": str(venv)}
            )
        )
    return root / "plugins/pypi/site-packages"


def copy_maaend(site: Path) -> None:
    """把 ``.test-plugins`` 里的 MaaEnd 适配包与解析库原样放进 ``site``。"""
    source = require_test_plugins()
    site.mkdir(parents=True, exist_ok=True)
    for pattern in (
        "auto_mas_maaend_adapter",
        "auto_mas_maaend_adapter-*.dist-info",
        "maafw_interface",
        "auto_mas_maafw_interface-*.dist-info",
    ):
        (path,) = source.glob(pattern)
        if not (site / path.name).exists():
            shutil.copytree(path, site / path.name)


def remove_maaend(site: Path) -> None:
    """按 RECORD 撤掉 MaaEnd 适配包，模拟非主动缺包；共享的解析库保留。"""
    (dist,) = site.glob("auto_mas_maaend_adapter-*.dist-info")
    tops = {
        line.split(",", 1)[0].split("/", 1)[0]
        for line in (dist / "RECORD").read_text(encoding="utf-8").splitlines()
        if line
    }
    for name in tops:
        path = site / name
        if path.is_dir():
            shutil.rmtree(path)
        elif path.is_file():
            path.unlink()


def forget_plugin(root: Path, plugin_id: str) -> None:
    """从插件注册表删掉一条记录，模拟注册表里从没登记过它的 v2.3 旧档。"""
    import yaml

    path = root / "config" / "plugin_registry.yaml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    (uid,) = (
        uid
        for uid, entry in document["data"].items()
        if entry["info"]["plugin_name"] == plugin_id
    )
    del document["data"][uid]
    document["order"] = [item for item in document["order"] if item["uid"] != uid]
    path.write_text(yaml.safe_dump(document, allow_unicode=True), encoding="utf-8")


# MuMu 模拟器游戏配置：games.yaml 引用 mumu_adapter。
_MUMU_GAME = r"""
game = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a301"
io.write_file(Config.config_path / "scripts.yaml", {"order": [], "data": {}})
io.write_file(Config.config_path / "games.yaml", {
    "order": [{"uid": game, "type": "MuMuGame"}],
    "data": {game: {"Info": {"Name": "MuMu 模拟器"}}},
})
names = ("scripts.yaml", "games.yaml")
"""

# 通用模拟器游戏配置：games.yaml 引用 general_emulator_adapter，各平台都能启用。
_GENERAL_GAME = r"""
game = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a302"
io.write_file(Config.config_path / "scripts.yaml", {"order": [], "data": {}})
io.write_file(Config.config_path / "games.yaml", {
    "order": [{"uid": game, "type": "GeneralGame"}],
    "data": {game: {"Info": {"Name": "通用模拟器"}}},
})
names = ("scripts.yaml", "games.yaml")
"""


@MODES
def test_t05_legacy_without_maaend_fails_as_plugin_load(tmp_path, managed):
    """T05 v2.2 旧档、MaaEnd 不在环境：按插件加载失败，三份配置与数据版本原样。

    受管启动不在进程内装包，直接列出缺的专项；普通启动仍走旧档升级的进程内补装，
    装不上时同样列出缺的专项。
    """
    root = legacy_root(tmp_path / "user")
    original = snapshot(root)
    site = tmp_path / "managed-site"
    site.mkdir()
    body = r"""
require_absent("auto-mas-maaend-adapter")
managed = bool(os.getenv("AUTO_MAS_OPERATION_ID"))

async def run():
    try:
        with no_install(unavailable=not managed):
            await Config.check_data(prepare_plugins=Plugin.initialize)
        raise AssertionError("缺必需插件未中止启动")
    except AssertionError:
        raise
    except Exception as error:
        failure = settle_business_failure(error)
        assert (failure.stage, failure.code) == (
            "plugin_load", "BUSINESS_REQUIRED_PLUGIN_MISSING"
        ), (failure, repr(error))
        assert missing_of(error) == [
            ("maaend_adapter", "auto-mas-maaend-adapter", "not_installed")
        ], failure.missing
        assert installs == ([] if managed else ["install"]), installs

asyncio.run(main(run))
"""
    run_startup(root, body, managed=managed, managed_site=site if managed else None)
    assert snapshot(root) == original
    assert data_version(root) == "v2.2"


@MODES
def test_t05_reinstall_after_registry_loses_record_is_enabled(tmp_path, managed):
    """补包迁到 v2.3 → 撤包 → 注册表也没有了记录再补包：按存量配置要求启用，照常就绪。

    原注册表里没有记录就没有用户的停用意图；撤包期间的启动按 ``not_installed`` 拦住。
    """
    root = legacy_root(tmp_path / "user")
    site = site_of(root, managed)
    ready = r"""
async def run():
    with no_install():
        await Config.check_data(prepare_plugins=Plugin.initialize)
    record = Config.plugin_registry.by_name("maaend_adapter")
    assert (record.info.source, record.info.state, record.info.enabled) == (
        "installed", PluginState.ENABLED, True
    ), record.info

asyncio.run(main(run))
"""
    missing = r"""
async def run():
    try:
        with no_install():
            await Config.check_data(prepare_plugins=Plugin.initialize)
        raise AssertionError("撤包后未中止启动")
    except BusinessStartupError as error:
        assert missing_of(error) == [
            ("maaend_adapter", "auto-mas-maaend-adapter", "not_installed")
        ], error.missing

asyncio.run(main(run))
"""
    kwargs = {"managed": managed, "managed_site": site if managed else None}
    copy_maaend(site)
    run_startup(root, ready, **kwargs)
    assert data_version(root) == "v2.3"
    check_references(root)
    migrated = snapshot(root)

    remove_maaend(site)
    run_startup(root, missing, **kwargs)
    assert snapshot(root) == migrated

    forget_plugin(root, "maaend_adapter")
    copy_maaend(site)
    run_startup(root, ready, **kwargs)
    assert data_version(root) == "v2.3"
    check_references(root)


@MODES
def test_v23_configured_game_adapter_missing_fails_as_plugin_load(tmp_path, managed):
    """v2.3 的 games.yaml 配了 MuMu 但没装游戏适配器：按插件加载阶段列出该包，配置不变。"""
    body = (
        _MUMU_GAME
        + r"""
originals = {name: (Config.config_path / name).read_bytes() for name in names}
data_version("v2.3")

async def run():
    try:
        with no_install():
            await Config.init_config(prepare_plugins=Plugin.initialize)
        raise AssertionError("已配置游戏的适配器缺失未中止启动")
    except BusinessStartupError as error:
        failure = settle_business_failure(error)
        assert (failure.stage, failure.code) == (
            "plugin_load", "BUSINESS_REQUIRED_PLUGIN_MISSING"
        ), failure
        assert missing_of(error) == [
            ("mumu_adapter", "auto-mas-mumu-adapter", "not_installed")
        ], failure.missing
        for name in names:
            assert (Config.config_path / name).read_bytes() == originals[name], name
        assert data_version() == "v2.3"

asyncio.run(main(run))
"""
    )
    site = tmp_path / "managed-site"
    site.mkdir()
    run_startup(tmp_path, body, managed=managed, managed_site=site if managed else None)


def test_managed_first_start_enables_preset_adapters(tmp_path):
    """受管首次启动：Runtime 换入的预置游戏适配器由 Python 加载并启用，不在进程内装包。

    当前平台用不了的预置适配器（插件自己的 ``pre_enable`` 拒绝，例如仅限 Windows 的
    几项在其他平台上）启用失败只记警告，首次启动照常完成，与普通启动的首次安装一致。
    哪些插件用不了由插件自己的平台判定推出，用例不另维护名单。
    """
    body = r"""
from app.core.config.upgrade import default_game_plugins


async def refuses_this_platform(record):
    # 插件元数据不声明平台，平台判定写在 pre_enable 里：不建实例，只跑这一步。
    plugin = record._plugin_cls.__new__(record._plugin_cls)
    try:
        await plugin.pre_enable()
    except RuntimeError:
        return True
    return False


async def run():
    with no_install():
        await Config.init_config(prepare_plugins=Plugin.initialize)
    presets = [name for name, _ in default_game_plugins()]
    assert "general_emulator_adapter" in presets
    states, refused = {}, set()
    for name in presets:
        record = Config.plugin_registry.by_name(name)
        assert record is not None and record._plugin_cls is not None, name
        states[name] = (record.info.enabled, record.info.state)
        if await refuses_this_platform(record):
            refused.add(name)
    # 跨平台的通用模拟器任何平台都能用；Windows 上所有预置适配器都能用。
    assert "general_emulator_adapter" not in refused, refused
    if sys.platform == "win32":
        assert not refused, refused
    expected = {
        name: (False, PluginState.DISABLED)
        if name in refused
        else (True, PluginState.ENABLED)
        for name in presets
    }
    assert states == expected, states
    # 预置清单以外的已装插件维持默认停用。
    other = Config.plugin_registry.by_name("maa_adapter")
    assert other is not None and not other.info.enabled

asyncio.run(main(run))
"""
    run_startup(tmp_path, body, managed=True, managed_site=require_test_plugins())


def test_user_disabled_game_adapter_is_reported_disabled(tmp_path):
    """用户自己停用了配置仍在引用的适配器：不替用户启用，按 disabled 报告，配置不变。"""
    site = require_test_plugins()
    setup = (
        _GENERAL_GAME
        + r"""
data_version("v2.3")

async def run():
    with no_install():
        await Config.check_data(prepare_plugins=Plugin.initialize)

asyncio.run(main(run))
"""
    )
    run_startup(tmp_path, setup, managed=True, managed_site=site)
    check = r"""
# 用户之前在插件中心停用了它：注册表里留着 enabled: false 的记录。
registry = Config.config_path / "plugin_registry.yaml"
document = io.read_dict_file(registry)
for entry in document["data"].values():
    if entry["info"]["plugin_name"] == "general_emulator_adapter":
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
        assert missing_of(error) == [
            ("general_emulator_adapter", "auto-mas-general-emulator-adapter", "disabled")
        ], error.missing
        for name in names:
            assert (Config.config_path / name).read_bytes() == originals[name], name

asyncio.run(main(run))
"""
    run_startup(tmp_path, check, managed=True, managed_site=site)


@MODES
def test_stale_package_then_compliant_package_is_taken_over(tmp_path, managed):
    """先补到低于下限的旧包失败、正常退出 → 换合规包重启：应就绪并启用。

    注册表原本没有这条记录：失败那次由发现自动登记成停用记录并随正常退出刷盘，
    标记说明它不是用户停用的。从 v2.3 旧档起步，不重复验证 v2.2 迁移。
    """
    root = legacy_root(tmp_path / "user", version="v2.3")
    site = site_of(root, managed)
    kwargs = {"managed": managed, "managed_site": site if managed else None}
    baseline = snapshot(root)
    _fake_installed_plugin(site, "auto-mas-maaend-adapter", "maaend_adapter", "0.1.0")
    stale = r"""
async def run():
    try:
        with no_install(unavailable=True):
            await Config.check_data(prepare_plugins=Plugin.initialize)
        raise AssertionError("低于下限的旧包未中止启动")
    except BusinessStartupError as error:
        assert missing_of(error) == [
            ("maaend_adapter", "auto-mas-maaend-adapter", "version_mismatch")
        ], error.missing
    record = Config.plugin_registry.by_name("maaend_adapter")
    assert (record.info.enabled, record.info.auto_registered) == (False, True), (
        record.info
    )

asyncio.run(main(run))
"""
    run_startup(root, stale, **kwargs)
    assert snapshot(root) == baseline
    assert data_version(root) == "v2.3"

    # 换成合规包后重启：按自动登记接手，启用并清除标记。
    for path in site.glob("auto_mas_maaend_adapter*"):
        shutil.rmtree(path)
    copy_maaend(site)
    ready = r"""
async def run():
    with no_install():
        await Config.check_data(prepare_plugins=Plugin.initialize)
    record = Config.plugin_registry.by_name("maaend_adapter")
    assert (record.info.state, record.info.enabled, record.info.auto_registered) == (
        PluginState.ENABLED, True, False
    ), record.info

asyncio.run(main(run))
"""
    run_startup(root, ready, **kwargs)
    check_references(root)
    assert data_version(root) == "v2.3"


def test_user_disabled_discovered_adapter_stays_disabled(tmp_path):
    """自动登记的记录被用户点过停用：换合规包重启也不替用户启用，照报 disabled。"""
    root = legacy_root(tmp_path / "user", version="v2.3")
    site = site_of(root, managed=False)
    baseline = snapshot(root)
    _fake_installed_plugin(site, "auto-mas-maaend-adapter", "maaend_adapter", "0.1.0")
    stale = r"""
async def run():
    try:
        with no_install(unavailable=True):
            await Config.check_data(prepare_plugins=Plugin.initialize)
        raise AssertionError("低于下限的旧包未中止启动")
    except BusinessStartupError as error:
        assert missing_of(error) == [
            ("maaend_adapter", "auto-mas-maaend-adapter", "version_mismatch")
        ], error.missing
    record = Config.plugin_registry.by_name("maaend_adapter")
    assert (record.info.enabled, record.info.auto_registered) == (False, True), (
        record.info
    )
    # 用户在插件中心对这条还没接手成功的记录点了停用。
    await Plugin.disable(record)
    assert (record.info.enabled, record.info.auto_registered) == (False, False)

asyncio.run(main(run))
"""
    run_startup(root, stale)
    assert snapshot(root) == baseline

    for path in site.glob("auto_mas_maaend_adapter*"):
        shutil.rmtree(path)
    copy_maaend(site)
    disabled = r"""
async def run():
    try:
        with no_install():
            await Config.check_data(prepare_plugins=Plugin.initialize)
        raise AssertionError("用户停用的必需插件未中止启动")
    except BusinessStartupError as error:
        assert missing_of(error) == [
            ("maaend_adapter", "auto-mas-maaend-adapter", "disabled")
        ], error.missing

asyncio.run(main(run))
"""
    run_startup(root, disabled)
    assert snapshot(root) == baseline


def _fake_installed_plugin(site, package: str, plugin_id: str, version: str) -> None:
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


def test_below_minimum_adapter_lists_version_mismatch(tmp_path):
    """受管启动时存量配置要的专项低于迁移期下限：列入缺包清单，不在导入前笼统失败。"""
    site = tmp_path / "managed-site"
    _fake_installed_plugin(site, "auto-mas-maa-adapter", "maa_adapter", "0.1.0")
    body = r"""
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
        failure = settle_business_failure(error)
        assert (failure.stage, failure.code) == (
            "plugin_load", "BUSINESS_REQUIRED_PLUGIN_MISSING"
        ), failure
        assert failure.to_health()["missingPackages"] == [{
            "packageName": "auto-mas-maa-adapter",
            "pluginId": "maa_adapter",
            "installedVersion": "0.1.0",
            "reason": "version_mismatch",
            "errorType": None,
        }], failure.missing
        assert path.read_bytes() == original
        assert data_version() == "v2.3"

asyncio.run(main(run))
"""
    run_startup(tmp_path, body, managed=True, managed_site=site)
