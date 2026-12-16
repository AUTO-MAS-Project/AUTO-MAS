"""发现冲突只隔离受影响插件，保留旧注册记录、运行实例和来源优先级。"""

import asyncio
import importlib.metadata
import json
import shutil
import sys
from email.errors import HeaderParseError
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio
import tomli_w

from app.config import config_manager
from app.models.config import PluginMeta, PluginRecord, PluginRegistryCollection
from app.plugin.base import BasePlugin
from app.plugin.errors import PluginPrecheckError
from app.plugin.runtime import discover, loader
from app.plugin.types import PluginCodeDrift, PluginState, SourceChange


def write_plugin(
    path,
    *,
    package="discovery-probe",
    identity="discovery_probe",
    module="discovery_probe",
    version="1.0",
    installed=False,
):
    """落地真实工程或发行元数据，入口代码在发现期间绝不允许执行。"""
    root = path if installed else path / "src"
    directory = root / module
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "__init__.py").write_text(
        'raise RuntimeError("discovery imported plugin code")\n', encoding="utf-8"
    )
    keywords = ["auto-mas-plugin", f"auto-mas-id:{identity}"]
    if installed:
        info = path / f"{package.replace('-', '_')}-{version}.dist-info"
        info.mkdir(exist_ok=True)
        metadata = Message()
        metadata["Name"] = package
        metadata["Version"] = version
        metadata["Keywords"] = ", ".join(keywords)
        metadata["Requires-Dist"] = "auto-mas-core>=5,<6"
        (info / "METADATA").write_text(str(metadata), encoding="utf-8")
        (info / "RECORD").write_text(f"{module}/__init__.py,,\n", encoding="utf-8")
    else:
        (path / "pyproject.toml").write_text(
            tomli_w.dumps(
                {
                    "project": {
                        "name": package,
                        "version": version,
                        "keywords": keywords,
                        "dependencies": ["auto-mas-core>=5,<6"],
                    }
                }
            ),
            encoding="utf-8",
        )
    return path


@pytest_asyncio.fixture
async def discovery(isolated_app_paths, monkeypatch, tmp_path):
    """隔离工程、发行包及持久化根，发现和配置提交仍使用真实实现。"""
    config = isolated_app_paths
    source = tmp_path / "source"
    (source / "plugins").mkdir(parents=True)
    config.plugins_path.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "source_path", source)
    registry = PluginRegistryCollection.build(
        [PluginRecord], file=config.config_path / "discovery-registry.yaml"
    )
    await registry.activate()
    monkeypatch.setattr(config, "plugin_registry", registry)
    site = tmp_path / "site"
    site.mkdir()
    distributions = importlib.metadata.distributions
    monkeypatch.setattr(
        importlib.metadata,
        "distributions",
        lambda **kwargs: distributions(path=[str(site)]),
    )
    from app.core.i18n import I18n

    previous = dict(I18n._plugin_sources)
    yield SimpleNamespace(
        config=config, source=source / "plugins", site=site, registry=registry
    )
    I18n.set_plugin_sources(previous)


@pytest.mark.asyncio
async def test_refresh_updates_readme_metadata_on_existing_plugin(discovery):
    project = write_plugin(discovery.source / "local")
    await discover.refresh()
    saved = discovery.registry.by_name("discovery_probe")
    assert saved.info.display_name_i18n == {"en": "discovery_probe"}
    assert not saved.info.tags_i18n

    with (project / "pyproject.toml").open("a", encoding="utf-8") as file:
        file.write('readme = "README.md"\n')
    display = {
        "display_name_i18n": {"zh_CN": "新专项"},
        "description_i18n": {"zh_CN": "新简介"},
        "tags_i18n": {"zh_CN": ["专项适配", "示例"]},
    }
    (project / "README.md").write_text(
        f"<!-- auto-mas:i18n\n{json.dumps(display, ensure_ascii=False)}\n-->\n",
        encoding="utf-8",
    )

    await discover.refresh()
    current = discovery.registry.by_name("discovery_probe")
    assert current.uid == saved.uid
    for field, expected in display.items():
        assert getattr(current.info, field) == expected


