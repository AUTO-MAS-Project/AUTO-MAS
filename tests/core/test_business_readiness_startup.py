"""真实启动链：必需插件缺失或未就绪时按插件加载阶段失败，配置原样保留；就绪时照常启用。

每个用例在独立子进程里跑真实的 ``Config.check_data`` / ``init_config``（见
``tests/support/business_startup.py``）。宿主用例只使用临时目录里的合成插件，
不依赖真实配套 wheel。
"""

import shutil
import sqlite3
import sysconfig
from contextlib import closing
from pathlib import Path

import pytest
import yaml

from tests.support.business_startup import REPO, run_startup, start_main

T05 = REPO / "docs/testing/t05/legacy-maaend"
T05_NAMES = ("scripts.yaml", "plans.yaml", "queues.yaml")
GAME = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a501"
MUMU_PACKAGE = "auto-mas-mumu-adapter"

MODES = pytest.mark.parametrize("managed", [False, True], ids=["ordinary", "managed"])


def legacy_root(root: Path, version: str = "v2.2") -> Path:
    """在 ``root`` 下放好 T05 的三份配置和只记录 ``version`` 的数据库。"""
    shutil.copytree(T05, root / "config")
    (root / "data").mkdir()
    with closing(sqlite3.connect(root / "data/data.db")) as db, db:
        db.execute("CREATE TABLE version(v text)")
        db.execute("INSERT INTO version VALUES (?)", (version,))
    return root


def game_root(root: Path, game_type: str, *, version: str = "v2.3") -> Path:
    """只配置一个游戏适配类型的 v2.3 数据目录。"""
    (root / "config").mkdir(parents=True)
    (root / "data").mkdir()
    (root / "config/scripts.yaml").write_text("order: []\ndata: {}\n", encoding="utf-8")
    games = {
        "order": [{"uid": GAME, "type": game_type}],
        "data": {GAME: {"Info": {"Name": "测试模拟器"}}},
    }
    (root / "config/games.yaml").write_text(
        yaml.safe_dump(games, allow_unicode=True), encoding="utf-8"
    )
    with closing(sqlite3.connect(root / "data/data.db")) as db, db:
        db.execute("CREATE TABLE version(v text)")
        db.execute("INSERT INTO version VALUES (?)", (version,))
    return root


def data_version(root: Path) -> str:
    with closing(sqlite3.connect(root / "data/data.db")) as db:
        return db.execute("SELECT v FROM version").fetchone()[0]


def snapshot(root: Path) -> dict[str, bytes]:
    return {name: (root / "config" / name).read_bytes() for name in T05_NAMES}


def game_snapshot(root: Path) -> dict[str, bytes]:
    return {
        name: (root / "config" / name).read_bytes()
        for name in ("scripts.yaml", "games.yaml")
    }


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


BASE_CODE = """\
from auto_mas_core import BasePlugin, PLUGIN_API_VERSION

__all__ = ["PLUGIN", "PLUGIN_API_VERSION"]


class Plugin(BasePlugin):
    pass


PLUGIN = Plugin
"""


def game_plugin_code(
    game_class: str, game_type_key: str, *, refuse_outside_windows: bool = False
) -> str:
    """合成游戏适配插件：登记游戏类型，可选在非 Windows 上拒绝启用。"""
    pre_enable = (
        '        if sys.platform != "win32":\n'
        '            raise RuntimeError("仅支持 Windows")\n'
        if refuse_outside_windows
        else "        return None\n"
    )
    return f"""\
import sys
from uuid import UUID

from auto_mas_core import (
    GameAdapterPlugin,
    GameControl,
    GameDeviceEntry,
    GameEntry,
    GameTypeDecl,
    LockTicket,
)

__all__ = ["PLUGIN", "PLUGIN_API_VERSION"]
PLUGIN_API_VERSION = "1"


class {game_class}(GameEntry):
    pass


class FakeDevice(GameDeviceEntry):
    pass


class FakeControl(GameControl[{game_class}, FakeDevice]):
    async def refresh(self) -> None:
        return None

    async def open(self, uid: UUID, *, ticket: LockTicket) -> None:
        self.check_subscription(uid, ticket)

    async def close(self, uid: UUID, *, ticket: LockTicket) -> None:
        self.check_subscription(uid, ticket)

    async def show(self, uid: UUID, *, ticket: LockTicket) -> None:
        self.check_subscription(uid, ticket)

    async def hide(self, uid: UUID, *, ticket: LockTicket) -> None:
        self.check_subscription(uid, ticket)

    async def minimize(self, uid: UUID, *, ticket: LockTicket) -> None:
        self.check_subscription(uid, ticket)

    async def maximize(self, uid: UUID, *, ticket: LockTicket) -> None:
        self.check_subscription(uid, ticket)


async def search():
    return []


class Plugin(GameAdapterPlugin):
    game_type_key = "{game_type_key}"
    decl = GameTypeDecl(
        game_class={game_class},
        device_class=FakeDevice,
        control_class=FakeControl,
        search=search,
    )

    async def pre_enable(self) -> None:
{pre_enable}

PLUGIN = Plugin
"""


