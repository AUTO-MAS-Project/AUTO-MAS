"""联合解析保留禁用插件，并将目标宿主真实依赖写入 SDK 发行元数据。"""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zipfile import ZipFile

import pytest
from packaging.requirements import Requirement

from app.plugin.types import PluginCodeDrift
from app.plugin.uv import ops, precheck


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


def test_official_pypi_is_always_last_candidate(monkeypatch):
    """旧配置把官方源记为优先时也要跳过，避免回退到跨境慢源。"""
    from app.core import Config

    monkeypatch.setattr(Config.setting.uv, "preferred_mirror", ops._OFFICIAL_MIRROR)
    candidates = ops.candidates()
    assert candidates[0] == "https://mirrors.cloud.tencent.com/pypi/simple/"
    assert candidates[-1] == ops._OFFICIAL_MIRROR
    assert candidates.count(ops._OFFICIAL_MIRROR) == 1


@pytest.mark.asyncio
async def test_resolution_cache_reuses_result_and_skips_compile(tmp_path, monkeypatch):
    """相同输入第二次直接复用缓存，不再启动 uv 编译。"""
    cache_file = tmp_path / "cache.json"
    calls = []

    async def execute(*args, **kwargs):
        calls.append(args)
        output = precheck.Path(args[args.index("--output-file") + 1])
        output.write_text("plugin-a==1.0\n", encoding="utf-8")
        return SimpleNamespace(returncode=0, stderr="", stdout="")

    monkeypatch.setattr(precheck, "_resolution_cache_enabled", lambda: True)
    monkeypatch.setattr(precheck, "_resolution_cache_path", lambda: cache_file)
    monkeypatch.setattr(
        precheck, "_install_resolved", AsyncMock(return_value=(True, False))
    )
    monkeypatch.setattr(precheck.ProcessRunner, "run_process", execute)
    monkeypatch.setattr(precheck, "ensure", lambda: "uv")
    monkeypatch.setattr(precheck, "candidates", lambda: ["https://mirror.test/simple"])
    monkeypatch.setattr(precheck, "mark_ok", AsyncMock())

    kwargs = {
        "targets": ["plugin-a==1.0"],
        "core_version": "v5.9.0-beta.1",
        "dependencies": ["shared-lib==2"],
    }
    first = await precheck.resolve_environment(**kwargs)
    second = await precheck.resolve_environment(**kwargs)

    assert first.ok and first.resolved == ("plugin-a",)
    assert second.ok and second.resolved == ("plugin-a",)
    assert len(calls) == 1
    assert cache_file.is_file()


def test_resolution_cache_key_changes_with_local_manifest(tmp_path):
    """本地插件 pyproject 内容变化时缓存键失效，不能沿用旧解析结果。"""
    project = tmp_path / "plugin"
    project.mkdir()
    manifest = project / "pyproject.toml"
    manifest.write_text(
        '[project]\nname = "plugin-a"\nversion = "1.0"\n', encoding="utf-8"
    )
    kwargs = {
        "version": "5.9.0b1",
        "targets": [str(project)],
        "dependencies": ["shared-lib==2"],
        "constraints": [],
        "python_version": "3.12.13",
        "preserved_dists": None,
        "host_metadata": None,
        "only_binary": True,
    }
    first = precheck._resolution_cache_key(**kwargs)
    manifest.write_text(
        '[project]\nname = "plugin-a"\nversion = "1.1"\n', encoding="utf-8"
    )
    second = precheck._resolution_cache_key(**kwargs)
    assert first != second


def _fake_distribution(target, name, version):
    """在候选目录写入最小可读的发行元数据，供安装结果版本核对。"""
    info = target / f"{name.replace('-', '_')}-{version}.dist-info"
    info.mkdir(parents=True, exist_ok=True)
    (info / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
        encoding="utf-8",
    )


def _install_bounds(text):
    """取安装 requirements 的包名与范围约束集合（不依赖 uv 输出里的约束顺序）。"""
    requirement = Requirement(next(line for line in text.splitlines() if line.strip()))
    return requirement.name, {str(item) for item in requirement.specifier}