@pytest.mark.asyncio
async def test_user_plugin_survives_source_tree_replacement(discovery):
    """后端源码目录替换后，根目录的独立插件仓库及其发现身份必须仍然可用。"""
    state = discovery
    project = state.config.plugins_path / "root_plugin"
    write_plugin(project)
    entry = project / "src/discovery_probe/__init__.py"
    entry.write_text(
        "from auto_mas_core import BasePlugin\n"
        "class Plugin(BasePlugin):\n"
        "    def value(self): return 42\n"
        "PLUGIN = Plugin\n",
        encoding="utf-8",
    )
    (project / ".git").mkdir()
    marker = project / ".git/config"
    marker.write_text("independent plugin repository", encoding="utf-8")
    await discover.refresh()
    record = state.registry.by_name("discovery_probe")
    uid = record.uid
    assert loader.load(record)().value() == 42
    loader.clear(record)
    old_source = state.config.source_path
    retired = old_source.with_name("retired-source")
    old_source.rename(retired)
    (old_source / "plugins").mkdir(parents=True)
    shutil.rmtree(retired)
    await discover.refresh()
    record = state.registry.by_name("discovery_probe")
    assert record.uid == uid and record.info.source == "local"
    assert record._project_dir == project / "src"
    assert marker.read_text(encoding="utf-8") == "independent plugin repository"
    assert loader.load(record)().value() == 42
    loader.clear(record)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "collision", ["local", "identity", "import", "installed", "package"]
)
async def test_conflict_isolated_and_preserves_registry_and_loaded_implementation(
    discovery, collision
):
    """冲突候选只影响自身：已生效项不动，同次发现的其他有效插件照常登记。"""
    state = discovery
    local = state.source / "original"
    if collision in ("identity", "installed", "package"):
        write_plugin(state.site, installed=True)
    else:
        write_plugin(local)
    await discover.refresh()
    record = state.registry.by_name("discovery_probe")
    record.info.enabled = True
    record.info.state = PluginState.ENABLED
    await record.commit()
    record._plugin_cls = BasePlugin
    record._plugin = BasePlugin(record=record)
    implementation = record._plugin
    before = record.info.model_dump()
    before_path = record._project_dir
    await config_manager.flush()
    saved = state.config.config_path / "discovery-owned.yaml"
    saved.write_bytes(b"value: preserved\n")
    write_plugin(
        state.source / "extra",
        package="unrelated-probe",
        identity="unrelated_probe",
        module="unrelated_probe",
    )
    if collision == "local":
        write_plugin(state.config.plugins_path / "duplicate")
    elif collision == "identity":
        write_plugin(local, package="different-distribution")
    elif collision == "import":
        write_plugin(
            state.config.plugins_path / "duplicate",
            package="different-distribution",
            identity="different_identity",
        )
    elif collision == "installed":
        write_plugin(state.site, version="2.0", installed=True)
    else:
        write_plugin(local, identity="different_identity", module="different_module")
    await discover.refresh()
    await config_manager.flush()
    assert record.info.model_dump() == before
    assert record._project_dir == before_path
    assert record._plugin_cls is BasePlugin and record._plugin is implementation
    assert state.registry.by_name("unrelated_probe") is not None
    assert state.registry.by_name("different_identity") is None
    assert saved.read_bytes() == b"value: preserved\n"
    assert "discovery_probe" not in sys.modules


@pytest.mark.asyncio
async def test_incremental_refresh_isolates_conflict_with_unchanged_plugin(discovery):
    """监视刷新遇到冲突也只隔离冲突候选，不改变未变更插件，也不影响其他插件。"""
    state = discovery
    write_plugin(state.source / "original")
    await discover.refresh()
    before = await state.registry.to_dict()
    write_plugin(
        state.config.plugins_path / "new", package="new-probe", identity="new_probe"
    )
    await discover.refresh(
        scope=discover.RefreshScope(
            changes=(SourceChange(str(state.config.plugins_path / "new")),)
        )
    )
    assert await state.registry.to_dict() == before