def install_plugin(
    site: Path, package: str, plugin_id: str, version: str, code: str
) -> None:
    """在临时 site-packages 放一个最小已装插件发行包。"""
    module = package.replace("-", "_")
    site.mkdir(parents=True, exist_ok=True)
    for old in site.glob(f"{module}-*.dist-info"):
        shutil.rmtree(old)
    package_dir = site / module
    if package_dir.exists():
        shutil.rmtree(package_dir)
    package_dir.mkdir(parents=True)
    (package_dir / "__init__.py").write_text(code, encoding="utf-8")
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


def remove_plugin(site: Path, package: str) -> None:
    """按 RECORD 撤掉临时插件包，模拟非主动缺包。"""
    module = package.replace("-", "_")
    for old in site.glob(f"{module}-*.dist-info"):
        shutil.rmtree(old)
    package_dir = site / module
    if package_dir.exists():
        shutil.rmtree(package_dir)


def forget_plugin(root: Path, plugin_id: str) -> None:
    """从插件注册表删掉一条记录，模拟注册表里从没登记过它的 v2.3 旧档。"""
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


@MODES
def test_t05_legacy_without_maaend_fails_as_plugin_load(tmp_path, managed):
    """T05 v2.2 缺少 MaaEnd 与通用脚本插件时按插件加载失败，三份配置与数据版本原样。

    旧进程内补装已退役，受管与普通启动均直接列出缺的专项。
    """
    root = legacy_root(tmp_path / "user")
    original = snapshot(root)
    site = tmp_path / "managed-site"
    site.mkdir()
    body = r"""
require_absent("auto-mas-maaend-adapter")

async def run():
    try:
        with no_install():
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
            ("maaend_adapter", "auto-mas-maaend-adapter", "not_installed"),
            ("general_adapter", "auto-mas-general-adapter", "not_installed"),
        ], failure.missing

asyncio.run(main(run))
"""
    run_startup(root, body, managed=managed, managed_site=site if managed else None)
    assert snapshot(root) == original
    assert data_version(root) == "v2.2"


def test_reinstall_after_registry_loses_record_is_enabled(tmp_path):
    """补包就绪 → 撤包 → 注册表也没有了记录再补包：按存量配置要求启用，照常就绪。

    原注册表里没有记录就没有用户的停用意图；撤包期间的启动按 ``not_installed`` 拦住。
    """
    root = game_root(tmp_path / "user", "MuMuGame")
    site = site_of(root, managed=True)
    install_plugin(
        site,
        MUMU_PACKAGE,
        "mumu_adapter",
        "0.2.0",
        game_plugin_code("MuMuGame", "mumu"),
    )
    ready = r"""
async def run():
    with no_install():
        await Config.check_data(prepare_plugins=Plugin.initialize)
    record = Config.plugin_registry.by_name("mumu_adapter")
    assert (record.info.source, record.info.version, record.info.state, record.info.enabled) == (
        "installed", "0.2.0", PluginState.ENABLED, True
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
            ("mumu_adapter", "auto-mas-mumu-adapter", "not_installed")
        ], error.missing

asyncio.run(main(run))
"""
    kwargs = {"managed": True, "managed_site": site}
    run_startup(root, ready, **kwargs)
    assert data_version(root) == "v2.5"
    baseline = game_snapshot(root)

    remove_plugin(site, MUMU_PACKAGE)
    run_startup(root, missing, **kwargs)
    assert game_snapshot(root) == baseline

    forget_plugin(root, "mumu_adapter")
    install_plugin(
        site,
        MUMU_PACKAGE,
        "mumu_adapter",
        "0.2.0",
        game_plugin_code("MuMuGame", "mumu"),
    )
    run_startup(root, ready, **kwargs)
    assert data_version(root) == "v2.5"


@MODES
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
    site = tmp_path / "managed-site"
    site.mkdir()
    run_startup(tmp_path, body, managed=managed, managed_site=site if managed else None)