@pytest.mark.asyncio
async def test_empty_resolution_creates_destination_for_cold_and_cached(
    tmp_path, monkeypatch
):
    """空解（冷解与缓存命中）也必须创建候选目录，供环境替换使用。"""
    cache_file = tmp_path / "cache.json"
    compile_calls = []

    async def execute(*args, **kwargs):
        compile_calls.append(args)
        output = precheck.Path(args[args.index("--output-file") + 1])
        output.write_text("", encoding="utf-8")
        return SimpleNamespace(returncode=0, stderr="", stdout="")

    monkeypatch.setattr(precheck, "_resolution_cache_enabled", lambda: True)
    monkeypatch.setattr(precheck, "_resolution_cache_path", lambda: cache_file)
    monkeypatch.setattr(precheck.ProcessRunner, "run_process", execute)
    monkeypatch.setattr(precheck, "ensure", lambda: "uv")
    monkeypatch.setattr(precheck, "candidates", lambda: ["https://mirror.test/simple"])
    monkeypatch.setattr(precheck, "mark_ok", AsyncMock())

    kwargs = {
        "targets": [],
        "core_version": "v5.9.0-beta.1",
        "dependencies": ["shared-lib==2"],
    }
    cold = tmp_path / "cold-site-packages"
    first = await precheck.resolve_environment(**kwargs, destination=cold)
    assert first.ok and first.resolved == ()
    assert cold.is_dir()
    assert len(compile_calls) == 1

    cached = tmp_path / "cached-site-packages"
    second = await precheck.resolve_environment(**kwargs, destination=cached)
    assert second.ok and second.resolved == ()
    assert cached.is_dir()
    assert len(compile_calls) == 1


@pytest.mark.asyncio
async def test_install_failure_retries_same_lock_then_reparses_with_next_mirror(
    tmp_path, monkeypatch
):
    """首个镜像旧锁定方案装不上时，快速重试一次后仍要用其余镜像重新求解。"""
    mirrors = [
        "https://first.test/simple",
        "https://second.test/simple",
        "https://third.test/simple",
    ]
    compiles = []
    installs = []

    async def execute(*args, **kwargs):
        mirror = args[args.index("--index-url") + 1]
        if "compile" in args:
            output = precheck.Path(args[args.index("--output-file") + 1])
            assert not output.exists(), "每次求解必须使用全新的输出文件"
            compiles.append(mirror)
            if mirror == mirrors[0]:
                output.write_text("plugin-a==1.0\n", encoding="utf-8")
            elif mirror == mirrors[1]:
                output.write_text("plugin-a==2.0\n", encoding="utf-8")
            else:
                raise AssertionError("不应跳过第二个镜像的重新求解")
            return SimpleNamespace(returncode=0, stderr="", stdout="")
        requirement_file = precheck.Path(args[args.index("--requirements") + 1])
        text = requirement_file.read_text(encoding="utf-8")
        installs.append((mirror, _install_bounds(text)))
        if installs[-1][1] == ("plugin-a", {">=1.0", "<=1.0"}):
            return SimpleNamespace(returncode=1, stderr="install failed", stdout="")
        assert installs[-1][1] == ("plugin-a", {">=2.0", "<=2.0"})
        target = precheck.Path(args[args.index("--target") + 1])
        _fake_distribution(target, "plugin-a", "2.0")
        return SimpleNamespace(returncode=0, stderr="", stdout="")

    mark_ok = AsyncMock()
    monkeypatch.setattr(precheck.ProcessRunner, "run_process", execute)
    monkeypatch.setattr(precheck, "ensure", lambda: "uv")
    monkeypatch.setattr(precheck, "candidates", lambda: mirrors)
    monkeypatch.setattr(precheck, "mark_ok", mark_ok)
    destination = tmp_path / "site-packages"
    result = await precheck.resolve_environment(
        targets=["plugin-a>=1"],
        core_version="v5.9.0-beta.1",
        dependencies=[],
        destination=destination,
    )

    assert result.ok and result.resolved == ("plugin-a",)
    assert compiles == mirrors[:2]
    assert installs == [
        (mirrors[0], ("plugin-a", {">=1.0", "<=1.0"})),
        (mirrors[1], ("plugin-a", {">=1.0", "<=1.0"})),
        (mirrors[1], ("plugin-a", {">=2.0", "<=2.0"})),
    ]
    mark_ok.assert_awaited_once_with(mirrors[1])


