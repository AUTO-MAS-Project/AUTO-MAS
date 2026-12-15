"""联合解析保留禁用插件，并将目标宿主真实依赖写入 SDK 发行元数据。"""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zipfile import ZipFile

import pytest
from packaging.requirements import Requirement

from app.plugin.errors import PluginError
from app.plugin.runtime import loader
from app.plugin.runtime.metadata import local_plugin_sdk_mismatch
from app.plugin.types import PluginCodeDrift
from app.plugin.uv import precheck


@pytest.mark.asyncio
async def test_target_lock_uses_future_python_markers_and_rejects_stale_declarations():
    """读取锁文件不依赖目标解释器已安装，且不能混用其他依赖声明的锁文件。"""
    project = """[project]
name="auto-mas"
version="6.0.0"
requires-python=">=3.12"
dependencies=["marker-old; python_version < '3.13'", "marker-new; python_version >= '3.13'"]
"""
    lockfile = """version=1
revision=3
requires-python=">=3.12"
[[package]]
name="auto-mas"
version="6.0.0"
source={virtual="."}
dependencies=[{name="marker-old",marker="python_version < '3.13'"},{name="marker-new",marker="python_version >= '3.13'"}]
[package.metadata]
requires-dist=[{name="marker-old",marker="python_version < '3.13'"},{name="marker-new",marker="python_version >= '3.13'"}]
[[package]]
name="marker-old"
version="1.0"
source={registry="https://pypi.org/simple"}
[[package]]
name="marker-new"
version="2.0"
source={registry="https://pypi.org/simple"}
"""
    assert await precheck.locked_dependencies(
        project=project, lockfile=lockfile, python_version="3.13.2"
    ) == ["marker-new==2.0"]
    with pytest.raises(ValueError, match="依赖声明"):
        await precheck.locked_dependencies(
            project=project.replace("marker-new;", "other-package;"),
            lockfile=lockfile,
            python_version="3.13.2",
        )


@pytest.mark.asyncio
async def test_joint_solver_uses_one_environment_for_all_plugins(monkeypatch):
    """验证依赖预检在同一次解析中联合考虑全部插件与目标 core，防止逐包检查漏掉交叉冲突。"""
    invocations = []

    async def execute(*args, **kwargs):
        """核对临时 core 元数据和两个插件共同进入解析命令，再返回共享依赖冲突结果。"""
        invocations.append(args)
        links = precheck.Path(args[args.index("--find-links") + 1])
        wheel = next(links.glob("*.whl"))
        with ZipFile(wheel) as archive:
            metadata = archive.read(
                next(name for name in archive.namelist() if name.endswith("/METADATA"))
            ).decode()
        assert "Requires-Dist: shared-lib==2" in metadata
        inputs = precheck.Path(args[3]).read_text(encoding="utf-8")
        requirements = {
            item.name: item.specifier
            for line in inputs.splitlines()
            if (item := Requirement(line))
        }
        assert list(requirements["plugin-a"].filter(["0.9", "1", "1.1"])) == ["1"]
        assert list(requirements["plugin-b"].filter(["1.9", "2", "2.1"])) == ["2"]
        return SimpleNamespace(
            returncode=1, stderr="No solution found: conflicting shared-lib", stdout=""
        )

    monkeypatch.setattr(precheck.ProcessRunner, "run_process", execute)
    monkeypatch.setattr(precheck, "ensure", lambda: "uv")
    monkeypatch.setattr(
        precheck,
        "candidates",
        lambda: ["https://first.test/simple", "https://second.test/simple"],
    )
    result = await precheck.resolve_environment(
        targets=["plugin-a==1", "plugin-b==2"],
        core_version="v5.8.0",
        dependencies=["shared-lib==2"],
    )
    assert not result.ok
    assert len(invocations) == 2
    assert result.detail
    assert "No solution found" not in result.detail


@pytest.mark.asyncio
async def test_solver_tries_next_source_when_release_is_not_mirrored(monkeypatch):
    """首源尚未收录已发布版本时继续解析，不能把缺包误判为永久依赖冲突。"""
    mirrors = ["https://mirror.test/simple", "https://official.test/simple"]
    attempted = []

    async def execute(*args, **kwargs):
        """模拟镜像缺包和官方源已有包，并确认切源不放宽宿主及插件版本。"""
        mirror = args[args.index("--index-url") + 1]
        attempted.append(mirror)
        inputs = precheck.Path(args[3]).read_text(encoding="utf-8")
        assert "auto_mas_core-5.9.0b1-py3-none-any.whl" in inputs
        requirement = next(
            item
            for line in inputs.splitlines()
            if (item := Requirement(line)).name == "plugin-a"
        )
        assert list(requirement.specifier.filter(["0.9", "1.0", "1.1"])) == ["1.0"]
        return SimpleNamespace(
            returncode=1 if mirror == mirrors[0] else 0,
            stderr="No solution found: there is no version of plugin-a==1.0"
            if mirror == mirrors[0]
            else "",
            stdout="",
        )

    mark_ok = AsyncMock()
    monkeypatch.setattr(precheck.ProcessRunner, "run_process", execute)
    monkeypatch.setattr(precheck, "ensure", lambda: "uv")
    monkeypatch.setattr(precheck, "candidates", lambda: mirrors)
    monkeypatch.setattr(precheck, "mark_ok", mark_ok)
    result = await precheck.resolve_environment(
        targets=["plugin-a==1.0"],
        core_version="v5.9.0-beta.1",
        dependencies=["shared-lib==2"],
    )
    assert result.ok
    assert attempted == mirrors
    mark_ok.assert_awaited_once_with(mirrors[1])