TOOL_CODE = """\
from pathlib import Path
from auto_mas_core import ConfigGroup, ToolDecl, ToolEntry, ToolPlugin
from pydantic import Field

class Options(ConfigGroup):
    count: int = 0

class ProbeTool(ToolEntry):
    options: Options = Field(default_factory=Options)

class Plugin(ToolPlugin):
    tool_type_key = "probe"
    decl = ToolDecl(tool_class=ProbeTool)

    async def on_enable(self):
        if Path("fail-enable").exists():
            raise RuntimeError("probe enable failed")

PLUGIN = Plugin
"""


def test_configured_tool_import_failure_preserves_tools_for_repair(tmp_path):
    """工具曾正常启用，重启时导入失败应报出所属插件，修复后仍能读到原配置。"""
    site = tmp_path / "managed-site"
    package = "auto-mas-probe-tool"
    install_plugin(site, package, "probe_tool", "1.0.0", TOOL_CODE)
    setup = r"""
data_version("v2.4")

async def run():
    with no_install():
        await Config.check_data(prepare_plugins=Plugin.initialize)
        await Plugin.enable(Config.plugin_registry.by_name("probe_tool"))
        (tool,) = Config.ToolConfig.values()
        tool.options.count = 42
        await tool.commit()

asyncio.run(main(run))
"""
    run_startup(tmp_path, setup, managed=True, managed_site=site)
    path = tmp_path / "config/plugin_tools.yaml"
    original = path.read_bytes()
    install_plugin(site, package, "probe_tool", "1.0.0", "raise ImportError('broken')")
    broken = r"""
async def run():
    try:
        with no_install():
            await Config.check_data(prepare_plugins=Plugin.initialize)
        raise AssertionError("配置所需的工具加载失败却继续启动")
    except BusinessStartupError as error:
        failure = settle_business_failure(error)
        assert (failure.stage, failure.code) == (
            "plugin_load", "BUSINESS_REQUIRED_PLUGIN_MISSING"
        ), failure
        assert missing_of(error) == [
            ("probe_tool", "auto-mas-probe-tool", "load_failed")
        ], failure.missing

asyncio.run(main(run))
"""
    run_startup(tmp_path, broken, managed=True, managed_site=site)
    assert path.read_bytes() == original
    install_plugin(site, package, "probe_tool", "1.0.0", TOOL_CODE)
    repaired = r"""
async def run():
    with no_install():
        await Config.check_data(prepare_plugins=Plugin.initialize)
        (tool,) = Config.ToolConfig.values()
        assert tool.options.count == 42

asyncio.run(main(run))
"""
    run_startup(tmp_path, repaired, managed=True, managed_site=site)


def test_failed_tool_reload_cleans_config_before_disable(tmp_path):
    """预检拒绝时保留数据，重载失败后立即清理，停用后可正常重启。"""
    site = site_of(tmp_path, managed=True)
    install_plugin(
        site,
        "auto-mas-probe-tool",
        "probe_tool",
        "1.0.0",
        TOOL_CODE,
    )
    setup = r"""
from pathlib import Path
import pytest
from app.plugin.errors import PluginOperationError, PluginPrecheckError

data_version("v2.4")

async def run():
    with no_install():
        await Config.check_data(prepare_plugins=Plugin.initialize)
        record = Config.plugin_registry.by_name("probe_tool")
        await Plugin.enable(record)
        (tool,) = Config.ToolConfig.values()
        tool.options.count = 42
        await tool.commit()
        ticket = await tool.lock_s()
        try:
            with pytest.raises(PluginPrecheckError, match="工具配置"):
                await Plugin.reload(record)
            assert Config.ToolConfig[tool.uid].options.count == 42
        finally:
            await tool.unlock(ticket)
        Path("fail-enable").touch()
        with pytest.raises(PluginOperationError, match="probe enable failed"):
            await Plugin.reload(record)
        assert record.info.state == PluginState.FAULT_RUNTIME and record.info.enabled
        assert tool.deleted and not list(Config.ToolConfig.values())
        assert "ProbeTool" not in Config.ToolConfig.entry_types
        assert record.uid not in Plugin.tool_types
        await record.on_disable()
        assert not record.info.enabled

asyncio.run(main(run))
"""
    run_startup(tmp_path, setup, managed=True, managed_site=site)
    health = start_main(tmp_path, "restart")["health"]
    assert health["businessStatus"] == "ready", health