@pytest.mark.asyncio
async def test_cached_resolution_rechecks_availability_and_reparses_after_failure(
    tmp_path, monkeypatch
):
    """缓存版本当前不可安装（如已撤回）时删缓存，用全新输出文件重新求解。"""
    cache_file = tmp_path / "cache.json"
    mirrors = ["https://first.test/simple", "https://second.test/simple"]
    compiles = []
    installs = []

    async def execute(*args, **kwargs):
        mirror = args[args.index("--index-url") + 1]
        if "compile" in args:
            output = precheck.Path(args[args.index("--output-file") + 1])
            assert not output.exists(), "重算不能沿用上一轮写出的锁定文件"
            compiles.append((mirror, output))
            output.write_text(
                "plugin-a==1.0\n" if len(compiles) == 1 else "plugin-a==2.0\n",
                encoding="utf-8",
            )
            return SimpleNamespace(returncode=0, stderr="", stdout="")
        requirement_file = precheck.Path(args[args.index("--requirements") + 1])
        text = requirement_file.read_text(encoding="utf-8")
        installs.append(_install_bounds(text))
        if installs[-1] == ("plugin-a", {">=1.0", "<=1.0"}):
            return SimpleNamespace(returncode=1, stderr="install failed", stdout="")
        assert installs[-1] == ("plugin-a", {">=2.0", "<=2.0"})
        target = precheck.Path(args[args.index("--target") + 1])
        _fake_distribution(target, "plugin-a", "2.0")
        return SimpleNamespace(returncode=0, stderr="", stdout="")

    monkeypatch.setattr(precheck, "_resolution_cache_enabled", lambda: True)
    monkeypatch.setattr(precheck, "_resolution_cache_path", lambda: cache_file)
    monkeypatch.setattr(precheck.ProcessRunner, "run_process", execute)
    monkeypatch.setattr(precheck, "ensure", lambda: "uv")
    monkeypatch.setattr(precheck, "candidates", lambda: mirrors)
    monkeypatch.setattr(precheck, "mark_ok", AsyncMock())
    kwargs = {
        "targets": ["plugin-a>=1"],
        "core_version": "v5.9.0-beta.1",
        "dependencies": [],
    }
    warm = await precheck.resolve_environment(**kwargs)
    assert warm.ok and warm.resolved == ("plugin-a",)
    assert "plugin-a==1.0" in cache_file.read_text(encoding="utf-8")

    destination = tmp_path / "site-packages"
    result = await precheck.resolve_environment(**kwargs, destination=destination)

    assert result.ok and result.resolved == ("plugin-a",)
    assert len(compiles) == 2
    assert compiles[0][1] != compiles[1][1]
    assert installs == [
        ("plugin-a", {">=1.0", "<=1.0"}),
        ("plugin-a", {">=1.0", "<=1.0"}),
        ("plugin-a", {">=2.0", "<=2.0"}),
    ]
    assert "plugin-a==2.0" in cache_file.read_text(encoding="utf-8")
    assert (destination / "plugin_a-2.0.dist-info" / "METADATA").is_file()


@pytest.mark.asyncio
async def test_blank_data_root_cached_empty_resolution_replaces_environment(
    isolated_app_paths, monkeypatch
):
    """空白数据根冷解与缓存命中空解都能替换候选目录、写指纹并完成后端初始化。"""
    from app.config import ConfigCollection
    from app.core.plugin.manager import _PluginManager
    from app.models.config import PluginMeta, PluginRecord, PluginRegistryCollection
    from app.plugin.types import PluginState
    from app.plugin.uv import ops

    config = isolated_app_paths
    registry = PluginRegistryCollection.build([PluginRecord])
    catalog = ConfigCollection[PluginMeta].build([PluginMeta])
    await registry.activate()
    await catalog.activate()
    monkeypatch.setattr(config, "plugin_registry", registry)
    monkeypatch.setattr(config, "plugin_catalog", catalog)
    monkeypatch.setattr(config.setting.uv, "resolution_cache", True)
    monkeypatch.syspath_prepend(
        str(config.source_path / "plugins" / "auto_mas_core" / "src")
    )

    compilations = []
    real_run = precheck.ProcessRunner.run_process

    async def counting(*args, **kwargs):
        if "compile" in args:
            compilations.append(args)
        return await real_run(*args, **kwargs)

    monkeypatch.setattr(precheck.ProcessRunner, "run_process", counting)

    manager = _PluginManager()
    try:
        await manager.initialize()
        assert manager.initialized is True
        site = ops.site_dir(activate=False)
        marker = site.parent / "environment.json"
        assert site.is_dir()
        assert marker.is_file()
        core = registry.by_name("auto_mas_core")
        assert core is not None and core.info.state == PluginState.ENABLED
        assert len(compilations) >= 1
        assert (config.data_path / precheck._RESOLUTION_CACHE_FILE).is_file()
    finally:
        await manager.shutdown()

    # 环境记录丢失触发重建，此时解析缓存命中空解，候选目录必须仍被创建并完成替换。
    marker.unlink()
    before = len(compilations)
    restarted = _PluginManager()
    try:
        await restarted.initialize()
        assert restarted.initialized is True
        assert site.is_dir()
        assert marker.is_file()
        core = registry.by_name("auto_mas_core")
        assert core is not None and core.info.state == PluginState.ENABLED
        assert len(compilations) == before
    finally:
        await restarted.shutdown()


