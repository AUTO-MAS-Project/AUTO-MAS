"""冷启动联合升级的真实离线求解、安装与同进程启用契约。"""

import functools
import http.server
import importlib
import importlib.metadata
import json
import os
import platform
import shutil
import subprocess
import sys
import textwrap
import threading
from pathlib import Path
from zipfile import ZipFile

import pytest
import tomli_w
from packaging.version import Version

from app.core.config import plugin_upgrade
from app.core.plugin.manager import _PluginManager
from app.models.config import PluginMeta, PluginRecord, PluginRegistryCollection
from app.plugin.errors import PluginError, PluginPrecheckError
from app.plugin.runtime import loader
from app.plugin.uv import environment, ops, precheck


@pytest.fixture(autouse=True)
def isolated_installed_plugins():
    """联合环境用例只发现其临时发行包，专项测试依赖继续由专项夹具装配。"""
    test_plugins = Path(__file__).resolve().parents[2] / ".test-plugins"
    # 让用例自己的路径调整先撤销，再恢复专项测试的发行包路径。
    with pytest.MonkeyPatch.context() as isolated:
        isolated.setattr(
            sys, "path", [item for item in sys.path if item != str(test_plugins)]
        )
        yield


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
async def test_installation_confirmation_preserves_backup_on_pre_enable_failure(
    isolated_app_paths, monkeypatch, enabled
):
    """需要启用的插件预检查失败时不能确认安装或删除原件；用户停用的插件仍可确认。"""
    from uuid import uuid4

    from app.models.schema import PluginInstallation
    from app.plugin.uv import environment

    config = isolated_app_paths
    registry = PluginRegistryCollection.build([PluginRecord])
    await registry.activate()
    monkeypatch.setattr(config, "plugin_registry", registry)
    source = config.plugins_path / "enable_probe"
    source.mkdir(parents=True)
    (source / "__init__.py").write_text(
        "from app.plugin.base import BasePlugin\n"
        "class Plugin(BasePlugin):\n"
        "    async def pre_enable(self):\n"
        "        raise RuntimeError('pre-enable rejected')\n"
        "PLUGIN = Plugin\n",
        encoding="utf-8",
    )
    uid = registry.add(
        PluginRecord,
        payload={
            "info": {
                "plugin_name": "enable_probe",
                "import_name": "enable_probe",
                "enabled": enabled,
            }
        },
    )
    await registry.commit()
    record = registry[uid]
    record._project_dir = config.plugins_path
    manager = _PluginManager()
    await manager.load(record)
    if enabled:
        with pytest.raises(RuntimeError, match="pre-enable rejected"):
            await manager.enable(record)
    assert record.info.state == "disabled"
    installation_id = uuid4()
    previous = ops.site_dir(activate=False).with_suffix(".previous")
    backup = previous.parent / f".publish-{installation_id}"
    previous.mkdir()
    backup.mkdir()
    environment.write_installation(
        environment.InstallationRecord(
            progress=PluginInstallation(
                installationId=installation_id,
                metaId=uuid4(),
                packageName="enable-probe",
                pluginName="enable_probe",
                version="1.0",
                state="applying",
            ),
            core_version="5.9.0b1",
            host_constraints=[],
            baseline={},
        )
    )
    if enabled:
        with pytest.raises(PluginError):
            environment.finish_installation()
        assert environment.read_installation().progress.state == "failed"
        assert previous.is_dir() and backup.is_dir()
    else:
        environment.finish_installation()
        assert environment.read_installation().progress.state == "succeeded"
        assert not previous.exists() and not backup.exists()
    await manager.unload(record)