@pytest.mark.asyncio
async def test_removed_local_plugin_stays_visible_without_becoming_remote_dependency(
    isolated_app_paths, monkeypatch, tmp_path
):
    """本地工程删除后保留插件中心记录，但不再向 PyPI 请求未发布的包。"""
    from app.models.config import PluginRecord, PluginRegistryCollection
    from app.plugin.runtime import discover
    from app.plugin.types import PluginCodeDrift, SourceChange

    registry = PluginRegistryCollection.build([PluginRecord])
    await registry.activate()
    monkeypatch.setattr(isolated_app_paths, "plugin_registry", registry)
    source = tmp_path / "source"
    (source / "plugins").mkdir(parents=True)
    monkeypatch.setattr(isolated_app_paths, "source_path", source)
    monkeypatch.setattr(
        discover.importlib_metadata, "distributions", lambda **kwargs: []
    )
    uid = registry.add(
        PluginRecord,
        payload={
            "info": {
                "plugin_name": "unpublished-local",
                "package_name": "unpublished-local",
                "version": "1.0",
                "source": "local",
                "enabled": False,
            }
        },
    )
    await registry.commit()
    project = isolated_app_paths.plugins_path / "unpublished-local"
    registry[uid]._project_dir = project / "src"
    # 磁盘上工程已被删除，由真实发现流程将旧登记转换为仅展示的移除记录。
    await discover.refresh(
        scope=discover.RefreshScope(changes=(SourceChange(str(project)),))
    )
    record = registry[uid]
    assert record.info.code_drift == PluginCodeDrift.PACKAGE_REMOVED
    assert record._project_dir is None
    assert precheck.plugin_targets(registry.values()) == []
    assert registry.by_name("unpublished-local") is record