@pytest.mark.asyncio
async def test_cached_yanked_release_is_rejected_and_reparsed_with_real_uv(
    tmp_path, monkeypatch
):
    """真实 uv：缓存里的版本被撤回后，安装阶段拒绝它并重新选出可装候选。"""
    import functools
    import http.server
    import threading
    from zipfile import ZIP_DEFLATED, ZipFile

    index = tmp_path / "index"
    package_dir = index / "simple" / "demo"
    package_dir.mkdir(parents=True)

    def write_wheel(version):
        path = package_dir / f"demo-{version}-py3-none-any.whl"
        with ZipFile(path, "w", ZIP_DEFLATED) as wheel:
            wheel.writestr(
                f"demo-{version}.dist-info/METADATA",
                f"Metadata-Version: 2.1\nName: demo\nVersion: {version}\n",
            )
            wheel.writestr(
                f"demo-{version}.dist-info/WHEEL",
                "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
            )
            wheel.writestr(f"demo-{version}.dist-info/RECORD", "")
        return path

    old = write_wheel("1.0")

    def write_page(yanked):
        old_link = (
            f'<a href="{old.name}" data-yanked="regression">old</a>'
            if yanked
            else f'<a href="{old.name}">old</a>'
        )
        links = [old_link]
        if yanked:
            links.append('<a href="demo-2.0-py3-none-any.whl">new</a>')
        (package_dir / "index.html").write_text("\n".join(links), encoding="utf-8")

    write_page(False)

    class Handler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def end_headers(self):
            self.send_header("Cache-Control", "no-store")
            super().end_headers()

    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(Handler, directory=str(index))
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    cache_file = tmp_path / "cache.json"
    try:
        monkeypatch.delenv("UV_DEFAULT_INDEX", raising=False)
        monkeypatch.delenv("UV_INDEX_URL", raising=False)
        monkeypatch.setenv("UV_NO_CACHE", "1")
        monkeypatch.setattr(precheck, "_resolution_cache_enabled", lambda: True)
        monkeypatch.setattr(precheck, "_resolution_cache_path", lambda: cache_file)
        monkeypatch.setattr(
            precheck,
            "candidates",
            lambda: [f"http://127.0.0.1:{server.server_port}/simple"],
        )
        monkeypatch.setattr(precheck, "mark_ok", AsyncMock())
        kwargs = {
            "targets": ["demo>=1"],
            "core_version": "v5.9.0-beta.1",
            "dependencies": [],
        }
        warm = await precheck.resolve_environment(**kwargs)
        assert warm.ok and warm.resolved == ("demo",)
        assert "demo==1.0" in cache_file.read_text(encoding="utf-8")

        write_wheel("2.0")
        write_page(True)
        destination = tmp_path / "site-packages"
        result = await precheck.resolve_environment(**kwargs, destination=destination)
        assert result.ok and result.resolved == ("demo",)
        assert (destination / "demo-2.0.dist-info").is_dir()
        assert not (destination / "demo-1.0.dist-info").exists()
        assert "demo==2.0" in cache_file.read_text(encoding="utf-8")
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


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
    name: str, project_dir: Path | None, *, enabled: bool = False
) -> SimpleNamespace:
    return SimpleNamespace(
        info=SimpleNamespace(
            plugin_name=name,
            package_name="",
            source="local",
            enabled=enabled,
            code_drift=PluginCodeDrift.NORMAL,
        ),
        _project_dir=project_dir,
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


@pytest.mark.parametrize("env", ["development", "production"])
def test_local_plugin_targets_isolate_invalid_metadata(monkeypatch, tmp_path, env):
    """本地插件元数据无效时只隔离该候选，不按环境抛错。"""
    bad = tmp_path / "bad-metadata"
    bad.mkdir()
    (bad / "pyproject.toml").write_text("[project\n", encoding="utf-8")
    monkeypatch.setenv("AUTO_MAS_ENV", env)
    messages = []
    sink = precheck.logger.add(messages.append, level="WARNING")
    try:
        assert (
            precheck.plugin_targets([_local_plugin_record("bad-metadata", bad / "src")])
            == []
        )
    finally:
        precheck.logger.remove(sink)
    assert any("bad-metadata" in str(message.record["message"]) for message in messages)