def test_managed_first_start_enables_preset_adapters(tmp_path):
    """受管首次启动：Runtime 换入的预置游戏适配器由 Python 加载并启用，不在进程内装包。

    当前平台用不了的预置适配器（插件自己的 ``pre_enable`` 拒绝）启用失败只记警告，
    首次启动照常完成，与普通启动的首次安装一致。哪些插件用不了由插件自己的平台判定推出，
    用例不另维护名单。
    """
    from app.core.config.upgrade import default_game_plugins

    site = tmp_path / "managed-site"
    for name, package in default_game_plugins():
        game_class = "".join(part.title() for part in name.split("_")) + "Game"
        install_plugin(
            site,
            package,
            name,
            "1.0.0",
            game_plugin_code(
                game_class,
                name,
                refuse_outside_windows=name == "win_process_adapter",
            ),
        )
    # 预置清单以外的已装插件仍可被发现，但不该在首启被启用。
    install_plugin(site, "auto-mas-maa-adapter", "maa_adapter", "0.2.0", BASE_CODE)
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
    run_startup(tmp_path, body, managed=True, managed_site=site)

    # 启动进程已退出，预检仍须能从注册表认出 games.yaml 用的配置类名。
    from app.plugin.runtime.registry_read import registry_infos

    records = registry_infos(tmp_path / "config/plugin_registry.yaml")
    general = next(r for r in records if r["plugin_name"] == "general_emulator_adapter")
    assert general["config_types"] == {"game": "GeneralEmulatorAdapterGame"}


def test_user_disabled_game_adapter_is_reported_disabled(tmp_path):
    """用户自己停用了配置仍在引用的适配器：不替用户启用，按 disabled 报告，配置不变。"""
    site = tmp_path / "managed-site"
    install_plugin(
        site,
        "auto-mas-general-emulator-adapter",
        "general_emulator_adapter",
        "0.2.0",
        game_plugin_code("GeneralGame", "general_emulator"),
    )
    setup = r"""
game = "6f2b1f31-9a44-4d13-8b9e-19f7d2c3a302"
io.write_file(Config.config_path / "scripts.yaml", {"order": [], "data": {}})
io.write_file(Config.config_path / "games.yaml", {
    "order": [{"uid": game, "type": "GeneralGame"}],
    "data": {game: {"Info": {"Name": "通用模拟器"}}},
})
data_version("v2.3")

async def run():
    with no_install():
        await Config.check_data(prepare_plugins=Plugin.initialize)

asyncio.run(main(run))
"""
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


def test_stale_package_then_compliant_package_is_taken_over(tmp_path):
    """先补到低于下限的旧包失败、正常退出 → 换合规包重启：应就绪并启用。

    注册表原本没有这条记录：失败那次由发现自动登记成停用记录并随正常退出刷盘，
    标记说明它不是用户停用的。
    """
    root = game_root(tmp_path / "user", "MuMuGame")
    site = site_of(root, managed=True)
    kwargs = {"managed": True, "managed_site": site}
    baseline = game_snapshot(root)
    install_plugin(
        site,
        MUMU_PACKAGE,
        "mumu_adapter",
        "0.1.0",
        game_plugin_code("MuMuGame", "mumu"),
    )
    stale = r"""
async def run():
    try:
        with no_install():
            await Config.check_data(prepare_plugins=Plugin.initialize)
        raise AssertionError("低于下限的旧包未中止启动")
    except BusinessStartupError as error:
        assert missing_of(error) == [
            ("mumu_adapter", "auto-mas-mumu-adapter", "version_mismatch")
        ], error.missing
    record = Config.plugin_registry.by_name("mumu_adapter")
    assert (record.info.enabled, record.info.auto_registered) == (False, True), (
        record.info
    )

asyncio.run(main(run))
"""
    run_startup(root, stale, **kwargs)
    assert game_snapshot(root) == baseline
    assert data_version(root) == "v2.3"

    install_plugin(
        site,
        MUMU_PACKAGE,
        "mumu_adapter",
        "0.2.0",
        game_plugin_code("MuMuGame", "mumu"),
    )
    ready = r"""
async def run():
    with no_install():
        await Config.check_data(prepare_plugins=Plugin.initialize)
    record = Config.plugin_registry.by_name("mumu_adapter")
    assert (record.info.state, record.info.enabled, record.info.auto_registered) == (
        PluginState.ENABLED, True, False
    ), record.info

asyncio.run(main(run))
"""
    run_startup(root, ready, **kwargs)
    assert data_version(root) == "v2.5"