@pytest.mark.asyncio
async def test_unreadable_local_project_is_isolated(discovery, monkeypatch):
    """单个本地工程读取失败只跳过它，其他插件照常发现。"""
    write_plugin(
        discovery.source / "healthy",
        package="healthy-probe",
        identity="healthy_probe",
        module="healthy_probe",
    )
    bad = write_plugin(
        discovery.source / "bad",
        package="bad-probe",
        identity="bad_probe",
        module="bad_probe",
    )
    original = discover.read_file

    def fail_bad(path):
        if Path(path) == bad / "pyproject.toml":
            raise PermissionError("locked")
        return original(path)

    monkeypatch.setattr(discover, "read_file", fail_bad)
    await discover.refresh()
    assert discovery.registry.by_name("healthy_probe") is not None
    assert discovery.registry.by_name("bad_probe") is None


@pytest.mark.asyncio
async def test_new_conflicting_plugins_keep_first_and_discover_others(discovery):
    """两个新候选抢占同一导入名时保留先发现者，其他插件照常登记。"""
    write_plugin(
        discovery.source / "a",
        package="a-probe",
        identity="a_probe",
        module="shared_module",
    )
    write_plugin(
        discovery.source / "b",
        package="b-probe",
        identity="b_probe",
        module="shared_module",
    )
    write_plugin(
        discovery.source / "c",
        package="c-probe",
        identity="c_probe",
        module="c_probe",
    )
    await discover.refresh()
    assert discovery.registry.by_name("a_probe") is not None
    assert discovery.registry.by_name("b_probe") is None
    assert discovery.registry.by_name("c_probe") is not None


@pytest.mark.asyncio
async def test_unique_local_override_and_removal_preserve_identity_and_intent(
    discovery,
):
    """同一发行包的唯一源码优先；移除后回落发行包，保留 UUID、配置和启用意图。"""
    state = discovery
    write_plugin(state.site, installed=True)
    await discover.refresh()
    record = state.registry.by_name("discovery_probe")
    uid = record.uid
    record.info.enabled = True
    await record.commit()
    local = write_plugin(
        state.config.plugins_path / "local", package="discovery_probe", version="2.0"
    )
    await discover.refresh(
        scope=discover.RefreshScope(changes=(SourceChange(str(local)),))
    )
    assert state.registry.by_name("discovery_probe") is record
    assert record.uid == uid and record.info.enabled
    assert record.info.source == "local" and record.info.is_local
    assert record.info.version == "2.0"
    assert record._project_dir == (local / "src").resolve()
    assert record.info.code_drift == PluginCodeDrift.NEEDS_RELOAD
    local.resolve().relative_to(state.config.plugins_path.resolve())
    shutil.rmtree(local)
    await discover.refresh(
        scope=discover.RefreshScope(changes=(SourceChange(str(local)),))
    )
    assert state.registry.by_name("discovery_probe") is record
    assert record.uid == uid and record.info.enabled
    assert record.info.source == "installed" and not record.info.is_local
    assert record._project_dir == state.site.resolve()
    assert record.info.code_drift == PluginCodeDrift.NEEDS_RELOAD


@pytest.mark.asyncio
async def test_discovery_deduplicates_distributions_with_multiline_license(
    discovery, monkeypatch
):
    """重复的发行元数据带多行许可证时，发现仍能保留唯一候选。"""
    state = discovery
    write_plugin(state.site, installed=True)
    lines = (
        (Path(__file__).resolve().parents[2] / "LICENSE")
        .read_text(encoding="utf-8")
        .splitlines()
    )
    with (state.site / "discovery_probe-1.0.dist-info" / "METADATA").open(
        "a", encoding="utf-8"
    ) as file:
        file.write(f"License: {lines[0]}\n")
        file.writelines(f"        {line}\n" for line in lines[1:])
    distributions = list(importlib.metadata.distributions())

    # Python 各补丁版的折行行为不同。模拟已读到的许可证无法被邮件头重写的情况。
    def fail_to_string(_metadata):
        raise HeaderParseError("multiline license cannot be folded")

    monkeypatch.setattr(type(distributions[0].metadata), "__str__", fail_to_string)
    monkeypatch.setattr(
        importlib.metadata,
        "distributions",
        lambda **kwargs: [*distributions, *distributions],
    )
    await discover.refresh()
    assert len(list(state.registry.values())) == 1


