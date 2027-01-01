"""联合解析保留禁用插件，并将目标宿主真实依赖写入 SDK 发行元数据。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock
from zipfile import ZipFile

import httpx
import pytest
from packaging.requirements import Requirement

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
@pytest.mark.parametrize(
    ("mutator", "message"),
    [
        (
            lambda text: text.replace('requires-python=">=3.12"\n', ""),
            "requires-python",
        ),
        (
            lambda text: (
                text.split("[package.metadata]\n")[0]
                + '[[package]]\nname="dep"\nversion="1.0"\n'
            ),
            "metadata.requires-dist",
        ),
        (
            lambda text: text.replace(
                'requires-dist=[{name="dep"}]', "requires-dist=[123]"
            ),
            "metadata.requires-dist",
        ),
        (
            lambda text: text + '\n[[package]]\nname="auto-mas"\nversion="6.0.0"\n',
            "不唯一",
        ),
        (
            lambda text: text.replace('[[package]]\nname="dep"\nversion="1.0"\n', ""),
            "缺少依赖包",
        ),
    ],
)
async def test_target_lock_rejects_incomplete_or_ambiguous_lockfile(mutator, message):
    """缺字段、畸形声明、主包重复或缺少传递包时必须显式失败，不能静默跳过。"""
    project = (
        '[project]\nname="auto-mas"\nversion="6.0.0"\n'
        'requires-python=">=3.12"\ndependencies=["dep"]\n'
    )
    lockfile = (
        'version=1\nrequires-python=">=3.12"\n'
        '[[package]]\nname="auto-mas"\nversion="6.0.0"\n'
        'dependencies=[{name="dep"}]\n'
        '[package.metadata]\nrequires-dist=[{name="dep"}]\n'
        '[[package]]\nname="dep"\nversion="1.0"\n'
    )
    with pytest.raises(ValueError, match=message):
        await precheck.locked_dependencies(
            project=project, lockfile=mutator(lockfile), python_version="3.12.13"
        )


@pytest.mark.asyncio
async def test_joint_solver_uses_one_environment_for_all_plugins(monkeypatch):
    """验证依赖预检在同一次解析中联合考虑全部插件与目标 core，防止逐包检查漏掉交叉冲突。"""
    from app.core import Config

    invocations = []
    proxy_url = "http://127.0.0.1:12450"
    monkeypatch.setattr(
        type(Config), "proxy", property(lambda _: httpx.Proxy(proxy_url))
    )

    async def execute(*args, **kwargs):
        """核对临时 core 元数据和两个插件共同进入解析命令，再返回共享依赖冲突结果。"""
        nonlocal proxy_url
        env = kwargs["env"]
        assert env["https_proxy"] == proxy_url
        assert "127.0.0.1" in env["no_proxy"].split(",")
        # 第二个镜像在下一次调用读取当前设置，不复用旧地址。
        proxy_url = "http://127.0.0.1:12451"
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
            returncode=1,
            stderr="failed to connect"
            if len(invocations) == 1
            else "No solution found: conflicting shared-lib",
            stdout="",
        )

    monkeypatch.setattr(precheck.ProcessRunner, "run_process", execute)
    monkeypatch.setattr(precheck, "ensure", lambda: "uv")
    monkeypatch.setattr(
        precheck,
        "candidates",
        lambda: [
            "https://first.test/simple",
            "https://second.test/simple",
            "https://third.test/simple",
        ],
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
@pytest.mark.parametrize(
    "diagnostic",
    [
        "Because all versions of plugin-a depend on shared-lib==1 and you require shared-lib==2",
        "there is no version of plugin-a==1.0",
    ],
)
async def test_solver_tries_next_source_when_release_is_not_mirrored(
    monkeypatch, diagnostic
):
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
            stderr=f"No solution found: {diagnostic}" if mirror == mirrors[0] else "",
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
async def test_last_success_precedes_official_without_duplicates(monkeypatch, tmp_path):
    from app.core import Config
    from app.plugin.package_indexes import DEFAULT_MIRRORS, OFFICIAL_MIRROR

    monkeypatch.setattr(Config, "cache_path", tmp_path / "cache")
    assert ops.candidates()[0] == OFFICIAL_MIRROR
    mirror = "https://mirrors.aliyun.com/pypi/simple/"
    await ops.mark_ok(mirror)
    assert ops.candidates() == [
        mirror,
        *(url for url in DEFAULT_MIRRORS if url != mirror),
    ]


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
        "host_metadata": None,
        "only_binary": True,
    }
    first = precheck._resolution_cache_key(**kwargs)
    manifest.write_text(
        '[project]\nname = "plugin-a"\nversion = "1.1"\n', encoding="utf-8"
    )
    second = precheck._resolution_cache_key(**kwargs)
    assert first != second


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