def test_user_disabled_discovered_adapter_stays_disabled(tmp_path):
    """自动登记的记录被用户点过停用：换合规包重启也不替用户启用，照报 disabled。"""
    root = game_root(tmp_path / "user", "MuMuGame")
    site = site_of(root, managed=True)
    kwargs = {"managed": True, "managed_site": site}
    baseline = game_snapshot(root)
    install_plugin(
        site,
        MUMU_PACKAGE,
        "mumu_adapter",
        "0.1.0",
        game_plugin_code("MuMuGame", "mumu"),
    )
    stale = r"""
async def run():
    try:
        with no_install():
            await Config.check_data(prepare_plugins=Plugin.initialize)
        raise AssertionError("低于下限的旧包未中止启动")
    except BusinessStartupError as error:
        assert missing_of(error) == [
            ("mumu_adapter", "auto-mas-mumu-adapter", "version_mismatch")
        ], error.missing
    record = Config.plugin_registry.by_name("mumu_adapter")
    assert (record.info.enabled, record.info.auto_registered) == (False, True), (
        record.info
    )
    # 用户在插件中心对这条还没接手成功的记录点了停用。
    await Plugin.disable(record)
    assert (record.info.enabled, record.info.auto_registered) == (False, False)

asyncio.run(main(run))
"""
    run_startup(root, stale, **kwargs)
    assert game_snapshot(root) == baseline

    install_plugin(
        site,
        MUMU_PACKAGE,
        "mumu_adapter",
        "0.2.0",
        game_plugin_code("MuMuGame", "mumu"),
    )
    disabled = r"""
async def run():
    try:
        with no_install():
            await Config.check_data(prepare_plugins=Plugin.initialize)
        raise AssertionError("用户停用的必需插件未中止启动")
    except BusinessStartupError as error:
        assert missing_of(error) == [
            ("mumu_adapter", "auto-mas-mumu-adapter", "disabled")
        ], error.missing

asyncio.run(main(run))
"""
    run_startup(root, disabled, **kwargs)
    assert game_snapshot(root) == baseline


def test_below_minimum_adapter_lists_version_mismatch(tmp_path):
    """受管启动时存量配置要的专项低于迁移期下限：列入缺包清单，不在导入前笼统失败。"""
    site = tmp_path / "managed-site"
    install_plugin(site, "auto-mas-maa-adapter", "maa_adapter", "0.1.0", "")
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


def test_maafw_layout_waits_for_ordinary_plugin_environment(tmp_path):
    """单一受管插件环境就绪前不提前搬走旧视图，待新 MaaFW 声明 cache_root 后再迁移。"""
    (tmp_path / "data").mkdir()
    with closing(sqlite3.connect(tmp_path / "data/data.db")) as db, db:
        db.execute("CREATE TABLE version(v text)")
        db.execute("INSERT INTO version VALUES ('v2.5')")
    startup = """
async def run():
    with no_install():
        await Config.check_data(prepare_plugins=Plugin.initialize)

asyncio.run(main(run))
"""
    site = site_of(tmp_path, managed=True)
    site.mkdir(parents=True, exist_ok=True)
    kwargs = {"managed": True, "managed_site": site}
    # 空白宿主完成过通用迁移，随后才在受管环境中安装旧插件。
    run_startup(tmp_path, startup, **kwargs)
    package = site / "maafw_interface"
    native = package / "native"
    native.mkdir(parents=True)
    (package / "__init__.py").touch()
    (native / "__init__.py").touch()
    layout = native / "layout.py"
    layout.write_text('EMBEDDED_COPIES_DIR_PARTS = ("data", "mfw")', encoding="utf-8")
    view = tmp_path / "data/mfw/1234567890ab/interface.json"
    view.parent.mkdir(parents=True)
    view.write_bytes(b"original")
    run_startup(tmp_path, startup, **kwargs)
    assert view.read_bytes() == b"original"
    regenerated = {
        "config/maafw_runtime_pool": "cache/maafw_runtime_pool",
        "data/cache/maafw_interface_loader": "cache/maafw_interface_loader",
        "data/maafw_runner_jobs": "temp/maafw_runner_jobs",
    }
    for source in regenerated:
        directory = tmp_path / source
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "marker").touch()
    layout.write_text('def cache_root(base): return base / "cache"', encoding="utf-8")
    run_startup(tmp_path, startup, **kwargs)
    assert not view.exists()
    for source, target in regenerated.items():
        assert not (tmp_path / source).exists()
        assert (tmp_path / target / "marker").is_file()
    assert not (tmp_path / "data/cache").exists()
    assert (
        tmp_path / "cache/mfw/1234567890ab/interface.json"
    ).read_bytes() == b"original"