@pytest.mark.asyncio
async def test_loaded_namespace_is_reserved_until_implementation_is_unloaded(discovery):
    """移除源码不等于卸载运行实例，其他插件不能立即接管仍在运行的导入名。"""
    state = discovery
    local = write_plugin(state.source / "original")
    (local / "src/discovery_probe/__init__.py").write_text(
        "from auto_mas_core import BasePlugin\nPLUGIN=BasePlugin\n", encoding="utf-8"
    )
    await discover.refresh()
    record = state.registry.by_name("discovery_probe")
    record._plugin_cls = loader.load(record)
    local.resolve().relative_to(state.source.resolve())
    shutil.rmtree(local)
    await discover.refresh()
    assert record._project_dir is None
    before = await state.registry.to_dict()
    write_plugin(
        state.config.plugins_path / "new",
        package="new-package",
        identity="new_identity",
    )
    await discover.refresh()
    assert await state.registry.to_dict() == before
    loader.clear(record)
    assert "discovery_probe" not in sys.modules
    record._plugin_cls = None
    await discover.refresh()
    assert state.registry.by_name("new_identity") is not None
    assert record.info.code_drift == PluginCodeDrift.PACKAGE_REMOVED


@pytest.mark.asyncio
async def test_install_rejects_local_override_before_changing_distribution(
    discovery, monkeypatch
):
    """本地工程生效时明确拒绝发行包安装，不能装包后才报告来源不一致。"""
    from app.core.plugin.manager import _PluginManager
    from app.plugin import uv

    write_plugin(discovery.source / "local")
    install = AsyncMock()
    monkeypatch.setattr(uv, "install", install)
    meta = PluginMeta.build(
        info={"plugin_name": "discovery_probe", "package_name": "discovery-probe"}
    )
    with pytest.raises(PluginPrecheckError, match="本地源码"):
        await _PluginManager().install(meta)
    install.assert_not_awaited()
    assert discovery.registry.by_name("discovery_probe").info.source == "local"


@pytest.mark.asyncio
async def test_reloading_local_override_replaces_installed_submodules(discovery):
    """显式重载来源后，入口与子模块都来自本地工程，不能混用旧发行包缓存。"""
    state = discovery
    write_plugin(state.site, installed=True)
    package = state.site / "discovery_probe"
    code = "from auto_mas_core import BasePlugin\nfrom .payload import VALUE\nclass Implementation(BasePlugin):\n    marker = VALUE\nPLUGIN = Implementation\n"
    (package / "__init__.py").write_text(code, encoding="utf-8")
    (package / "payload.py").write_text('VALUE="installed"\n', encoding="utf-8")
    record_file = state.site / "discovery_probe-1.0.dist-info/RECORD"
    record_file.write_text(
        record_file.read_text(encoding="utf-8") + "discovery_probe/payload.py,,\n",
        encoding="utf-8",
    )
    await discover.refresh()
    record = state.registry.by_name("discovery_probe")
    record._plugin_cls = loader.load(record)
    try:
        assert record._plugin_cls.marker == "installed"
        local = write_plugin(state.config.plugins_path / "local", version="2.0")
        (local / "src/discovery_probe/__init__.py").write_text(code, encoding="utf-8")
        (local / "src/discovery_probe/payload.py").write_text(
            'VALUE="local"\n', encoding="utf-8"
        )
        await discover.refresh(
            scope=discover.RefreshScope(changes=(SourceChange(str(local)),))
        )
        loader.clear(record)
        implementation = loader.load(record)
        assert implementation.marker == "local"
        record._plugin_cls = implementation
    finally:
        loader.clear(record)