def wheel(
    directory, *, name, version, requires=(), module="", content="", plugin_id=None
):
    """生成标准离线 wheel，供真实 uv 求解与安装，不替换依赖算法。"""
    safe = name.replace("-", "_")
    info = f"{safe}-{version}.dist-info"
    path = directory / f"{safe}-{version}-py3-none-any.whl"
    with ZipFile(path, "w") as archive:
        archive.writestr(
            f"{info}/METADATA",
            "\n".join(
                [
                    "Metadata-Version: 2.1",
                    f"Name: {name}",
                    f"Version: {version}",
                    # 不是插件时不写这行；写成空行会截断头部，后面的 Requires-Dist 就丢了。
                    *(
                        [
                            f"Keywords: auto-mas-plugin, auto-mas-id:{plugin_id or 'startup_probe'}"
                        ]
                        if plugin_id is not None or module == "startup_probe"
                        else []
                    ),
                    *(f"Requires-Dist: {item}" for item in requires),
                    "",
                    "",
                ]
            ),
        )
        archive.writestr(
            f"{info}/WHEEL",
            "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        files = []
        if module:
            file = f"{module}/__init__.py"
            archive.writestr(file, content)
            files.append(file)
        archive.writestr(
            f"{info}/RECORD",
            "\n".join(
                f"{file},,"
                for file in [
                    *files,
                    f"{info}/METADATA",
                    f"{info}/WHEEL",
                    f"{info}/RECORD",
                ]
            ),
        )
    return path


@pytest.mark.asyncio
@pytest.mark.parametrize("replacement_available", [True, False])
async def test_host_upgrade_refreshes_yanks_before_retaining_installed_version(
    isolated_app_paths, monkeypatch, tmp_path, replacement_available
):
    """新宿主不能沿用缓存中尚未撤回的旧版本；无替代时保留原环境，不降级。"""
    config = isolated_app_paths
    source = tmp_path / "source"
    (source / "plugins").mkdir(parents=True)
    (source / "pyproject.toml").write_text(
        '[project]\nname="auto-mas"\nversion="5.10.0b1"\ndependencies=[]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "source_path", source)
    monkeypatch.setattr(config, "VERSION", "v5.10.0-beta.1")
    registry = PluginRegistryCollection.build([PluginRecord])
    await registry.activate()
    monkeypatch.setattr(config, "plugin_registry", registry)
    site = ops.site_dir(activate=False)
    package = tmp_path / "index" / "simple" / "yank-probe"
    package.mkdir(parents=True)
    old = wheel(
        package,
        name="yank-probe",
        version="1.0",
        requires=["auto-mas-core>=5.10.0b1,<6"],
        plugin_id="yank_probe",
        module="yank_probe",
        content="raise RuntimeError('old plugin imported')\n",
    )
    with ZipFile(old) as archive:
        archive.extractall(site)
    lower = wheel(
        package, name="yank-probe", version="0.5", requires=["auto-mas-core<6"]
    )
    links = [f'<a href="{lower.name}">lower</a>']
    if replacement_available:
        new = wheel(
            package,
            name="yank-probe",
            version="2.0",
            requires=["auto-mas-core>=5.10.0b2,<6"],
            plugin_id="yank_probe",
            module="yank_probe",
            content="VERSION = '2.0'\n",
        )
        links.append(f'<a href="{new.name}">replacement</a>')
    page = package / "index.html"
    page.write_text(
        "\n".join([*links, f'<a href="{old.name}">original</a>']), encoding="utf-8"
    )

    class Index(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path.endswith("/yank-probe/"):
                content = page.read_bytes()
                self.send_response(200)
                self.send_header("Content-Length", str(len(content)))
                self.send_header("Content-Type", "text/html")
                self.send_header("Cache-Control", "public, max-age=86400")
                self.end_headers()
                self.wfile.write(content)
            else:
                super().do_GET()

    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(Index, directory=str(tmp_path / "index"))
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setattr(
            precheck,
            "candidates",
            lambda: [f"http://127.0.0.1:{server.server_port}/simple"],
        )
        uid = registry.add(
            PluginRecord,
            payload={
                "info": {
                    "plugin_name": "yank_probe",
                    "package_name": "yank-probe",
                    "import_name": "yank_probe",
                    "version": "1.0",
                    "source": "installed",
                }
            },
        )
        await registry.commit()
        registry[uid]._project_dir = site
        await ops.prepare_environment()
        assert _installed_versions(site) == {"yank-probe": "1.0"}
        original = (site / "yank_probe/__init__.py").read_bytes()
        saved = config.config_path / "accounts.yaml"
        saved.write_bytes(b"account: keep\n")
        page.write_text(
            "\n".join(
                [
                    *links,
                    f'<a href="{old.name}" data-yanked="SDK range incorrect">old</a>',
                ]
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(config, "VERSION", "v5.10.0-beta.2")
        if replacement_available:
            await ops.prepare_environment()
            assert _installed_versions(site) == {"yank-probe": "2.0"}
            assert (site / "yank_probe/__init__.py").read_text() == "VERSION = '2.0'\n"
            rejected = await precheck.check_core(
                package="yank-probe", version="1.0", core_version=config.VERSION
            )
            assert not rejected.ok
        else:
            with pytest.raises(PluginError, match="自动升级失败"):
                await ops.prepare_environment()
            assert _installed_versions(site) == {"yank-probe": "1.0"}
            assert (site / "yank_probe/__init__.py").read_bytes() == original
        assert saved.read_bytes() == b"account: keep\n"
        assert "yank_probe" not in sys.modules
        assert not site.with_suffix(".previous").exists()
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode",
    [
        "hot",
        "hot_reload",
        "hot_recover",
        "restart",
        "failed_start",
        "hot_io_failure",
        "user",
    ],
)
async def test_runtime_install_keeps_loaded_dependencies_until_new_process(
    isolated_app_paths, monkeypatch, tmp_path, mode
):
    """真实 uv 安装验证热导入、新进程换版及启动失败后的原环境恢复。"""
    if mode == "user":
        monkeypatch.setenv("AUTO_MAS_ENV", "production")
    config = isolated_app_paths
    source = tmp_path / "source"
    source.mkdir()
    (source / "pyproject.toml").write_text(
        '[project]\nname="auto-mas"\nversion="5.9.0b1"\ndependencies=[]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "source_path", source)
    registry = PluginRegistryCollection.build([PluginRecord])
    await registry.activate()
    monkeypatch.setattr(config, "plugin_registry", registry)
    target = ops.site_dir(activate=False)
    monkeypatch.syspath_prepend(str(target))
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    shared = wheel(
        wheels,
        name="probe-shared",
        version="1.0",
        module="probe_shared",
        content='VERSION="1.0"\n',
    )
    existing = wheel(
        wheels,
        name="startup-probe",
        version="1.0",
        module="startup_probe",
        requires=["auto-mas-core>=5,<6", "probe-shared>=1,<3"],
        content=(
            'raise ImportError("old host interface unavailable")\n'
            if mode == "hot_recover"
            else "from app.plugin.base import BasePlugin\nclass Plugin(BasePlugin): pass\nPLUGIN=Plugin\n"
        ),
    )
    for path in (shared, existing):
        with ZipFile(path) as archive:
            archive.extractall(target)
    uid = registry.add(
        PluginRecord,
        payload={
            "info": {
                "plugin_name": "startup_probe",
                "package_name": "startup-probe",
                "version": "1.0",
                "source": "installed",
                "state": "disabled",
                "enabled": mode == "hot_recover",
            }
        },
    )
    await registry.commit()
    registry[uid]._project_dir = target
    wheel(
        wheels,
        name="probe-shared",
        version="2.0",
        module="probe_shared",
        content='VERSION="2.0"\nADDED="new API"\n',
    )
    candidate = wheel(
        wheels,
        name="install-probe",
        version="1.0",
        module="install_probe",
        plugin_id="install_probe",
        requires=["auto-mas-core>=5,<6", "probe-shared>=2,<3"],
        content="from probe_shared import ADDED\nfrom app.plugin.base import BasePlugin\nclass Plugin(BasePlugin): pass\nPLUGIN=Plugin\n",
    )
    if mode in {"hot_reload", "hot_recover"}:
        candidate = wheel(
            wheels,
            name="startup-probe",
            version="2.0",
            module="startup_probe",
            requires=["auto-mas-core>=5,<6", "probe-shared>=2,<3"],
            content="from probe_shared import ADDED\nfrom app.plugin.base import BasePlugin\nclass Plugin(BasePlugin): MARKER=ADDED\nPLUGIN=Plugin\n",
        )
    monkeypatch.setattr(precheck, "candidates", lambda: ["https://offline.test/simple"])
    execute = precheck.ProcessRunner.run_process

    async def offline(*args, **kwargs):
        """只替换包索引边界，保留生产 uv 求解、完整安装及结果校验。"""
        args = list(args)
        index = args.index("--index-url")
        args[index : index + 2] = ["--no-index", "--find-links", str(wheels)]
        return await execute(*args, **kwargs)

    monkeypatch.setattr(precheck.ProcessRunner, "run_process", offline)
    from email.parser import Parser

    from app.core.i18n import I18n
    from app.plugin.runtime import market_index

    previous_sources = dict(I18n._plugin_sources)
    with ZipFile(candidate) as archive:
        declaration = Parser().parsestr(
            archive.read(
                next(
                    path
                    for path in archive.namelist()
                    if path.endswith(".dist-info/METADATA")
                )
            ).decode()
        )

    async def fetch_metadata(*args, **kwargs):
        """以真实 wheel 声明替代远端索引，保留安装入口的身份校验。"""
        return declaration

    monkeypatch.setattr(market_index, "fetch_metadata", fetch_metadata)
    old = (
        importlib.import_module("probe_shared")
        if mode in {"restart", "failed_start"}
        else None
    )
    try:
        meta = PluginMeta.build(
            info={
                "package_name": "install-probe",
                "plugin_name": "install_probe",
                "version": "1.0",
            }
        )
        manager = _PluginManager()
        previous_class = None
        if mode in {"hot_reload", "hot_recover"}:
            if mode == "hot_recover":
                from app.plugin.errors import PluginPrecheckError

                registry[uid].info.import_name = "startup_probe"
                with pytest.raises(PluginPrecheckError, match="startup_probe"):
                    await manager.load(registry[uid])
                assert registry[uid].info.state == "fault_load"
            else:
                await manager.load(registry[uid])
            previous_class = registry[uid]._plugin_cls
            meta = PluginMeta.build(
                info={
                    "package_name": "startup-probe",
                    "plugin_name": "startup_probe",
                    "version": "2.0",
                }
            )
        if mode == "hot_io_failure":
            replace, copy = Path.replace, shutil.copy2

            def fail_publish(path, destination):
                """在新版依赖已发布后模拟后续元数据文件替换失败。"""
                if Path(destination) == target / "probe_shared-2.0.dist-info/RECORD":
                    raise OSError("publication failed")
                return replace(path, destination)

            def fail_restore(source, destination, *args, **kwargs):
                """模拟即时恢复仍受磁盘故障影响，验证恢复原件不会被回收。"""
                if (
                    "original" in Path(source).parts
                    and Path(destination) == target / "probe_shared/__init__.py"
                ):
                    raise OSError("restore failed")
                return copy(source, destination, *args, **kwargs)

            with monkeypatch.context() as failure:
                failure.setattr(Path, "replace", fail_publish)
                failure.setattr(shutil, "copy2", fail_restore)
                with pytest.raises(OSError, match="restore failed"):
                    await manager.install(meta, during_startup=True)
            assert list(target.parent.glob(".publish-*/files.json"))
        else:
            result = await manager.install(meta, during_startup=mode != "user")
            assert bool(result.get("restart_required")) is (
                mode in {"restart", "failed_start", "user"}
            )
        if mode == "user":
            assert not (target / "install_probe").exists()
            assert (target.with_suffix(".pending") / "install_probe").exists()
            assert registry.by_name("install_probe") is None
        if mode in {"hot", "hot_reload", "hot_recover"}:
            installed = importlib.import_module(
                "install_probe" if mode == "hot" else "startup_probe"
            )
            assert installed.ADDED == "new API"
            assert importlib.metadata.version("probe-shared") == "2.0"
            if mode in {"hot_reload", "hot_recover"}:
                assert registry.by_name("startup_probe") is registry[uid]
                assert registry[uid]._plugin_cls is not previous_class
                assert registry[uid]._plugin_cls.MARKER == "new API"
            if mode == "hot_recover":
                assert registry[uid].info.state == "enabled"
            from app.plugin.uv.environment import read_installation

            assert read_installation().progress.state == "succeeded"

            async def unavailable_index(*args, **kwargs):
                pytest.fail("已确认的插件环境在重启时仍尝试访问包源")

            monkeypatch.setattr(
                precheck.ProcessRunner, "run_process", unavailable_index
            )
            await ops.prepare_environment()
            assert importlib.metadata.Distribution.at(
                target
                / (
                    "startup_probe-2.0.dist-info"
                    if mode in {"hot_reload", "hot_recover"}
                    else "install_probe-1.0.dist-info"
                )
            ).version == ("2.0" if mode in {"hot_reload", "hot_recover"} else "1.0")
            return
        if old is not None:
            assert sys.modules["probe_shared"] is old
            assert old.VERSION == "1.0"
            assert not (target / "install_probe").exists()
            assert importlib.metadata.version("probe-shared") == "1.0"
        child = tmp_path / "verify_new_process.py"
        child.write_text(
            textwrap.dedent("""
            import asyncio, importlib, sys
            from pathlib import Path
            from app.core import Config
            from app.models.config import PluginRecord, PluginRegistryCollection
            from app.plugin.uv import ops, environment
            Config.source_path = Path(sys.argv[1])
            Config.plugins_path = Path(sys.argv[2])
            async def verify():
                registry = PluginRegistryCollection.build([PluginRecord])
                await registry.activate()
                Config.plugin_registry = registry
                if sys.argv[3].startswith("rollback"):
                    if sys.argv[3] == "rollback_loaded":
                        registry.add(PluginRecord, payload={"info": {
                            "plugin_name": "install_probe", "package_name": "install-probe",
                            "source": "installed", "version": "1.0", "state": "fault_load",
                        }})
                        await registry.commit()
                    assert not await environment.apply_pending()
                    ops.site_dir()
                    assert importlib.import_module("probe_shared").VERSION == "1.0"
                    assert not (ops.site_dir() / "install_probe/__init__.py").exists()
                    try:
                        importlib.metadata.distribution("install-probe")
                    except importlib.metadata.PackageNotFoundError:
                        pass
                    else:
                        raise AssertionError("failed installation retained distribution metadata")
                    assert environment.read_installation().progress.state == "failed"
                    assert registry.by_name("install_probe") is None
                    return
                await ops.prepare_environment()
                ops.site_dir()
                plugin = importlib.import_module("install_probe")
                assert plugin.ADDED == "new API"
                uid = registry.add(PluginRecord, payload={"info": {
                    "plugin_name": "install_probe", "version": "1.0",
                    "state": "fault_load" if sys.argv[3] == "failed_start" else "disabled",
                }})
                await registry.commit()
                environment.finish_installation()
                assert environment.read_installation().progress.state == "succeeded"
                assert not ops.site_dir().with_suffix(".previous").exists()
            asyncio.run(verify())
        """),
            encoding="utf-8",
        )
        env = dict(
            os.environ,
            PYTHONPATH=str(Path(__file__).resolve().parents[2]),
            AUTO_MAS_ENV="production" if mode == "user" else "development",
        )
        args = [
            sys.executable,
            "-X",
            "utf8",
            str(child),
            str(source),
            str(config.plugins_path),
        ]
        result = subprocess.run(
            [*args, "rollback" if mode == "hot_io_failure" else mode],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        assert (result.returncode != 0) is (mode == "failed_start"), (
            result.stdout + result.stderr
        )
        if mode == "failed_start":
            assert "新插件环境加载失败" in result.stderr
            result = subprocess.run(
                [*args, "rollback_loaded"],
                cwd=tmp_path,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
            assert result.returncode == 0, result.stdout + result.stderr
        if old is not None:
            assert old.VERSION == "1.0"
    finally:
        I18n.set_plugin_sources(previous_sources)
        for name in ("probe_shared", "startup_probe", "install_probe"):
            sys.modules.pop(name, None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "enabled, compatible, local",
    [
        (True, True, False),
        (False, True, False),
        (True, False, False),
        (True, True, True),
    ],
)
async def test_cold_upgrade_preserves_host_and_config_and_enables_without_restart(
    isolated_app_paths, monkeypatch, tmp_path, enabled, compatible, local
):
    """旧代码不导入；成功后原进程可启用，宿主冲突时保留原安装和全部配置。"""
    config = isolated_app_paths
    source = tmp_path / "source"
    (source / "plugins").mkdir(parents=True)
    (source / "pyproject.toml").write_text(
        '[project]\nname="auto-mas"\nversion="6.0.0"\ndependencies=["probe-host==1.0"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "source_path", source)
    monkeypatch.setattr(config, "VERSION", "v6.0.0")
    registry = PluginRegistryCollection.build([PluginRecord])
    await registry.activate()
    monkeypatch.setattr(config, "plugin_registry", registry)
    target = ops.site_dir(activate=False)
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    host = tmp_path / "host"
    host.mkdir()
    host_wheel = wheel(
        wheels,
        name="probe-host",
        version="1.0",
        module="probe_host",
        content='VERSION="1.0"\n',
    )
    with ZipFile(host_wheel) as archive:
        archive.extractall(host)
    old = wheel(
        wheels,
        name="startup-probe",
        version="1.0",
        module="startup_probe",
        requires=["auto-mas-core>=5,<6", "probe-host==1.0"],
        content='raise RuntimeError("old plugin imported")\n',
    )
    with ZipFile(old) as archive:
        archive.extractall(target)
    wheel(wheels, name="probe-host", version="2.0")
    wheel(
        wheels,
        name="startup-probe",
        version="2.0",
        module="startup_probe",
        requires=[
            "auto-mas-core>=6,<7",
            f"probe-host=={'1.0' if compatible else '2.0'}",
        ],
        content='from app.plugin.base import BasePlugin\nimport probe_host\nclass Plugin(BasePlugin):\n    async def on_enable(self):\n        self.result = ("2.0", probe_host.VERSION)\nPLUGIN=Plugin\n',
    )
    uid = registry.add(
        PluginRecord,
        payload={
            "info": {
                "plugin_name": "startup_probe",
                "package_name": "startup-probe",
                "import_name": "startup_probe",
                "version": "1.0",
                "source": "installed",
                "enabled": enabled,
            }
        },
    )
    await registry.commit()
    registry[uid]._project_dir = target
    if local:
        project = source / "plugins/local"
        module = project / "src/startup_probe"
        module.mkdir(parents=True)
        (project / "pyproject.toml").write_text(
            tomli_w.dumps(
                {
                    "project": {
                        "name": "startup-probe",
                        "version": "3.0",
                        "requires-python": ">=3.12",
                        "keywords": ["auto-mas-plugin", "auto-mas-id:startup_probe"],
                        "dependencies": ["auto-mas-core>=6,<7", "probe-host==1.0"],
                    }
                }
            ),
            encoding="utf-8",
        )
        (module / "__init__.py").write_text(
            'from app.plugin.base import BasePlugin\nimport probe_host\nclass Plugin(BasePlugin):\n    async def on_enable(self):\n        self.result = ("3.0", probe_host.VERSION)\nPLUGIN=Plugin\n',
            encoding="utf-8",
        )
        registry[uid].info.source = "local"
        registry[uid].info.version = "3.0"
        await registry[uid].commit()
        registry[uid]._project_dir = project / "src"
    saved = config.config_path / "upgrade-probe.yaml"
    saved.parent.mkdir(parents=True, exist_ok=True)
    saved.write_bytes(b"account: keep\n")
    monkeypatch.syspath_prepend(str(host))
    monkeypatch.syspath_prepend(str(target))
    monkeypatch.setattr(precheck.site, "getsitepackages", lambda: [str(host)])
    monkeypatch.setattr(precheck, "candidates", lambda: ["https://offline.test/simple"])
    execute = precheck.ProcessRunner.run_process

    async def offline(*args, **kwargs):
        """仅将外部 PyPI 替换为本地 wheel 集合，仍执行真实 uv 解析和安装。"""
        args = list(args)
        index = args.index("--index-url")
        args[index : index + 2] = ["--no-index", "--find-links", str(wheels)]
        return await execute(*args, **kwargs)

    monkeypatch.setattr(precheck.ProcessRunner, "run_process", offline)
    host_module = importlib.import_module("probe_host")
    from app.core.i18n import I18n

    previous_sources = dict(I18n._plugin_sources)
    before = (target / "startup_probe" / "__init__.py").read_bytes()
    try:
        conflicts = await precheck.precheck_core_bump(
            "v6.0.0",
            plugins=registry.values(),
            dependencies=["probe-host==1.0"],
            python_version=platform.python_version(),
        )
        assert bool(conflicts) is not compatible
        if not compatible:
            with pytest.raises(PluginError):
                await ops.prepare_environment()
            assert (target / "startup_probe" / "__init__.py").read_bytes() == before
        else:
            await ops.prepare_environment()
            assert "startup_probe" not in sys.modules
            assert not (target / "probe_host").exists()
            expected_version = "1.0" if local else "2.0"
            assert json.loads(
                (target.parent / "environment.json").read_text(encoding="utf-8")
            )["plugins"] == (
                [str(project.resolve())] if local else ["startup-probe==2.0"]
            )
            assert json.loads(
                (target.parent / "environment.json").read_text(encoding="utf-8")
            )["installed"] == {"startup-probe": expected_version}
            assert (
                importlib.metadata.Distribution.at(
                    target / f"startup_probe-{expected_version}.dist-info"
                ).version
                == expected_version
            )
            ops.site_dir()
            if local:
                from app.plugin.runtime import discover

                await discover.refresh(installed_path=target)
                assert registry.by_name("startup_probe") is registry[uid]
                assert registry[uid].info.source == "local"
                assert registry[uid].info.is_local
            if enabled:
                if local:
                    from app.plugin.runtime import loader

                    plugin = loader.load(registry[uid])()
                else:
                    plugin = importlib.import_module("startup_probe").PLUGIN()
                await plugin.on_enable()
                assert plugin.result == ("3.0" if local else "2.0", "1.0")
        assert sys.modules["probe_host"] is host_module
        assert registry[uid].info.enabled is enabled
        assert saved.read_bytes() == b"account: keep\n"
    finally:
        I18n.set_plugin_sources(previous_sources)
        sys.modules.pop("startup_probe", None)
        sys.modules.pop("probe_host", None)


FAMILY_MODULES = ("fam_service", "fam_adapter_a", "fam_adapter_b", "fam_adapter_c")
FAMILY_PLUGIN = "from app.plugin.base import BasePlugin\nclass Plugin(BasePlugin): pass\nPLUGIN=Plugin\n"


async def _plugin_family(config, monkeypatch, tmp_path, *, stuck):
    """已装 0.1 全家（服务 + 只认服务 0.1.x 的两个专项）和一个无关插件，
    索引里有 0.2 全家和无关插件 2.0；``stuck`` 时另装一个没有新版本的同族专项。"""
    source = tmp_path / "source"
    (source / "plugins").mkdir(parents=True)
    (source / "pyproject.toml").write_text(
        '[project]\nname="auto-mas"\nversion="5.9.0b1"\ndependencies=[]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "source_path", source)
    registry = PluginRegistryCollection.build([PluginRecord])
    await registry.activate()
    monkeypatch.setattr(config, "plugin_registry", registry)
    site = ops.site_dir(activate=False)
    monkeypatch.syspath_prepend(str(site))
    wheels = tmp_path / "wheels"
    wheels.mkdir()

    def plugin(name, version, *requires):
        module = name.replace("-", "_")
        return wheel(
            wheels,
            name=name,
            version=version,
            module=module,
            plugin_id=module,
            content=FAMILY_PLUGIN,
            requires=["auto-mas-core>=5,<6", *requires],
        )

    old_service, new_service = "fam-service>=0.1,<0.2", "fam-service>=0.2,<0.3"
    installed = [
        plugin("fam-service", "0.1.0"),
        plugin("fam-adapter-a", "0.1.0", old_service),
        plugin("fam-adapter-b", "0.1.0", old_service),
        plugin("fam-unrelated", "1.0"),
    ]
    if stuck:
        installed.append(plugin("fam-adapter-c", "0.1.0", old_service))
    for path in installed:
        with ZipFile(path) as archive:
            archive.extractall(site)
    plugin("fam-service", "0.2.0")
    plugin("fam-adapter-a", "0.2.0", new_service)
    plugin("fam-adapter-b", "0.2.0", new_service)
    plugin("fam-unrelated", "2.0")
    importlib.invalidate_caches()
    from app.plugin.runtime import discover

    await discover.refresh()
    monkeypatch.setattr(precheck, "candidates", lambda: ["https://offline.test/simple"])
    execute = precheck.ProcessRunner.run_process

    async def offline(*args, **kwargs):
        """只把包索引换成本地 wheel 目录，求解与安装都是真 uv。"""
        args = list(args)
        if "--index-url" in args:
            index = args.index("--index-url")
            args[index : index + 2] = ["--no-index", "--find-links", str(wheels)]
        return await execute(*args, **kwargs)

    monkeypatch.setattr(precheck.ProcessRunner, "run_process", offline)
    return registry, site


def _installed_versions(site):
    return {
        dist.metadata["Name"]: dist.version
        for dist in importlib.metadata.distributions(path=[str(site)])
    }


def _upgrade_request(package):
    # 主程序升级补装专项的入口：不带版本，由调用方给版本下限。
    return PluginMeta.build(
        info={
            "package_name": package,
            "plugin_name": package.replace("-", "_"),
            "version": "",
        }
    )


@pytest.mark.asyncio
async def test_family_plugins_upgrade_together_and_unrelated_plugin_stays(
    isolated_app_paths, monkeypatch, tmp_path
):
    """装专项 0.2 时已加载的服务插件 0.1 挡路：同族一起升到 0.2、等重启生效，无关插件不动。"""
    registry, site = await _plugin_family(
        isolated_app_paths, monkeypatch, tmp_path, stuck=False
    )
    manager = _PluginManager()
    try:
        await manager.load(registry.by_name("fam_service"))
        result = await manager.install(
            _upgrade_request("fam-adapter-a"),
            minimum_version=Version("0.2.0"),
            during_startup=True,
        )
        assert result == {"restart_required": True}
        # 运行中的环境原样，重启后生效的候选环境里整族都是 0.2。
        assert _installed_versions(site)["fam-service"] == "0.1.0"
        pending = _installed_versions(site.with_suffix(".pending"))
        assert {
            name: pending[name]
            for name in ("fam-service", "fam-adapter-a", "fam-adapter-b")
        } == dict.fromkeys(("fam-service", "fam-adapter-a", "fam-adapter-b"), "0.2.0")
        assert pending["fam-unrelated"] == "1.0"
        # 同一轮补装兄弟专项：已被一起升到下限以上，等同一次重启即可，不能报错。
        assert await manager.install(
            _upgrade_request("fam-adapter-b"),
            minimum_version=Version("0.2.0"),
            during_startup=True,
        ) == {"restart_required": True}
        with pytest.raises(PluginPrecheckError, match="等待重启"):
            await manager.install(
                _upgrade_request("fam-adapter-b"),
                minimum_version=Version("0.3.0"),
                during_startup=True,
            )
    finally:
        await manager.shutdown()
        for record in registry.values():
            loader.clear(record)
        for name in FAMILY_MODULES:
            sys.modules.pop(name, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["hot", "restart"])
async def test_install_keeps_host_library_for_builtin_managed(
    isolated_app_paths, monkeypatch, tmp_path, mode
):
    """宿主托管要用的库在热发布和重启换入插件环境时均须保留。"""
    registry, site = await _plugin_family(
        isolated_app_paths, monkeypatch, tmp_path, stuck=False
    )
    wheels = tmp_path / "wheels"
    library = wheel(
        wheels,
        name="auto-mas-maafw-interface",
        version="0.2.0",
        module="maafw_interface_probe",
    )
    with ZipFile(library) as archive:
        archive.extractall(site)
    wheel(
        wheels,
        name="fam-newcomer",
        version="1.0",
        module="fam_newcomer",
        plugin_id="fam_newcomer",
        content=FAMILY_PLUGIN,
        requires=["auto-mas-core>=5,<6"],
    )
    _add_builtin_library_requirement(isolated_app_paths, monkeypatch)
    manager = _PluginManager()
    try:
        if mode == "hot":
            await manager.install(_upgrade_request("fam-newcomer"), during_startup=True)
            assert _installed_versions(site)["fam-newcomer"] == "1.0"
        else:
            await manager.load(registry.by_name("fam_service"))
            assert await manager.install(
                _upgrade_request("fam-adapter-a"),
                minimum_version=Version("0.2.0"),
                during_startup=True,
            ) == {"restart_required": True}
            assert (
                _installed_versions(site.with_suffix(".pending"))["fam-adapter-a"]
                == "0.2.0"
            )
            await manager.shutdown()
            assert await environment.apply_pending()
        assert _installed_versions(site)["auto-mas-maafw-interface"] == "0.2.0"
    finally:
        await manager.shutdown()
        for record in registry.values():
            loader.clear(record)
        for name in (*FAMILY_MODULES, "fam_newcomer"):
            sys.modules.pop(name, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("fallback", ["pinned", "upgrade"])
async def test_startup_fallback_keeps_installed_host_library(
    isolated_app_paths, monkeypatch, tmp_path, fallback
):
    """启动前带库求解失败、走兜底重建插件环境时，已装的宿主库不能被移走。

    pinned：库要的新版本索引里此刻拿不到，退回钉住已装插件的求解；
    upgrade：已装插件的现版本索引里没有了，退回联合升级。"""
    registry, site = await _plugin_family(
        isolated_app_paths, monkeypatch, tmp_path, stuck=False
    )
    wheels = tmp_path / "wheels"
    installed = "0.1.0" if fallback == "pinned" else "0.2.0"
    library = wheel(
        wheels,
        name="auto-mas-maafw-interface",
        version=installed,
        module="maafw_interface_probe",
    )
    with ZipFile(library) as archive:
        archive.extractall(site)
    if fallback == "upgrade":
        (wheels / "fam_unrelated-1.0-py3-none-any.whl").unlink()
    importlib.invalidate_caches()
    try:
        await ops.prepare_environment(libraries=["auto-mas-maafw-interface>=0.2.0"])
        versions = _installed_versions(site)
    finally:
        for name in FAMILY_MODULES:
            sys.modules.pop(name, None)
    assert versions["auto-mas-maafw-interface"] == installed
    assert versions["fam-unrelated"] == ("1.0" if fallback == "pinned" else "2.0")
    assert registry.by_name("fam_service") is not None


LIBRARY = "auto-mas-maafw-interface>=0.2.0"


def _add_builtin_library_requirement(config, monkeypatch):
    """模拟一个仍由宿主提供的托管需要额外库。"""
    monkeypatch.setitem(plugin_upgrade._HOST_LIBRARIES, "GeneralConfig", LIBRARY)
    config_path = config.config_path
    config_path.mkdir(parents=True, exist_ok=True)
    (config_path / "scripts.yaml").write_text(
        "order:\n- uid: 6f1c1d56-6a3e-4c53-9d1e-1e0f4f7f1a01\n  type: GeneralConfig\n",
        encoding="utf-8",
    )


async def _pending_without_library(config, monkeypatch, tmp_path, *, available):
    """候选环境已经建好，稍后启动时才提出宿主库需求。
    ``available`` 时索引里有该库和它的依赖。"""
    registry, site = await _plugin_family(config, monkeypatch, tmp_path, stuck=False)
    wheels = tmp_path / "wheels"
    if available:
        wheel(
            wheels,
            name="auto-mas-maafw-interface",
            version="0.2.0",
            module="maafw_interface_probe",
            requires=["fam-interface-dep>=1"],
        )
        wheel(wheels, name="fam-interface-dep", version="1.0", module="fam_dep_probe")
    manager = _PluginManager()
    try:
        await manager.load(registry.by_name("fam_service"))
        assert await manager.install(
            _upgrade_request("fam-adapter-a"),
            minimum_version=Version("0.2.0"),
            during_startup=True,
        ) == {"restart_required": True}
    finally:
        await manager.shutdown()
        for record in registry.values():
            loader.clear(record)
        for name in FAMILY_MODULES:
            sys.modules.pop(name, None)
    pending = _installed_versions(site.with_suffix(".pending"))
    assert "auto-mas-maafw-interface" not in pending
    return site, pending


@pytest.mark.asyncio
async def test_first_restart_adds_host_library_missing_from_pending(
    isolated_app_paths, monkeypatch, tmp_path
):
    """候选建好后才提出宿主库需求，换入候选时补装库并保留原有版本与回滚环境。"""
    monkeypatch.setattr(ops, "library_failure", None)
    site, pending = await _pending_without_library(
        isolated_app_paths, monkeypatch, tmp_path, available=True
    )
    await ops.prepare_environment(libraries=[LIBRARY])
    versions = _installed_versions(site)
    assert {name: versions[name] for name in pending} == pending
    assert versions["auto-mas-maafw-interface"] == "0.2.0"
    assert versions["fam-interface-dep"] == "1.0"
    assert set(versions) == {*pending, "auto-mas-maafw-interface", "fam-interface-dep"}
    previous = site.with_suffix(".previous")
    assert _installed_versions(previous)["fam-adapter-a"] == "0.1.0"
    assert not site.with_suffix(".pending").exists()
    assert environment.read_installation().progress.state == "applying"
    assert ops.library_failure is None
    # 这次启动没确认成功（例如加载中途退出）：下次启动照常整目录回滚到旧环境。
    assert not await environment.apply_pending()
    restored = _installed_versions(site)
    assert restored["fam-adapter-a"] == "0.1.0"
    assert "auto-mas-maafw-interface" not in restored
    assert environment.read_installation().progress.state == "failed"


@pytest.mark.asyncio
@pytest.mark.parametrize("cause", ["unsolvable", "offline"])
async def test_first_restart_without_library_still_starts_and_explains(
    isolated_app_paths, monkeypatch, tmp_path, cause
):
    """补不上解析库时照常换入启动；原因与恢复办法记在 ops.library_failure 里。"""

    monkeypatch.setattr(ops, "library_failure", None)
    site, pending = await _pending_without_library(
        isolated_app_paths, monkeypatch, tmp_path, available=False
    )
    if cause == "offline":

        async def offline(**kwargs):
            raise PluginPrecheckError("兼容性检查未完成，请检查网络或稍后重试")

        monkeypatch.setattr(precheck, "resolve_environment", offline)
    await ops.prepare_environment(libraries=[LIBRARY])
    assert _installed_versions(site) == pending
    assert site.with_suffix(".previous").is_dir()
    assert environment.read_installation().progress.state == "applying"
    reason, remedy = ops.library_failure
    if cause == "offline":
        assert "网络不通或镜像没有响应" in reason
        assert "自动安装" in remedy
    else:
        assert "依赖解不开，涉及 auto-mas-maafw-interface" in reason
        assert "重启 AUTO-MAS 会再尝试安装" in remedy
    assert str(tmp_path) not in reason + remedy


@pytest.mark.asyncio
async def test_first_restart_skips_solving_when_pending_has_library(
    isolated_app_paths, monkeypatch, tmp_path
):
    """候选里本来就有解析库：换入时不求解、不联网。"""
    registry, site = await _plugin_family(
        isolated_app_paths, monkeypatch, tmp_path, stuck=False
    )
    library = wheel(
        tmp_path / "wheels",
        name="auto-mas-maafw-interface",
        version="0.2.0",
        module="maafw_interface_probe",
    )
    with ZipFile(library) as archive:
        archive.extractall(site)
    _add_builtin_library_requirement(isolated_app_paths, monkeypatch)
    manager = _PluginManager()
    try:
        await manager.load(registry.by_name("fam_service"))
        assert await manager.install(
            _upgrade_request("fam-adapter-a"),
            minimum_version=Version("0.2.0"),
            during_startup=True,
        ) == {"restart_required": True}
    finally:
        await manager.shutdown()
        for record in registry.values():
            loader.clear(record)
        for name in FAMILY_MODULES:
            sys.modules.pop(name, None)

    async def forbidden(**kwargs):
        raise AssertionError("候选里已有解析库，不该求解")

    monkeypatch.setattr(precheck, "resolve_environment", forbidden)
    await ops.prepare_environment(libraries=[LIBRARY])
    versions = _installed_versions(site)
    assert versions["auto-mas-maafw-interface"] == "0.2.0"
    assert versions["fam-adapter-a"] == "0.2.0"


@pytest.mark.asyncio
@pytest.mark.usefixtures("user_plugin_environment")
@pytest.mark.parametrize("upgrading", ["fam-special", "fam-runner", "fam-agent-env"])
async def test_market_update_lifts_mutually_capped_family_together(
    isolated_app_paths, monkeypatch, tmp_path, upgrading
):
    """已装 0.2 一族彼此写 <0.3：市场里把其中一个更新到 0.3.0，别的被钉在 ==0.2.0 时
    无解，要放开它们一起升到 0.3.0；升依赖方、升被依赖的服务插件（依赖它的专项还钉着
    旧范围）都一样。"""
    from email.parser import Parser

    from app.plugin.runtime import discover, market_index

    config = isolated_app_paths
    source = tmp_path / "source"
    (source / "plugins").mkdir(parents=True)
    (source / "pyproject.toml").write_text(
        '[project]\nname="auto-mas"\nversion="5.9.0b1"\ndependencies=[]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "source_path", source)
    registry = PluginRegistryCollection.build([PluginRecord])
    await registry.activate()
    monkeypatch.setattr(config, "plugin_registry", registry)
    site = ops.site_dir(activate=False)
    monkeypatch.syspath_prepend(str(site))
    wheels = tmp_path / "wheels"
    wheels.mkdir()

    def plugin(name, version, *requires):
        module = name.replace("-", "_")
        return wheel(
            wheels,
            name=name,
            version=version,
            module=module,
            plugin_id=module,
            content=FAMILY_PLUGIN,
            requires=["auto-mas-core>=5,<6", *requires],
        )

    # 0.2 一族彼此写 <0.3；专项挂在 runner 上，runner 挂在 agent-env 上。
    for path in (
        plugin("fam-agent-env", "0.2.0", "fam-runner>=0.2.0,<0.3"),
        plugin("fam-runner", "0.2.0", "fam-agent-env>=0.2.0,<0.3"),
        plugin("fam-special", "0.2.0", "fam-runner>=0.2.0,<0.3"),
    ):
        with ZipFile(path) as archive:
            archive.extractall(site)
    released = {
        "fam-agent-env": plugin("fam-agent-env", "0.3.0"),
        "fam-runner": plugin("fam-runner", "0.3.0", "fam-agent-env>=0.3.0,<0.4"),
        "fam-special": plugin("fam-special", "0.3.0", "fam-runner>=0.3.0,<0.4"),
    }
    candidate = released[upgrading]
    importlib.invalidate_caches()
    await discover.refresh()
    monkeypatch.setattr(precheck, "candidates", lambda: ["https://offline.test/simple"])
    execute = precheck.ProcessRunner.run_process

    async def offline(*args, **kwargs):
        """只把包索引换成本地 wheel 目录，求解与安装都是真 uv。"""
        args = list(args)
        if "--index-url" in args:
            index = args.index("--index-url")
            args[index : index + 2] = ["--no-index", "--find-links", str(wheels)]
        return await execute(*args, **kwargs)

    monkeypatch.setattr(precheck.ProcessRunner, "run_process", offline)
    with ZipFile(candidate) as archive:
        declaration = Parser().parsestr(
            archive.read(
                next(
                    path
                    for path in archive.namelist()
                    if path.endswith(".dist-info/METADATA")
                )
            ).decode()
        )

    async def fetch_metadata(*args, **kwargs):
        """以真实 wheel 声明替代远端索引，保留安装入口的身份校验。"""
        return declaration

    monkeypatch.setattr(market_index, "fetch_metadata", fetch_metadata)
    manager = _PluginManager()
    modules = ("fam_runner", "fam_agent_env", "fam_special")
    try:
        result = await manager.install(
            PluginMeta.build(
                info={
                    "package_name": upgrading,
                    "plugin_name": upgrading.replace("-", "_"),
                    "version": "0.3.0",
                }
            )
        )
        versions = _installed_versions(site.with_suffix(".pending"))
        live_versions = _installed_versions(site)
        assert {name: live_versions[name] for name in released} == dict.fromkeys(
            released, "0.2.0"
        )
    finally:
        await manager.shutdown()
        for record in registry.values():
            loader.clear(record)
        for name in modules:
            sys.modules.pop(name, None)
    assert result == {"restart_required": True}
    assert {name: versions[name] for name in released} == dict.fromkeys(
        released, "0.3.0"
    )


@pytest.mark.asyncio
async def test_minimum_missing_from_index_names_minimum_and_current(
    isolated_app_paths, monkeypatch, tmp_path
):
    """存量配置要的下限在索引里还没有（镜像没同步）：原因说出要的下限、现装版本、
    索引里没有，不说成插件之间依赖冲突；已装环境不动。"""
    registry, site = await _plugin_family(
        isolated_app_paths, monkeypatch, tmp_path, stuck=False
    )
    before = _installed_versions(site)
    manager = _PluginManager()
    try:
        with pytest.raises(PluginError) as caught:
            await manager.install(
                _upgrade_request("fam-adapter-a"),
                minimum_version=Version("0.3.0"),
                during_startup=True,
            )
    finally:
        await manager.shutdown()
        for name in FAMILY_MODULES:
            sys.modules.pop(name, None)
    message = caught.value.message
    assert "索引里没有" in message
    assert "fam-adapter-a>=0.3.0" in message
    assert "0.1.0" in message
    assert "无法共同满足" not in message
    assert _installed_versions(site) == before
    assert not site.with_suffix(".pending").exists()


@pytest.mark.asyncio
async def test_family_still_unsolvable_after_release_changes_nothing(
    isolated_app_paths, monkeypatch, tmp_path
):
    """放开同族后仍无解（有个同族专项没出新版本）：报依赖冲突，已装环境与登记都不动。"""
    registry, site = await _plugin_family(
        isolated_app_paths, monkeypatch, tmp_path, stuck=True
    )
    before = _installed_versions(site)
    manager = _PluginManager()
    try:
        with pytest.raises(PluginError) as caught:
            await manager.install(
                _upgrade_request("fam-adapter-a"),
                minimum_version=Version("0.2.0"),
                during_startup=True,
            )
    finally:
        await manager.shutdown()
        for name in FAMILY_MODULES:
            sys.modules.pop(name, None)
    assert "网络" not in caught.value.message
    # 新版本索引里有，是同族里有一个没出新版本：不能说成索引里没有。
    assert "索引里没有" not in caught.value.message
    assert _installed_versions(site) == before
    assert not site.with_suffix(".pending").exists()
    assert environment.read_installation() is None
    assert registry.by_name("fam_service").info.version == "0.1.0"