def _write_local_project(path: Path) -> None:
    path.mkdir(parents=True)
    (path / "pyproject.toml").write_text(
        f'[project]\nname = "{path.name}"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )


def _local_plugin_record(
    name: str,
    project_dir: Path | None,
    *,
    enabled: bool = False,
    import_name: str = "",
    requires_dist: tuple[str, ...] = (),
) -> SimpleNamespace:
    return SimpleNamespace(
        info=SimpleNamespace(
            plugin_name=name,
            package_name="",
            source="local",
            enabled=enabled,
            code_drift=PluginCodeDrift.NORMAL,
            import_name=import_name,
            requires_dist=requires_dist,
        ),
        _project_dir=project_dir,
        _plugin_cls=None,
    )


def test_dev_local_plugin_targets_isolate_invalid_candidates(monkeypatch, tmp_path):
    """开发态无法参与求解的本地候选只隔离自身，健康插件照常求解。"""
    healthy = tmp_path / "healthy"
    bad_toml = tmp_path / "bad-toml"
    missing_name = tmp_path / "missing-name"
    no_pyproject = tmp_path / "no-pyproject"
    _write_local_project(healthy)
    bad_toml.mkdir()
    (bad_toml / "pyproject.toml").write_text("[project\n", encoding="utf-8")
    missing_name.mkdir()
    (missing_name / "pyproject.toml").write_text(
        '[project]\nversion = "1.0.0"\n', encoding="utf-8"
    )
    no_pyproject.mkdir()
    monkeypatch.setenv("AUTO_MAS_ENV", "development")
    records = [
        _local_plugin_record("healthy-local", healthy / "src", enabled=True),
        _local_plugin_record("bad-toml", bad_toml / "src"),
        _local_plugin_record("bad-missing-name", missing_name / "src"),
        _local_plugin_record("bad-no-pyproject", no_pyproject / "src"),
        _local_plugin_record("bad-no-source", None),
    ]
    messages = []
    sink = precheck.logger.add(messages.append, level="WARNING")
    try:
        targets = precheck.plugin_targets(records)
    finally:
        precheck.logger.remove(sink)
    assert targets == [str(healthy.resolve())]
    warnings = [str(message.record["message"]) for message in messages]
    assert len(warnings) == 4
    for name in ("bad-toml", "bad-missing-name", "bad-no-pyproject", "bad-no-source"):
        assert any(name in warning for warning in warnings)


def test_production_local_plugin_targets_reject_invalid_metadata(monkeypatch, tmp_path):
    """生产环境遇到无法参与求解的本地候选仍拒绝并报告原因。"""
    bad = tmp_path / "bad-metadata"
    bad.mkdir()
    (bad / "pyproject.toml").write_text("[project\n", encoding="utf-8")
    monkeypatch.setenv("AUTO_MAS_ENV", "production")
    with pytest.raises(PluginError, match="本地插件 bad-metadata 无法参与依赖求解"):
        precheck.plugin_targets([_local_plugin_record("bad-metadata", bad / "src")])


def test_local_plugin_sdk_mismatch_uses_current_sdk_and_active_platform(monkeypatch):
    """有效声明按当前 SDK 匹配，只在当前平台生效的依赖才参与判断。"""
    monkeypatch.setattr(
        "app.plugin.runtime.core_version.current_core_version",
        lambda: "5.10.0b2.dev3",
    )
    monkeypatch.setattr(
        "app.plugin.runtime.solver_input.default_platform_id", lambda: "win32-x64"
    )
    assert local_plugin_sdk_mismatch(_local_plugin_record("no-sdk", None)) is None
    linux_only = _local_plugin_record(
        "linux-only",
        None,
        requires_dist=("auto-mas-core>=9999; sys_platform == 'linux'",),
    )
    assert local_plugin_sdk_mismatch(linux_only) is None
    windows_only = _local_plugin_record(
        "windows-only",
        None,
        requires_dist=("auto-mas-core>=5.10.0b2; sys_platform == 'win32'",),
    )
    mismatch = local_plugin_sdk_mismatch(windows_only)
    assert mismatch is not None
    assert "auto-mas-core>=5.10.0b2" in mismatch and "5.10.0b2.dev3" in mismatch


def test_dev_local_plugin_targets_isolate_incompatible_sdk(monkeypatch, tmp_path):
    """声明与当前 SDK 不匹配的本地候选只退出联合求解，仍保留加载机会。"""
    monkeypatch.setenv("AUTO_MAS_ENV", "development")
    monkeypatch.setattr(
        "app.plugin.runtime.core_version.current_core_version",
        lambda: "5.10.0b2.dev3",
    )
    healthy = tmp_path / "healthy"
    bad = tmp_path / "bad-sdk"
    _write_local_project(healthy)
    _write_local_project(bad)
    records = [
        _local_plugin_record(
            "healthy-local",
            healthy / "src",
            enabled=True,
            requires_dist=("auto-mas-core>=5.10.0b2.dev3",),
        ),
        _local_plugin_record(
            "bad-sdk",
            bad / "src",
            requires_dist=("auto-mas-core>=5.10.0b2",),
        ),
    ]
    messages = []
    sink = precheck.logger.add(messages.append, level="WARNING")
    try:
        targets = precheck.plugin_targets(records)
    finally:
        precheck.logger.remove(sink)
    assert targets == [str(healthy.resolve())]
    warnings = [str(message.record["message"]) for message in messages]
    assert len(warnings) == 1
    assert "bad-sdk" in warnings[0]
    assert "auto-mas-core>=5.10.0b2" in warnings[0]
    assert "5.10.0b2.dev3" in warnings[0]
    assert "仍会尝试加载" in warnings[0]


def test_loader_still_loads_incompatible_local_plugin_for_joint_debugging(monkeypatch, tmp_path):
    """版本不匹配不阻断加载：联调时可同时加载宿主侧与跨版本插件侧代码。"""
    monkeypatch.setattr(
        "app.plugin.runtime.core_version.current_core_version",
        lambda: "5.10.0b2.dev3",
    )
    good_project = tmp_path / "good"
    bad_project = tmp_path / "bad"
    _write_local_project(good_project)
    _write_local_project(bad_project)
    good_package = good_project / "src" / "good_local"
    good_package.mkdir(parents=True)
    (good_package / "__init__.py").write_text(
        "from auto_mas_core import BasePlugin\n"
        "class Plugin(BasePlugin):\n"
        "    pass\n"
        "PLUGIN = Plugin\n",
        encoding="utf-8",
    )
    bad_package = bad_project / "src" / "bad_local"
    bad_package.mkdir(parents=True)
    (bad_package / "__init__.py").write_text(
        "from auto_mas_core import BasePlugin\n"
        "class Plugin(BasePlugin):\n"
        "    def value(self):\n"
        "        return 7\n"
        "PLUGIN = Plugin\n",
        encoding="utf-8",
    )
    good = _local_plugin_record(
        "good-local",
        good_project / "src",
        import_name="good_local",
        requires_dist=("auto-mas-core>=5.10.0b2.dev3",),
    )
    bad = _local_plugin_record(
        "bad-local",
        bad_project / "src",
        import_name="bad_local",
        requires_dist=("auto-mas-core>=5.10.0b2",),
    )
    plugin_cls = loader.load(good)
    try:
        assert plugin_cls.__module__ == "good_local"
    finally:
        loader.clear(good)
    bad_cls = loader.load(bad)
    try:
        assert bad_cls.__module__ == "bad_local"
        assert bad_cls().value() == 7
    finally:
        loader.clear(bad)