@pytest.mark.asyncio
async def test_monorepo_packages_under_plugins_are_discovered(discovery):
    """直接放进 plugins/ 的多包仓库（*/packages/*）与单包同等发现，顶层 workspace 不误报。"""
    state = discovery
    repo = state.config.plugins_path / "hsr_monorepo"
    repo.mkdir(parents=True)
    (repo / "pyproject.toml").write_text(
        "[tool.uv.workspace]\nmembers = ['packages/*']\n", encoding="utf-8"
    )
    member = write_plugin(
        repo / "packages" / "hsr_member",
        package="hsr-member",
        identity="hsr_member",
        module="hsr_member",
    )
    await discover.refresh()
    record = state.registry.by_name("hsr_member")
    assert record is not None
    assert record._project_dir == (member / "src").resolve()


@pytest.mark.asyncio
async def test_watcher_maps_monorepo_member_under_plugins(tmp_path, monkeypatch):
    """监视器将 plugins/<repo>/packages/<pkg> 内的改动映射到子包根而非仓库根。"""
    from app.plugin.runtime import watch

    plugins_dir = tmp_path / "plugins"
    member = write_plugin(plugins_dir / "group" / "packages" / "member")
    observer = Mock()
    monkeypatch.setattr(watch, "Observer", lambda: observer)
    watcher = watch.SourceWatcher(plugins_dir=plugins_dir, debounce=0)
    received = asyncio.get_running_loop().create_future()

    def collect(sender, payload):
        received.set_result(payload)

    watch.sources_changed.connect(collect, sender=watcher)
    try:
        watcher.start()
        watcher.enqueue(member / "src" / "discovery_probe" / "__init__.py")
        payload = await asyncio.wait_for(received, timeout=2)
        assert [
            (change.local_dir, change.code_touched) for change in payload.changes
        ] == [(str(member.resolve()), True)]
    finally:
        watch.sources_changed.disconnect(collect, sender=watcher)
        await watcher.stop()


def test_local_libraries_skips_malformed_metadata_and_ignored_dirs(discovery):
    """坏元数据目录告警跳过，黑名单目录不扫，健康本地库照常返回。"""
    plugins = discovery.config.plugins_path
    bad_keywords = plugins / "bad_keywords"
    (bad_keywords / "src" / "bad_keywords").mkdir(parents=True)
    (bad_keywords / "src" / "bad_keywords" / "__init__.py").write_text(
        "", encoding="utf-8"
    )
    (bad_keywords / "pyproject.toml").write_text(
        tomli_w.dumps({"project": {"name": "bad-keywords", "keywords": 123}}),
        encoding="utf-8",
    )
    bad_project = plugins / "bad_project"
    (bad_project / "src").mkdir(parents=True)
    (bad_project / "pyproject.toml").write_text(
        '[project]\nname = "bad-project"\nproject = "oops"\n', encoding="utf-8"
    )
    ignored = plugins / "node_modules" / "fake_lib"
    (ignored / "src" / "fake_lib").mkdir(parents=True)
    (ignored / "src" / "fake_lib" / "__init__.py").write_text("", encoding="utf-8")
    (ignored / "pyproject.toml").write_text(
        tomli_w.dumps(
            {"project": {"name": "fake-lib", "keywords": ["auto-mas-library"]}}
        ),
        encoding="utf-8",
    )
    good = plugins / "good_lib"
    (good / "src" / "good_lib").mkdir(parents=True)
    (good / "src" / "good_lib" / "__init__.py").write_text("", encoding="utf-8")
    (good / "pyproject.toml").write_text(
        tomli_w.dumps(
            {"project": {"name": "good-lib", "keywords": ["auto-mas-library"]}}
        ),
        encoding="utf-8",
    )
    assert discover.local_libraries() == [good.resolve()]
