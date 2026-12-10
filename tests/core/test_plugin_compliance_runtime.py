"""Stage 2 子进程隔离动态边界契约检查测试（BASE-R* / GAME-R* / UI-R01 + 实锤回归 #8/#9/#10）。"""

from __future__ import annotations

import json
import sys
import zipfile
from hashlib import sha256
from importlib.metadata import PathDistribution
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

from app.plugin.calls import CallGate
from app.plugin.compliance import inspect_staged_distribution, run_compliance_check
from app.plugin.frontend import MountedFrontend
from tests.wheel_support import write_record


@pytest.fixture(autouse=True)
def isolated_installed_plugins():
    """合规运行期用例只发现其临时发行包，避免加载并卸载 .test-plugins 污染后续专项测试。"""
    test_plugins = Path(__file__).resolve().parents[2] / ".test-plugins"
    with pytest.MonkeyPatch.context() as isolated:
        isolated.setattr(
            sys, "path", [item for item in sys.path if item != str(test_plugins)]
        )
        yield


def _make_plugin(
    root: Path,
    *,
    plugin_id: str,
    pkg_name: str,
    init_code: str = (
        "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
        "__all__ = ['PLUGIN', 'PLUGIN_API_VERSION']\n"
        "class Demo(BasePlugin):\n"
        "    pass\n"
        "PLUGIN = Demo\n"
    ),
    ui_files: dict[str, str] | None = None,
) -> Path:
    proj = root / pkg_name
    src = proj / "src" / pkg_name
    src.mkdir(parents=True, exist_ok=True)
    (proj / "pyproject.toml").write_text(
        "[build-system]\n"
        'requires = ["setuptools>=61"]\n'
        'build-backend = "setuptools.build_meta"\n\n'
        "[project]\n"
        f'name = "automas-{pkg_name}"\n'
        'version = "0.1.0"\n'
        f'keywords = ["auto-mas-plugin", "auto-mas-id:{plugin_id}"]\n'
        'dependencies = ["auto-mas-core>=0.1.0"]\n',
        encoding="utf-8",
    )
    (proj / "README.md").write_text(
        '<!-- auto-mas:i18n {"display_name_i18n":{"zh-CN":"R"},"description_i18n":{"zh-CN":"D"},"tags_i18n":{"zh-CN":["T"]}} -->\n',
        encoding="utf-8",
    )
    (src / "__init__.py").write_text(init_code, encoding="utf-8")
    for rel, content in (ui_files or {}).items():
        target = src / "ui" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return proj


def _pack_wheel(
    project_dir: Path,
    out_wheel: Path,
    *,
    pkg_name: str,
    plugin_id: str,
    version: str = "0.1.0",
    requires: tuple[str, ...] = ("auto-mas-core>=0.1.0",),
) -> Path:
    """将合规源码打包为真实标准 .whl 归档（含 dist-info METADATA 与 ui 资源）。"""
    src = project_dir / "src"
    info = f"automas_{pkg_name}-{version}.dist-info"
    with zipfile.ZipFile(out_wheel, "w") as zf:
        zf.writestr(
            f"{info}/METADATA",
            "Metadata-Version: 2.1\n"
            f"Name: automas-{pkg_name}\n"
            f"Version: {version}\n"
            f"Keywords: auto-mas-plugin,auto-mas-id:{plugin_id}\n"
            "Requires-Python: >=3.12\n"
            + "".join(f"Requires-Dist: {item}\n" for item in requires)
            + "\n"
            '<!-- auto-mas:i18n {"display_name_i18n":{"zh-CN":"W"},"description_i18n":{"zh-CN":"D"},"tags_i18n":{"zh-CN":["T"]}} -->\n',
        )
        zf.writestr(
            f"{info}/WHEEL",
            "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        for file in sorted(src.rglob("*")):
            if file.is_file() and "__pycache__" not in file.parts:
                zf.writestr(file.relative_to(src).as_posix(), file.read_bytes())
        write_record(zf, info)
    return out_wheel


def _write_preload_wheel(
    tmp_path: Path,
    name: str,
    *,
    forbidden_import: bool = False,
    requires=(),
    version: str = "0.1.0",
) -> Path:
    project = _make_plugin(tmp_path, plugin_id=name, pkg_name=name)
    boundary = project / "src" / name / "assets.data" / "boundary.py"
    if forbidden_import:
        boundary.parent.mkdir(exist_ok=True)
        boundary.write_text("from app.core import Config\n")
    else:
        boundary.unlink(missing_ok=True)
    return _pack_wheel(
        project,
        tmp_path / f"automas_{name}-{version}-py3-none-any.whl",
        pkg_name=name,
        plugin_id=name,
        version=version,
        requires=("auto-mas-core>=5.9.0b1,<6", *requires),
    )


def _extract_preload_wheels(site: Path, *wheels: Path) -> None:
    for wheel in wheels:
        with zipfile.ZipFile(wheel) as archive:
            archive.extractall(site)


def _write_preload_library(site: Path) -> None:
    for module, headers, code in (
        (
            "preload_bridge",
            "Provides-Extra: shared\n"
            "Requires-Dist: preload-library; extra == 'shared'\n",
            "",
        ),
        (
            "preload_library",
            "Keywords: auto-mas-library\n",
            "from app.core import Config\n",
        ),
    ):
        package = site / module
        package.mkdir()
        (package / "__init__.py").write_text(code, encoding="utf-8")
        info = site / f"{module}-0.1.0.dist-info"
        info.mkdir()
        (info / "METADATA").write_text(
            "Metadata-Version: 2.1\n"
            f"Name: {module.replace('_', '-')}\n"
            f"Version: 0.1.0\n{headers}\n",
            encoding="utf-8",
        )
        (info / "RECORD").write_text(
            f"{module}/__init__.py,,\n{info.name}/METADATA,,\n{info.name}/RECORD,,\n",
            encoding="utf-8",
        )


@pytest.fixture
def preload_environment(isolated_app_paths, monkeypatch):
    from app.models.config import PluginRecord, PluginRegistryCollection
    from app.plugin.uv import ops, precheck

    registry = PluginRegistryCollection.build([PluginRecord])
    monkeypatch.setattr(isolated_app_paths, "plugin_registry", registry)
    monkeypatch.setattr(isolated_app_paths, "VERSION", "v5.10.0-beta.2")
    monkeypatch.setenv("AUTO_MAS_ENV", "production")
    monkeypatch.setattr(precheck, "host_constraints", lambda: [])
    monkeypatch.setattr(precheck, "host_dependencies", lambda: [])
    monkeypatch.setattr(sys, "path", list(sys.path))
    site = ops.site_dir(activate=False)
    yield registry, site
    for name in ("preload_good", "preload_bad", "preload_bridge", "preload_library"):
        sys.modules.pop(name, None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "bad_library"),
    [
        ("shadow", False),
        ("enforce-new", False),
        ("enforce-strict", False),
        ("enforce-strict", True),
    ],
)
async def test_installed_preload_gate(
    preload_environment, monkeypatch, tmp_path: Path, mode: str, bad_library: bool
) -> None:
    from loguru import logger

    from app.core.plugin.manager import _PluginManager
    from app.plugin.errors import PluginPrecheckError
    from app.plugin.runtime import discover
    from app.plugin.types import PluginState
    from app.plugin.uv import environment, precheck

    registry, site = preload_environment
    await registry.activate()
    monkeypatch.setenv("AUTO_MAS_PLUGIN_MARKET_COMPLIANCE", mode)
    _extract_preload_wheels(
        site,
        _write_preload_wheel(tmp_path, "preload_good"),
        _write_preload_wheel(
            tmp_path,
            "preload_bad",
            forbidden_import=not bad_library,
            requires=("preload-bridge[shared]>=0.1.0",) if bad_library else (),
        ),
    )
    if bad_library:
        _write_preload_library(site)
    await discover.refresh(installed_path=site)
    for name in ("preload_good", "preload_bad"):
        record = registry.by_name(name)
        assert record is not None
        record.info.enabled = True
        await record.commit()
    targets = precheck.plugin_targets(registry.values(), installed_path=site)
    environment.write_environment_fingerprint(
        site, environment.environment_fingerprint(site, targets=targets, pins=[])
    )

    warnings: list[str] = []
    sink = logger.add(warnings.append, level="WARNING", format="{message}")
    manager = _PluginManager()
    try:
        await manager.initialize()
        assert manager.initialized
        healthy = registry.by_name("preload_good")
        blocked = registry.by_name("preload_bad")
        assert healthy is not None and healthy.info.state == PluginState.ENABLED
        assert blocked is not None and blocked.info.enabled
        assert "preload_good" in sys.modules
        if mode == "enforce-strict":
            assert "BASE-S05" in blocked.info.last_error
            if bad_library:
                assert "preload-library" in blocked.info.last_error
                assert "preload_library" not in sys.modules
            assert blocked.info.state != PluginState.ENABLED
            for operation in (manager.load, manager.reload):
                with pytest.raises(PluginPrecheckError, match="BASE-S05"):
                    await operation(blocked)
                assert "preload_bad" not in sys.modules
            assert healthy.info.state == PluginState.ENABLED
        else:
            assert blocked.info.state == PluginState.ENABLED
            assert "preload_bad" in sys.modules
            assert any(
                "preload_bad" in msg and "BASE-S05" in msg for msg in warnings
            ) == (mode == "shadow")
    finally:
        logger.remove(sink)
        await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "violation", ["unrelated-plugin", "unrelated-library", "required-library"]
)
async def test_strict_install_scopes_unchanged_packages_to_requested_dependencies(
    preload_environment, monkeypatch, tmp_path: Path, violation: str
) -> None:
    from app.core.plugin.manager import _PluginManager
    from app.plugin.errors import PluginPrecheckError
    from app.plugin.runtime import discover, loader
    from app.plugin.uv import environment, ops, precheck

    registry, site = preload_environment
    await registry.activate()
    monkeypatch.setenv("AUTO_MAS_PLUGIN_MARKET_COMPLIANCE", "enforce-strict")
    shared = ("preload-bridge[shared]>=0.1.0",)
    legacy = _write_preload_wheel(
        tmp_path,
        "preload_bad",
        forbidden_import=violation == "unrelated-plugin",
        requires=shared if violation != "unrelated-plugin" else (),
    )
    new = _write_preload_wheel(
        tmp_path,
        "preload_good",
        requires=shared if violation == "required-library" else (),
    )
    _extract_preload_wheels(site, legacy)
    if violation != "unrelated-plugin":
        _write_preload_library(site)
    ops.site_dir()
    await discover.refresh(installed_path=site)
    original = {
        path.relative_to(site): path.read_bytes()
        for path in site.rglob("*")
        if path.is_file()
    }

    async def resolve(*, destination, **_kwargs):
        _extract_preload_wheels(destination, legacy, new)
        if violation != "unrelated-plugin":
            _write_preload_library(destination)
        return precheck.CoreCompat(ok=True)

    monkeypatch.setattr(precheck, "resolve_environment", resolve)
    if violation == "required-library":
        with pytest.raises(PluginPrecheckError, match="BASE-S05") as exc:
            await ops.install(
                "automas-preload-good==0.1.0",
                plugin_name="preload_good",
                compliance_mode="enforce-strict",
            )
        assert exc.value.payload["blockedPackages"] == ["preload-library"]
        assert {
            path.relative_to(site): path.read_bytes()
            for path in site.rglob("*")
            if path.is_file()
        } == original
    else:
        await ops.install(
            "automas-preload-good==0.1.0",
            plugin_name="preload_good",
            compliance_mode="enforce-strict",
        )
        assert {"automas-preload-bad", "automas-preload-good"} <= set(
            environment.distributions(site)
        )
        await discover.refresh(installed_path=site)
        legacy_record = registry.by_name("preload_bad")
        healthy_record = registry.by_name("preload_good")
        assert legacy_record is not None and healthy_record is not None
        manager = _PluginManager()
        try:
            with pytest.raises(PluginPrecheckError, match="BASE-S05"):
                await manager.load(legacy_record)
            assert "preload_bad" not in sys.modules
            await manager.load(healthy_record)
            assert healthy_record._plugin_cls is not None
        finally:
            loader.clear(healthy_record)


@pytest.mark.asyncio
@pytest.mark.parametrize("repaired", [False, True], ids=["invalid", "repaired"])
async def test_strict_install_checks_explicit_same_version_replacement(
    preload_environment, monkeypatch, tmp_path: Path, repaired: bool
) -> None:
    from app.plugin.errors import PluginPrecheckError
    from app.plugin.runtime import discover
    from app.plugin.uv import ops, precheck

    registry, site = preload_environment
    await registry.activate()
    legacy = _write_preload_wheel(tmp_path, "preload_bad", forbidden_import=True)
    _extract_preload_wheels(site, legacy)
    ops.site_dir()
    await discover.refresh(installed_path=site)
    candidate = _write_preload_wheel(
        tmp_path, "preload_bad", forbidden_import=not repaired
    )

    async def resolve(*, destination, **_kwargs):
        _extract_preload_wheels(destination, candidate)
        return precheck.CoreCompat(ok=True)

    monkeypatch.setattr(precheck, "resolve_environment", resolve)
    if repaired:
        await ops.install(
            "automas-preload-bad==0.1.0",
            plugin_name="preload_bad",
            compliance_mode="enforce-strict",
        )
    else:
        with pytest.raises(PluginPrecheckError, match="BASE-S05"):
            await ops.install(
                "automas-preload-bad==0.1.0",
                plugin_name="preload_bad",
                compliance_mode="enforce-strict",
            )
    installed = site / "preload_bad" / "assets.data" / "boundary.py"
    assert installed.exists() is not repaired


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_library", [False, True], ids=["plugin", "library"])
async def test_strict_startup_minimum_upgrade_isolates_unchanged_violations(
    preload_environment, monkeypatch, tmp_path: Path, bad_library: bool
) -> None:
    from app.plugin.runtime import discover
    from app.plugin.uv import environment, ops, precheck

    registry, site = preload_environment
    await registry.activate()
    legacy = _write_preload_wheel(
        tmp_path,
        "preload_bad",
        forbidden_import=not bad_library,
        requires=("preload-bridge[shared]>=0.1.0",) if bad_library else (),
    )
    _extract_preload_wheels(
        site, legacy, _write_preload_wheel(tmp_path, "preload_good")
    )
    if bad_library:
        _write_preload_library(site)
    healthy_update = _write_preload_wheel(tmp_path, "preload_good", version="0.2.0")
    await discover.refresh(installed_path=site)
    targets = precheck.plugin_targets(registry.values(), installed_path=site)
    environment.write_environment_fingerprint(
        site, environment.environment_fingerprint(site, targets=targets, pins=[])
    )

    async def resolve(*, targets, destination, **_kwargs):
        names = {canonicalize_name(Requirement(target).name) for target in targets}
        if "automas-preload-good" in names:
            _extract_preload_wheels(destination, healthy_update)
        if "automas-preload-bad" in names:
            _extract_preload_wheels(destination, legacy)
            if bad_library:
                _write_preload_library(destination)
        return precheck.CoreCompat(ok=True)

    monkeypatch.setattr(precheck, "resolve_environment", resolve)
    await ops.prepare_environment(
        minimums={"preload_good": Version("0.2.0")}, compliance_mode="enforce-strict"
    )
    assert {
        name: dist.version for name, dist in environment.distributions(site).items()
    } == {"automas-preload-good": "0.2.0"}
    assert environment.read_quarantine(site) == {"automas-preload-bad"}


def test_runtime_compliant_base_and_game_plugins_pass_in_subprocess(
    tmp_path: Path,
) -> None:
    """合规基础插件与游戏适配插件在独立子进程中通过 Stage 1 + Stage 2，且如实输出 rule_coverage。"""
    base_proj = _make_plugin(
        tmp_path,
        plugin_id="rt_base_ok",
        pkg_name="rt_base_ok",
        init_code=(
            "from fastapi import APIRouter\n"
            "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION, PluginConfig, plugin_route\n\n"
            "class MyCfg(PluginConfig):\n"
            "    pass\n\n"
            "router = APIRouter(prefix='/api/plugin/rt_base_ok')\n"
            "@router.get('/ping')\n"
            "def ping():\n"
            "    return {'ok': True}\n\n"
            "class OkBase(BasePlugin):\n"
            "    wants = ('optional.missing.svc',)\n"
            "    provides_services = {'rt_base_ok.echo': 'echo'}\n"
            "    config_class = MyCfg\n"
            "    api_router = router\n\n"
            "    async def on_enable(self) -> None:\n"
            "        self._opt = self.services.get('optional.missing.svc')\n"
            "        await self.ws_relay.send_completed('Ready')\n\n"
            "    def echo(self, msg: str) -> str:\n"
            "        return msg\n\n"
            "    @plugin_route('/hello')\n"
            "    async def hello(self) -> dict[str, str]:\n"
            "        return {'msg': 'hi'}\n\n"
            "PLUGIN = OkBase\n"
        ),
        ui_files={
            "manifest.json": json.dumps(
                {
                    "manifestVersion": 1,
                    "pages": {
                        "settings": {
                            "web": {
                                "entry": "main.js",
                                "panelApi": 2,
                                "styles": ["main.css"],
                            }
                        }
                    },
                    "bindings": [{"surface": "settings", "page": "settings"}],
                }
            ),
            "main.js": (
                "(function () {\n"
                "  const { vue } = globalThis.__AUTO_MAS_HOST__;\n"
                "  globalThis.__AUTO_MAS_PLUGIN_MODULE__ = { render: () => vue.h('div') };\n"
                "})();\n"
            ),
            "main.css": '.mas-plugin-root[data-plugin-id="rt_base_ok"] .box { gap: 8px; }\n',
        },
    )

    game_proj = _make_plugin(
        tmp_path,
        plugin_id="rt_game_ok",
        pkg_name="rt_game_ok",
        init_code=(
            "from uuid import UUID\n"
            "from auto_mas_core import (\n"
            "    GameAdapterPlugin, GameControl, GameDeviceEntry, GameEntry,\n"
            "    GameTypeDecl, LockTicket, PLUGIN_API_VERSION,\n"
            ")\n\n"
            "class DemoDevice(GameDeviceEntry):\n"
            "    pass\n\n"
            "class DemoGame(GameEntry):\n"
            "    pass\n\n"
            "class DemoControl(GameControl[DemoGame, DemoDevice]):\n"
            "    async def refresh(self) -> None: pass\n"
            "    async def open(self, uid: UUID, *, ticket: LockTicket) -> None:\n"
            "        self.check_subscription(uid, ticket)\n"
            "    async def close(self, uid: UUID, *, ticket: LockTicket) -> None:\n"
            "        self.check_subscription(uid, ticket)\n"
            "    async def show(self, uid: UUID, *, ticket: LockTicket) -> None:\n"
            "        self.check_subscription(uid, ticket)\n"
            "    async def hide(self, uid: UUID, *, ticket: LockTicket) -> None:\n"
            "        self.check_subscription(uid, ticket)\n"
            "    async def minimize(self, uid: UUID, *, ticket: LockTicket) -> None:\n"
            "        self.check_subscription(uid, ticket)\n"
            "    async def maximize(self, uid: UUID, *, ticket: LockTicket) -> None:\n"
            "        self.check_subscription(uid, ticket)\n\n"
            "async def search_demo():\n"
            "    return []\n\n"
            "class OkGamePlugin(GameAdapterPlugin):\n"
            "    game_type_key = 'demo_game_ok'\n"
            "    decl = GameTypeDecl(\n"
            "        game_class=DemoGame,\n"
            "        device_class=DemoDevice,\n"
            "        control_class=DemoControl,\n"
            "        search=search_demo,\n"
            "    )\n\n"
            "    async def on_enable(self):\n"
            "        tuple(self.instances())\n"
            "        self.lifecycle_context\n\n"
            "PLUGIN = OkGamePlugin\n"
        ),
    )

    from tests.wheel_support import library_wheel

    library = library_wheel(tmp_path)
    report = run_compliance_check(
        [base_proj, game_proj, library],
        run_runtime=True,
        candidate_origin="official",
        enforcement="enforce-strict",
    )
    assert report.findings == [], [str(f) for f in report.findings]
    assert report.stage_status == {"static": "PASS", "runtime": "PASS"}
    assert report.rule_coverage["GAME-R05"] == "PASS"
    assert report.rule_coverage["UI-R01"] == "PASS"
    assert all(report.rule_coverage[f"UI-S{i:02}"] == "PASS" for i in range(1, 5))
    assert report.artifact_coverage[library.as_posix()]["BASE-R01"] == "NOT_APPLICABLE"
    assert (
        report.artifact_coverage[base_proj.as_posix()]["GAME-S01"] == "NOT_APPLICABLE"
    )
    assert not report.runtime_skips

    manifest = base_proj / "src/rt_base_ok/ui/manifest.json"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    del data["pages"]["settings"]["web"]["styles"]
    manifest.write_text(json.dumps(data), encoding="utf-8")
    cssless = run_compliance_check([base_proj, library])
    assert cssless.rule_coverage["UI-S03"] == "NOT_APPLICABLE"
    assert cssless.rule_coverage["UI-S02"] == "PASS"
    # 未测厂商/真机的规则必须如实标 NOT_VERIFIED，绝不冒充 PASS（回归 #9）
    assert report.rule_coverage["GAME-R08"] == "NOT_VERIFIED"
    assert report.blocked is False


def test_regression_10_legitimate_plan_panel_wheel_mount_and_disable_invalidation(
    tmp_path: Path,
) -> None:
    """回归 #10：真实 wheel 中的合法 plan 面板携带真实 script_key/plan_type 必须通过 UI-R01，且停用后失效。"""
    proj = _make_plugin(
        tmp_path,
        plugin_id="plan_ui_ok",
        pkg_name="plan_ui_ok",
        init_code=(
            "from auto_mas_core import (\n"
            "    PLUGIN_API_VERSION, PlanEntry, ScriptAdapterPlugin, ScriptEntry,\n"
            "    ScriptTypeDecl, UserEntry, UserExpander, collection,\n"
            ")\n\n"
            "class DemoPlan(PlanEntry):\n"
            "    pass\n\n"
            "class DemoUser(UserEntry):\n"
            "    pass\n\n"
            "class DemoScript(ScriptEntry):\n"
            "    users: dict = collection(DemoUser)\n\n"
            "class DemoExpander(UserExpander):\n"
            "    def build_worker(self, user, config):\n"
            "        raise NotImplementedError\n\n"
            "class DemoPlanPlugin(ScriptAdapterPlugin):\n"
            "    script_type_key = 'demo_plan_script'\n"
            "    decl = ScriptTypeDecl(\n"
            "        script_type=DemoScript,\n"
            "        user_type=DemoUser,\n"
            "        plan_type=DemoPlan,\n"
            "        expander_class=DemoExpander,\n"
            "    )\n\n"
            "PLUGIN = DemoPlanPlugin\n"
        ),
        ui_files={
            "manifest.json": json.dumps(
                {
                    "manifestVersion": 1,
                    "pages": {
                        "plan": {
                            "web": {
                                "entry": "plan.js",
                                "panelApi": 2,
                                "styles": ["plan.css"],
                            }
                        }
                    },
                    "bindings": [
                        {"surface": "plan", "planType": "DemoPlan", "page": "plan"}
                    ],
                }
            ),
            "plan.js": (
                "(function () {\n"
                "  const { vue } = globalThis.__AUTO_MAS_HOST__;\n"
                "  globalThis.__AUTO_MAS_PLUGIN_MODULE__ = { render: () => vue.h('section', 'plan') };\n"
                "})();\n"
            ),
            "plan.css": '.mas-plugin-root[data-plugin-id="plan_ui_ok"] .row { display: flex; }\n',
        },
    )
    whl = _pack_wheel(
        proj,
        tmp_path / "automas_plan_ui_ok-0.1.0-py3-none-any.whl",
        pkg_name="plan_ui_ok",
        plugin_id="plan_ui_ok",
    )

    report = run_compliance_check(
        [whl],
        run_runtime=True,
        candidate_origin="official",
        enforcement="enforce-strict",
    )
    assert report.findings == [], [str(f) for f in report.findings]
    assert report.stage_status == {"static": "PASS", "runtime": "PASS"}
    assert report.rule_coverage["UI-R01"] == "PASS"
    assert report.provenance[0].wheel_sha256 == sha256(whl.read_bytes()).hexdigest()

    # 进一步验证真实 wheel 解包后的挂载 → 停用卸载后旧 revision/资源不可再访问
    unpack = tmp_path / "unpacked_plan"
    with zipfile.ZipFile(whl) as zf:
        zf.extractall(unpack)
    gate = CallGate()
    mounted = MountedFrontend.load(
        unpack / "plan_ui_ok",
        name="plan_ui_ok",
        script_key="demo_plan_script",
        plan_type="DemoPlan",
        gate=gate,
    )
    assert mounted is not None and mounted.diagnostics == []
    mount_info = mounted.surface_mount(name="plan_ui_ok", page="plan")
    assert mount_info.artifacts["web"].panelApi == 2
    # 模拟停用：移除 bindings 后旧资源访问即返回 404
    mounted.bindings.clear()
    from starlette.requests import Request

    req = Request(
        {
            "type": "http",
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": f"/api/plugin/plan_ui_ok/ui/{mounted.revision}/plan.js",
            "raw_path": f"/api/plugin/plan_ui_ok/ui/{mounted.revision}/plan.js".encode(
                "ascii"
            ),
            "root_path": "",
            "query_string": b"",
            "headers": [],
        }
    )
    assert (
        mounted.asset_response(
            revision=mounted.revision,
            asset="plan.js",
            prefix="/api/plugin/plan_ui_ok",
            request=req,
        ).status_code
        == 404
    )


def test_regression_8_static_error_blocks_runtime_and_community_gate(
    tmp_path: Path,
) -> None:
    """回归 #8：静态 ERROR 阻断进入动态阶段（禁止 static=FAIL / runtime=PASS）；社区候选默认不跑动态。"""
    static_err_proj = _make_plugin(
        tmp_path,
        plugin_id="static_err",
        pkg_name="static_err",
        init_code=(
            "from typing import TYPE_CHECKING\n"
            "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
            "if TYPE_CHECKING:\n"
            "    from auto_mas_core import NonExistentTypeSymbol\n"
            "class E(BasePlugin): pass\n"
            "PLUGIN = E\n"
        ),
    )
    rep_err = run_compliance_check(
        [static_err_proj],
        run_runtime=True,
        candidate_origin="official",
        enforcement="enforce-new",
    )
    assert rep_err.stage_status == {"static": "FAIL", "runtime": "NOT_RUN"}

    ok_comm = _make_plugin(
        tmp_path,
        plugin_id="comm_ok",
        pkg_name="comm_ok",
        init_code=(
            "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
            "class C(BasePlugin): pass\n"
            "PLUGIN = C\n"
        ),
    )
    rep_comm = run_compliance_check(
        [ok_comm],
        run_runtime=True,
        candidate_origin="community",
        enforcement="enforce-new",
    )
    assert rep_comm.stage_status == {"static": "PASS", "runtime": "NOT_RUN"}
    assert rep_comm.runtime_note is not None


def test_regression_9_game_r05_catches_side_effect_before_check_subscription(
    tmp_path: Path,
) -> None:
    """回归 #9：GAME-R05 必须捕获在 check_subscription 之前触发外部副作用与漏调验票。"""
    bad_game = _make_plugin(
        tmp_path,
        plugin_id="rt_game_side_first",
        pkg_name="rt_game_side_first",
        init_code=(
            "import subprocess\n"
            "from uuid import UUID\n"
            "from auto_mas_core import (\n"
            "    GameAdapterPlugin, GameControl, GameDeviceEntry, GameEntry,\n"
            "    GameTypeDecl, LockTicket, PLUGIN_API_VERSION,\n"
            ")\n\n"
            "class BadDevice(GameDeviceEntry):\n"
            "    pass\n\n"
            "class BadGame(GameEntry):\n"
            "    pass\n\n"
            "class BadControl(GameControl[BadGame, BadDevice]):\n"
            "    async def subscribe_device(self, ticket, uid, owner):\n"
            "        raise RuntimeError('subscription probe failed')\n"
            "    async def refresh(self) -> None: pass\n"
            "    async def open(self, uid: UUID, *, ticket: LockTicket) -> None:\n"
            "        subprocess.Popen(['fake_emu.exe'])\n"
            "        self.check_subscription(uid, ticket)\n"
            "    async def close(self, uid: UUID, *, ticket: LockTicket) -> None:\n"
            "        self.check_subscription(uid, ticket)\n"
            "    async def show(self, uid: UUID, *, ticket: LockTicket) -> None:\n"
            "        self.check_subscription(uid, ticket)\n"
            "    async def hide(self, uid: UUID, *, ticket: LockTicket) -> None:\n"
            "        self.check_subscription(uid, ticket)\n"
            "    async def minimize(self, uid: UUID, *, ticket: LockTicket) -> None:\n"
            "        self.check_subscription(uid, ticket)\n"
            "    async def maximize(self, uid: UUID, *, ticket: LockTicket) -> None:\n"
            "        self.check_subscription(uid, ticket)\n\n"
            "async def search_bad():\n"
            "    return []\n\n"
            "async def bad_async_resolver(path: str):\n"
            "    return None\n\n"
            "class BadGamePlugin(GameAdapterPlugin):\n"
            "    game_type_key = 'bad_game_side_first'\n"
            "    decl = GameTypeDecl(\n"
            "        game_class=BadGame,\n"
            "        device_class=BadDevice,\n"
            "        control_class=BadControl,\n"
            "        search=search_bad,\n"
            "        resolve_installation=bad_async_resolver,\n"
            "    )\n"
            "    async def teardown_blockers(self):\n"
            "        return 'not-a-list'\n\n"
            "PLUGIN = BadGamePlugin\n"
        ),
    )

    report = run_compliance_check(
        [bad_game],
        run_runtime=True,
        candidate_origin="official",
        enforcement="enforce-new",
    )
    assert report.blocked is True
    pairs = {(f.rule, f.category) for f in report.findings}
    assert ("BASE-R04", "LIFECYCLE_OUTPUT_VIOLATION") in pairs
    assert ("GAME-R01", "GAME_SIGNATURE") in pairs
    assert ("GAME-R05", "DEVICE_AUTH_ORDER") in pairs
    assert any("外部副作用" in f.error for f in report.findings if f.rule == "GAME-R05")
    assert report.rule_coverage["GAME-R05"] == "FAIL"
    assert report.rule_coverage["GAME-R07"] == "FAIL"
    assert any(
        "RuntimeError: subscription probe failed" in f.error
        for f in report.findings
        if f.rule == "GAME-R07"
    )
    assert report.rule_coverage["GAME-R04"] == "NOT_VERIFIED"


@pytest.mark.asyncio
async def test_blocker_3_dev_pre_solve_quarantine_and_reload_preserves_old_instances(
    isolated_app_paths, monkeypatch, tmp_path: Path
) -> None:
    """回归 Blocker #3：求解前隔离缺 SDK 的坏本地插件；重载坏新源码前直接拒绝并保留旧实例与下游。"""
    import sys

    from app.core.plugin.manager import _PluginManager
    from app.models.config import PluginRecord, PluginRegistryCollection
    from app.plugin.errors import PluginPrecheckError
    from app.plugin.types import PluginState
    from app.plugin.uv.precheck import plugin_targets

    config = isolated_app_paths
    registry = PluginRegistryCollection.build([PluginRecord])
    await registry.activate()
    monkeypatch.setattr(config, "plugin_registry", registry)
    monkeypatch.setenv("AUTO_MAS_PLUGIN_DEV_COMPLIANCE", "1")

    # 1. 求解前隔离：缺 SDK 依赖的坏本地插件不阻断健康本地插件进入 plugin_targets
    good_dir = _make_plugin(tmp_path, plugin_id="good_dev_a", pkg_name="good_dev_a")
    bad_dir = tmp_path / "bad_no_sdk_b"
    (bad_dir / "src" / "bad_no_sdk_b").mkdir(parents=True)
    (bad_dir / "pyproject.toml").write_text(
        '[project]\nname="bad-no-sdk-b"\nversion="0.1.0"\n'
        'keywords=["auto-mas-plugin","auto-mas-id:bad_no_sdk_b"]\ndependencies=[]\n',
        encoding="utf-8",
    )
    (bad_dir / "src" / "bad_no_sdk_b" / "__init__.py").write_text(
        "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\nclass P(BasePlugin): pass\nPLUGIN=P\n",
        encoding="utf-8",
    )

    rec_good = PluginRecord.build(
        info={
            "plugin_name": "good_dev_a",
            "package_name": "good-dev-a",
            "import_name": "good_dev_a",
            "version": "0.1.0",
            "source": "local",
            "is_local": True,
        }
    )
    rec_good._project_dir = good_dir / "src"
    rec_bad = PluginRecord.build(
        info={
            "plugin_name": "bad_no_sdk_b",
            "package_name": "bad-no-sdk-b",
            "import_name": "bad_no_sdk_b",
            "version": "0.1.0",
            "source": "local",
            "is_local": True,
        }
    )
    rec_bad._project_dir = bad_dir / "src"

    targets = plugin_targets([rec_good, rec_bad])
    assert str(good_dir.resolve()) in targets
    assert str(bad_dir.resolve()) not in targets

    # 2. 重载前预检：新源码无法编译（含 ast.parse 放过但 compile 拒绝的顶层 return）或违约时，
    #    必须在触碰旧实例 pre_reload() 之前直接拒绝，完整保留旧实例与下游照常运行。
    prov_dir = _make_plugin(
        tmp_path,
        plugin_id="reload_prov",
        pkg_name="reload_prov",
        init_code=(
            "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
            "__all__ = ['PLUGIN', 'PLUGIN_API_VERSION']\n"
            "class Prov(BasePlugin):\n"
            "    provides_services = {'demo.reload.v1': 'ping'}\n"
            "    pre_reload_calls = 0\n"
            "    async def pre_reload(self):\n"
            "        type(self).pre_reload_calls += 1\n"
            "    def ping(self):\n"
            "        return 'v1-alive'\n"
            "PLUGIN = Prov\n"
        ),
    )
    cons_dir = _make_plugin(
        tmp_path,
        plugin_id="reload_cons",
        pkg_name="reload_cons",
        init_code=(
            "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
            "__all__ = ['PLUGIN', 'PLUGIN_API_VERSION']\n"
            "class Cons(BasePlugin):\n"
            "    requires = ('demo.reload.v1',)\n"
            "PLUGIN = Cons\n"
        ),
    )
    u_prov = registry.add(
        PluginRecord,
        payload={
            "info": {
                "plugin_name": "reload_prov",
                "package_name": "reload-prov",
                "import_name": "reload_prov",
                "version": "0.1.0",
                "source": "local",
                "is_local": True,
            }
        },
    )
    u_cons = registry.add(
        PluginRecord,
        payload={
            "info": {
                "plugin_name": "reload_cons",
                "package_name": "reload-cons",
                "import_name": "reload_cons",
                "version": "0.1.0",
                "source": "local",
                "is_local": True,
                "requires": ["demo.reload.v1"],
            }
        },
    )
    await registry.commit()
    r_prov, r_cons = registry[u_prov], registry[u_cons]
    r_prov._project_dir = prov_dir / "src"
    r_cons._project_dir = cons_dir / "src"

    mgr = _PluginManager()
    try:
        await mgr.load(r_prov)
        await mgr.load(r_cons)
        await mgr.enable(r_prov)
        await mgr.enable(r_cons)
        assert mgr.services.require("demo.reload.v1")() == "v1-alive"
        prov_cls = r_prov._plugin_cls
        assert prov_cls is not None

        # 2a. 写入能过 ast.parse 但无法 compile 的顶层 return：绝不得调用旧实例 pre_reload
        (prov_dir / "src" / "reload_prov" / "__init__.py").write_text(
            "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
            "return 1\n"
            "class Prov(BasePlugin): pass\nPLUGIN = Prov\n",
            encoding="utf-8",
        )
        with pytest.raises(PluginPrecheckError, match="无法编译或入口缺失"):
            await mgr.reload(r_prov)
        assert getattr(prov_cls, "pre_reload_calls") == 0
        assert r_prov.info.state == PluginState.ENABLED
        assert r_cons.info.state == PluginState.ENABLED
        assert mgr.services.require("demo.reload.v1")() == "v1-alive"

        # 2b. 写入越界新代码：同样在 pre_reload 之前拦截，不拆卸旧实例与下游
        (prov_dir / "src" / "reload_prov" / "__init__.py").write_text(
            "from app.core import Config\n"
            "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
            "class Prov(BasePlugin): pass\nPLUGIN = Prov\n",
            encoding="utf-8",
        )
        with pytest.raises(PluginPrecheckError, match="取消重载并保留旧运行实例"):
            await mgr.reload(r_prov)
        assert getattr(prov_cls, "pre_reload_calls") == 0
        assert r_prov.info.state == PluginState.ENABLED
        assert r_cons.info.state == PluginState.ENABLED
        assert mgr.services.require("demo.reload.v1")() == "v1-alive"

        # 2c. 坏候选加载失败仅令该候选落 FAULT_LOAD，不影响已运行的健康插件
        u_bad = registry.add(
            PluginRecord,
            payload={
                "info": {
                    "plugin_name": "bad_no_sdk_b",
                    "package_name": "bad-no-sdk-b",
                    "import_name": "bad_no_sdk_b",
                    "version": "0.1.0",
                    "source": "local",
                    "is_local": True,
                }
            },
        )
        await registry.commit()
        r_bad = registry[u_bad]
        r_bad._project_dir = bad_dir / "src"
        with pytest.raises(PluginPrecheckError):
            await mgr.load(r_bad)
        assert r_bad.info.state == PluginState.FAULT_LOAD
        assert r_prov.info.state == PluginState.ENABLED
        assert mgr.services.require("demo.reload.v1")() == "v1-alive"
    finally:
        await mgr.shutdown()
        for mod in ("reload_prov", "reload_cons", "good_dev_a", "bad_no_sdk_b"):
            sys.modules.pop(mod, None)


@pytest.mark.asyncio
async def test_blocker_5_market_install_gate_blocks_non_compliant_wheel_preserving_site(
    isolated_app_paths, monkeypatch, tmp_path: Path
) -> None:
    """回归 Blocker #5：市场安装门禁校验本次新装及同轮求解换版的全部候选插件，任一违约均保留旧环境。"""
    from types import SimpleNamespace

    from app.models.config import PluginRecord, PluginRegistryCollection
    from app.plugin.errors import PluginPrecheckError
    from app.plugin.uv import ops, precheck

    config = isolated_app_paths
    registry = PluginRegistryCollection.build([PluginRecord])
    await registry.activate()
    monkeypatch.setattr(config, "plugin_registry", registry)
    monkeypatch.setattr(precheck, "host_constraints", lambda: [])
    monkeypatch.setattr(precheck, "host_dependencies", lambda: [])
    site = ops.site_dir(activate=False)
    sentinel = site / "existing_plugin_untouched.txt"
    sentinel.write_text("keep", encoding="utf-8")

    def _write_staged(
        dest: Path, *, pkg_name: str, mod_name: str, version: str, code: str
    ) -> None:
        pkg = dest / mod_name
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "__init__.py").write_text(code, encoding="utf-8")
        info = dest / f"{mod_name}-{version}.dist-info"
        info.mkdir(parents=True, exist_ok=True)
        (info / "METADATA").write_text(
            "Metadata-Version: 2.1\n"
            f"Name: {pkg_name}\n"
            f"Version: {version}\n"
            "Requires-Python: >=3.12\n"
            f"Keywords: auto-mas-plugin, auto-mas-id:{mod_name}\n"
            "Requires-Dist: auto-mas-core>=5.9.0b1,<6\n\n"
            '<!-- auto-mas:i18n {"display_name_i18n":{"zh-CN":"P"},"description_i18n":{"zh-CN":"P"},"tags_i18n":{"zh-CN":["p"]}} -->\n',
            encoding="utf-8",
        )
        (info / "RECORD").write_text(
            f"{mod_name}/__init__.py,,\n"
            f"{mod_name}-{version}.dist-info/METADATA,,\n"
            f"{mod_name}-{version}.dist-info/RECORD,,\n",
            encoding="utf-8",
        )

    async def fake_resolve(*, destination, **_kwargs):
        # 本次点选的主包合规，但同一次求解一起换版的同族插件 co-upgraded-bad 越界导入 app.core
        _write_staged(
            destination,
            pkg_name="good-mkt-plugin",
            mod_name="good_mkt_plugin",
            version="0.1.0",
            code=(
                "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
                "__all__ = ['PLUGIN', 'PLUGIN_API_VERSION']\n"
                "class Good(BasePlugin): pass\nPLUGIN = Good\n"
            ),
        )
        _write_staged(
            destination,
            pkg_name="co-upgraded-bad",
            mod_name="co_upgraded_bad",
            version="0.2.0",
            code=(
                "from app.core import Config\n"
                "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
                "__all__ = ['PLUGIN', 'PLUGIN_API_VERSION']\n"
                "class Bad(BasePlugin): pass\nPLUGIN = Bad\n"
            ),
        )
        return SimpleNamespace(ok=True)

    monkeypatch.setattr(precheck, "resolve_environment", fake_resolve)
    with pytest.raises(PluginPrecheckError, match="未通过市场合规准入校验") as exc_info:
        await ops.install(
            "good-mkt-plugin==0.1.0",
            plugin_name="good_mkt_plugin",
            compliance_mode="enforce-new",
        )
    assert exc_info.value.payload["blockedPackages"] == ["co-upgraded-bad"]
    assert not (site / "good_mkt_plugin").exists()
    assert not (site / "co_upgraded_bad").exists()
    assert sentinel.read_text(encoding="utf-8") == "keep"

    # 注册表已登记插件若在新版中误删 auto-mas-plugin 关键字，仍须纳入暂存门禁拦截
    old_reg = site / "reg_drop_kw-0.1.0.dist-info"
    old_reg.mkdir(parents=True, exist_ok=True)
    (old_reg / "METADATA").write_text(
        "Metadata-Version: 2.1\n"
        "Name: reg-drop-kw\n"
        "Version: 0.1.0\n"
        "Keywords: auto-mas-plugin, auto-mas-id:reg_drop_kw\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(site))
    u_reg = registry.add(
        PluginRecord,
        payload={
            "info": {
                "plugin_name": "reg_drop_kw",
                "package_name": "reg-drop-kw",
                "import_name": "reg_drop_kw",
                "version": "0.1.0",
                "source": "pypi",
                "is_local": False,
            }
        },
    )
    await registry.commit()
    assert u_reg in registry

    async def fake_resolve_drop_kw(*, destination, **_kwargs):
        _write_staged(
            destination,
            pkg_name="good-mkt-plugin",
            mod_name="good_mkt_plugin",
            version="0.1.0",
            code=(
                "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
                "__all__ = ['PLUGIN', 'PLUGIN_API_VERSION']\n"
                "class Good(BasePlugin): pass\nPLUGIN = Good\n"
            ),
        )
        # 新版故意不写 auto-mas-plugin 关键字且包含违规导入
        pkg = destination / "reg_drop_kw"
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "__init__.py").write_text(
            "from app.core import Config\n"
            "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
            "class Bad(BasePlugin): pass\nPLUGIN = Bad\n",
            encoding="utf-8",
        )
        info = destination / "reg_drop_kw-0.2.0.dist-info"
        info.mkdir(parents=True, exist_ok=True)
        (info / "METADATA").write_text(
            "Metadata-Version: 2.1\n"
            "Name: reg-drop-kw\n"
            "Version: 0.2.0\n"
            "Requires-Python: >=3.12\n"
            "Keywords: unrelated-tag\n"
            "Requires-Dist: auto-mas-core>=5.9.0b1,<6\n",
            encoding="utf-8",
        )
        (info / "RECORD").write_text(
            "reg_drop_kw/__init__.py,,\n"
            "reg_drop_kw-0.2.0.dist-info/METADATA,,\n"
            "reg_drop_kw-0.2.0.dist-info/RECORD,,\n",
            encoding="utf-8",
        )
        return SimpleNamespace(ok=True)

    monkeypatch.setattr(precheck, "resolve_environment", fake_resolve_drop_kw)
    with pytest.raises(PluginPrecheckError, match="未通过市场合规准入校验") as drop_exc:
        await ops.install(
            "good-mkt-plugin==0.1.0",
            plugin_name="good_mkt_plugin",
            compliance_mode="enforce-new",
        )
    assert drop_exc.value.payload["blockedPackages"] == ["reg-drop-kw"]
    assert sentinel.read_text(encoding="utf-8") == "keep"


def test_staged_compliance_uses_resolved_core_version(tmp_path: Path) -> None:
    project = _make_plugin(tmp_path, plugin_id="sdk_demo", pkg_name="sdk_demo")
    site = project / "src"
    info = site / "automas_sdk_demo-0.1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(
        "Metadata-Version: 2.1\n"
        "Name: automas-sdk-demo\n"
        "Version: 0.1.0\n"
        "Keywords: auto-mas-plugin, auto-mas-id:sdk_demo\n"
        "Requires-Python: >=3.12\n"
        "Requires-Dist: auto-mas-core>=5.10.0b2,<6\n\n"
        + (project / "README.md").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (info / "RECORD").write_text("sdk_demo/__init__.py,,\n", encoding="utf-8")
    dist = PathDistribution(info)

    findings, blocked = inspect_staged_distribution(
        dist, site, release_mode=True, core_version="5.10.0b2"
    )
    assert not blocked, findings

    findings, blocked = inspect_staged_distribution(
        dist, site, release_mode=True, core_version="5.10.0b1"
    )
    assert blocked
    assert any(item.rule == "BASE-S03" for item in findings)


@pytest.mark.asyncio
@pytest.mark.parametrize("startup_case", ["non-compliant", "no-compatible-wheel"])
async def test_startup_isolates_blocked_plugin_upgrade(
    isolated_app_paths, monkeypatch, tmp_path: Path, startup_case: str
) -> None:
    """用离线 wheel 走真实联合求解、合规校验与启动启用。"""
    from app.config import config_manager
    from app.core.i18n import I18n
    from app.core.plugin.manager import _PluginManager
    from app.models.config import PluginRecord, PluginRegistryCollection
    from app.plugin.runtime import discover
    from app.plugin.types import PluginCodeDrift, PluginState
    from app.plugin.uv import environment, ops, precheck

    config = isolated_app_paths
    registry_path = config.config_path / "plugin_registry.yaml"
    registry = PluginRegistryCollection.build([PluginRecord], file=registry_path)
    await registry.activate()
    monkeypatch.setattr(config, "plugin_registry", registry)
    monkeypatch.setenv("AUTO_MAS_ENV", "production")
    monkeypatch.setattr(config, "VERSION", "v5.10.0-beta.2")
    monkeypatch.setenv("AUTO_MAS_PLUGIN_MARKET_COMPLIANCE", "enforce-new")
    monkeypatch.setattr(precheck, "host_constraints", lambda: [])
    monkeypatch.setattr(precheck, "host_dependencies", lambda: [])
    monkeypatch.setattr(precheck, "candidates", lambda: ["https://offline.test/simple"])
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(I18n, "_plugin_sources", dict(I18n._plugin_sources))

    site = ops.site_dir(activate=False)
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    plugin_code = (
        "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
        "__all__ = ['PLUGIN', 'PLUGIN_API_VERSION']\n"
        "class Demo(BasePlugin):\n"
        "    async def on_enable(self):\n"
        "        self.started = True\n"
        "PLUGIN = Demo\n"
    )

    def wheel(plugin_id, *, version="0.1.0", requires=(), core=">=5,<6", bad=False):
        code = plugin_code
        if plugin_id == "bad_upgrade":
            code = (
                "from auto_mas_core import ConfigGroup, PluginConfig\n"
                "from pydantic import Field\n"
                "class Settings(PluginConfig):\n"
                "    class Data(ConfigGroup):\n"
                "        saved: str = 'default'\n"
                "    data: Data = Field(default_factory=Data)\n"
            ) + code.replace(
                "    async def on_enable(self):",
                "    config_class = Settings\n"
                "    async def on_enable(self):\n"
                "        self.saved = self.config.data.saved",
            )
        project = _make_plugin(
            tmp_path,
            plugin_id=plugin_id,
            pkg_name=plugin_id,
            init_code=("from app.core import Config\n" if bad else "") + code,
        )
        return _pack_wheel(
            project,
            wheels / f"automas_{plugin_id}-{version}-py3-none-any.whl",
            plugin_id=plugin_id,
            pkg_name=plugin_id,
            version=version,
            requires=(f"auto-mas-core{core}", *requires),
        )

    initial = [wheel("bad_upgrade", core=">=4,<5")]
    if startup_case != "no-compatible-wheel":
        wheel("bad_upgrade", version="0.2.0", bad=True)
    initial += [
        wheel("good_ok", core=">=4,<5"),
        wheel("bad_direct", requires=("automas-bad-upgrade>=0.1",)),
        wheel("bad_indirect", requires=("automas-bad-direct>=0.1",)),
    ]
    wheel("good_ok", version="0.2.0")
    for path in initial:
        with zipfile.ZipFile(path) as archive:
            archive.extractall(site)

    execute = precheck.ProcessRunner.run_process

    async def offline(*args, **kwargs):
        args = list(args)
        if "--index-url" in args:
            index = args.index("--index-url")
            args[index : index + 2] = ["--no-index", "--find-links", str(wheels)]
        return await execute(*args, **kwargs)

    monkeypatch.setattr(precheck.ProcessRunner, "run_process", offline)
    marker = site.parent / "environment.json"
    await discover.refresh(installed_path=site)
    assert registry.by_name("bad_upgrade") is not None

    assert not marker.exists()
    blocked_names = ("bad_upgrade", "bad_direct", "bad_indirect")
    for name in ("good_ok", *blocked_names):
        record = registry.by_name(name)
        assert record is not None
        record.info.enabled = True
        await record.commit()
    saved = config.config_path / "plugins" / "bad_upgrade.yaml"
    saved.parent.mkdir()
    saved.write_bytes(b"data:\n  saved: user-value\n")
    sentinel = site / "keep-online"
    manual_removal = startup_case == "non-compliant"
    for boot in range(3):
        if boot:
            # 重启时从磁盘重读注册表，并重新导入已发布的插件。
            await config_manager.flush()
            config_manager.unregister_root(registry)
            registry = PluginRegistryCollection.build(
                [PluginRecord], file=registry_path
            )
            await registry.activate()
            monkeypatch.setattr(config, "plugin_registry", registry)
        if boot == 2:
            wheel("bad_upgrade", version="0.3.0")
        manager = _PluginManager()
        try:
            await manager.initialize()
            assert manager.initialized
            good = registry.by_name("good_ok")
            assert good.info.version == "0.2.0"
            assert good.info.state == PluginState.ENABLED
            assert good._plugin.started
            if boot < 2:
                assert set(environment.distributions(site)) == {"automas-good-ok"}
                assert environment.read_quarantine(site) == {
                    f"automas-{name.replace('_', '-')}" for name in blocked_names
                }
                for name in blocked_names:
                    blocked = registry.by_name(name)
                    assert blocked.info.enabled
                    assert blocked.info.code_drift == PluginCodeDrift.PACKAGE_REMOVED
                    assert blocked.info.state != PluginState.FAULT_LOAD
                    assert blocked._plugin_cls is None
                    assert name not in sys.modules
                    assert not (site / name).exists()
                assert saved.read_bytes() == b"data:\n  saved: user-value\n"
                if boot == 0:
                    sentinel.touch()
                else:
                    assert sentinel.exists()
                    if manual_removal:
                        await ops.uninstall("automas-bad-indirect")
                        assert (
                            "automas-bad-indirect"
                            not in environment.read_quarantine(site)
                        )
                        for name in ("bad_indirect", "bad_direct"):
                            registry.remove(registry.by_name(name).uid)
                        await registry.commit()
            else:
                assert not (site.parent / "quarantined.json").exists()
                if manual_removal:
                    assert registry.by_name("bad_indirect") is None
                    assert registry.by_name("bad_direct") is None
                    assert set(environment.distributions(site)) == {
                        "automas-bad-upgrade",
                        "automas-good-ok",
                    }
                for name in ("bad_upgrade",) if manual_removal else blocked_names:
                    recovered = registry.by_name(name)
                    assert recovered.info.enabled
                    assert recovered.info.code_drift == PluginCodeDrift.NORMAL
                    assert recovered.info.state == PluginState.ENABLED
                recovered = registry.by_name("bad_upgrade")
                assert recovered.info.version == "0.3.0"
                assert recovered._plugin.saved == "user-value"
        finally:
            await manager.shutdown()
            for name in ("good_ok", *blocked_names):
                sys.modules.pop(name, None)
    assert not list(site.parent.glob(".prepare-*"))


@pytest.mark.asyncio
async def test_startup_isolates_mutually_incompatible_plugins(
    isolated_app_paths, monkeypatch, tmp_path: Path
) -> None:
    """两个插件锁定不相容的依赖时，仅隔离冲突组，其他插件正常升级并启用。"""
    from app.core.i18n import I18n
    from app.core.plugin.manager import _PluginManager
    from app.models.config import PluginRecord, PluginRegistryCollection
    from app.plugin.runtime import discover
    from app.plugin.types import PluginState
    from app.plugin.uv import environment, ops, precheck

    config = isolated_app_paths
    registry = PluginRegistryCollection.build([PluginRecord])
    await registry.activate()
    monkeypatch.setattr(config, "plugin_registry", registry)
    monkeypatch.setenv("AUTO_MAS_ENV", "production")
    monkeypatch.setattr(config, "VERSION", "v5.10.0-beta.2")
    monkeypatch.setenv("AUTO_MAS_PLUGIN_MARKET_COMPLIANCE", "enforce-new")
    monkeypatch.setattr(precheck, "host_constraints", lambda: [])
    monkeypatch.setattr(precheck, "host_dependencies", lambda: [])
    monkeypatch.setattr(precheck, "candidates", lambda: ["https://offline.test/simple"])
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(I18n, "_plugin_sources", dict(I18n._plugin_sources))

    site = ops.site_dir(activate=False)
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    plugin_code = (
        "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
        "__all__ = ['PLUGIN', 'PLUGIN_API_VERSION']\n"
        "class Demo(BasePlugin):\n"
        "    async def on_enable(self):\n"
        "        self.started = True\n"
        "PLUGIN = Demo\n"
    )

    def make_plain_wheel(pkg: str, version: str) -> Path:
        whl = wheels / f"{pkg}-{version}-py3-none-any.whl"
        with zipfile.ZipFile(whl, "w") as archive:
            archive.writestr(f"{pkg}/__init__.py", f"VERSION = {version!r}\n")
            archive.writestr(
                f"{pkg}-{version}.dist-info/METADATA",
                f"Metadata-Version: 2.1\nName: {pkg}\nVersion: {version}\n",
            )
            archive.writestr(
                f"{pkg}-{version}.dist-info/WHEEL",
                "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
            )
            write_record(archive, f"{pkg}-{version}.dist-info")
        return whl

    def make_plugin_wheel(
        plugin_id: str,
        *,
        version: str = "0.1.0",
        requires: tuple[str, ...] = (),
        core: str = ">=5,<6",
    ) -> Path:
        project = _make_plugin(
            tmp_path, plugin_id=plugin_id, pkg_name=plugin_id, init_code=plugin_code
        )
        return _pack_wheel(
            project,
            wheels / f"automas_{plugin_id}-{version}-py3-none-any.whl",
            plugin_id=plugin_id,
            pkg_name=plugin_id,
            version=version,
            requires=(f"auto-mas-core{core}", *requires),
        )

    execute = precheck.ProcessRunner.run_process

    async def offline(*args, **kwargs):
        args = list(args)
        if "--index-url" in args:
            index = args.index("--index-url")
            args[index : index + 2] = ["--no-index", "--find-links", str(wheels)]
        return await execute(*args, **kwargs)

    monkeypatch.setattr(precheck.ProcessRunner, "run_process", offline)

    # 1. 两个插件单独能装但各自锁死 shared_dep 不同版本：仅暂停冲突组，无关插件 good_c 正常升级启用。
    make_plain_wheel("shared_dep", "1.0.0")
    make_plain_wheel("shared_dep", "2.0.0")
    w_a_old = make_plugin_wheel("conflict_a", version="0.1.0", core=">=4,<5")
    w_b_old = make_plugin_wheel("conflict_b", version="0.1.0", core=">=4,<5")
    w_c_old = make_plugin_wheel("good_c", version="0.1.0", core=">=4,<5")
    make_plugin_wheel("conflict_a", version="0.2.0", requires=("shared-dep==1.0.0",))
    make_plugin_wheel("conflict_b", version="0.2.0", requires=("shared-dep==2.0.0",))
    make_plugin_wheel("good_c", version="0.2.0")
    for path in (w_a_old, w_b_old, w_c_old):
        with zipfile.ZipFile(path) as archive:
            archive.extractall(site)
    await discover.refresh(installed_path=site)
    for name in ("conflict_a", "conflict_b", "good_c"):
        rec = registry.by_name(name)
        assert rec is not None
        rec.info.enabled = True
        await rec.commit()

    mgr1 = _PluginManager()
    try:
        await mgr1.initialize()
        assert mgr1.initialized
        good_c = registry.by_name("good_c")
        assert good_c.info.version == "0.2.0"
        assert good_c.info.state == PluginState.ENABLED
        assert environment.read_quarantine(site) == {
            "automas-conflict-a",
            "automas-conflict-b",
        }
        assert set(environment.distributions(site)) == {"automas-good-c"}
    finally:
        await mgr1.shutdown()
        for name in ("conflict_a", "conflict_b", "good_c", "shared_dep"):
            sys.modules.pop(name, None)


@pytest.mark.asyncio
async def test_startup_combined_missing_wheel_incompat_upgrade_and_corrupt_quarantine_backup(
    isolated_app_paths, monkeypatch, tmp_path: Path
) -> None:
    """组合回归（Dot 89cf797）：
    1. A 在线兼容但源缺 wheel + B 明确不兼容宿主 + C 有兼容新版 → A 保留启用、B 绝不导入执行并入隔离、C 升级启用；
    2. quarantined.json 损坏为 `[` 且同轮新隔离插件 → 先另存坏文件再落盘新隔离，补发合规新版重启自动恢复。
    """
    from app.config import config_manager
    from app.core.i18n import I18n
    from app.core.plugin.manager import _PluginManager
    from app.models.config import PluginRecord, PluginRegistryCollection
    from app.plugin.runtime import discover
    from app.plugin.types import PluginState
    from app.plugin.uv import environment, ops, precheck

    config = isolated_app_paths
    registry_path = config.config_path / "plugin_registry.yaml"
    registry = PluginRegistryCollection.build([PluginRecord], file=registry_path)
    await registry.activate()
    monkeypatch.setattr(config, "plugin_registry", registry)
    monkeypatch.setenv("AUTO_MAS_ENV", "production")
    monkeypatch.setattr(config, "VERSION", "v5.10.0-beta.2")
    monkeypatch.setenv("AUTO_MAS_PLUGIN_MARKET_COMPLIANCE", "enforce-new")
    monkeypatch.setattr(precheck, "host_constraints", lambda: [])
    monkeypatch.setattr(precheck, "host_dependencies", lambda: [])
    monkeypatch.setattr(precheck, "candidates", lambda: ["https://offline.test/simple"])
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(I18n, "_plugin_sources", dict(I18n._plugin_sources))

    site = ops.site_dir(activate=False)
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    b_executed = tmp_path / "b_imported.marker"

    def make_wheel(
        plugin_id: str,
        *,
        version: str = "0.1.0",
        core: str = ">=5,<6",
        extra_code: str = "",
    ) -> Path:
        code = (
            extra_code
            + "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
            + "__all__ = ['PLUGIN', 'PLUGIN_API_VERSION']\n"
            + "class Demo(BasePlugin):\n"
            + "    async def on_enable(self):\n"
            + "        self.started = True\n"
            + "PLUGIN = Demo\n"
        )
        project = _make_plugin(
            tmp_path, plugin_id=plugin_id, pkg_name=plugin_id, init_code=code
        )
        return _pack_wheel(
            project,
            wheels / f"automas_{plugin_id}-{version}-py3-none-any.whl",
            plugin_id=plugin_id,
            pkg_name=plugin_id,
            version=version,
            requires=(f"auto-mas-core{core}",),
        )

    execute = precheck.ProcessRunner.run_process

    async def offline(*args, **kwargs):
        args = list(args)
        if "--index-url" in args:
            index = args.index("--index-url")
            args[index : index + 2] = ["--no-index", "--find-links", str(wheels)]
        return await execute(*args, **kwargs)

    monkeypatch.setattr(precheck.ProcessRunner, "run_process", offline)

    # 组合场景 1 + 2 同时叠加：
    # - A (keep_a 0.1.0)：已装且兼容当前宿主，但从离线索引移除 wheel；
    # - B (incompat_b 0.1.0)：明确不兼容当前宿主（>=4,<5），无兼容新版，且导入时会写 b_executed；
    # - C (upgrade_c 0.1.0 -> 0.2.0)：有兼容合规新版；
    # - quarantined.json 预先截断损坏为 "["。
    w_a = make_wheel("keep_a", version="0.1.0", core=">=5,<6")
    w_b = make_wheel(
        "incompat_b",
        version="0.1.0",
        core=">=4,<5",
        extra_code=f"from pathlib import Path\nPath({str(b_executed)!r}).write_text('ran', encoding='utf-8')\n",
    )
    w_c_old = make_wheel("upgrade_c", version="0.1.0", core=">=4,<5")
    make_wheel("upgrade_c", version="0.2.0", core=">=5,<6")

    for path in (w_a, w_b, w_c_old):
        with zipfile.ZipFile(path) as archive:
            archive.extractall(site)
    w_a.unlink()  # 仅保留在线目录里的 A，从索引移除其 wheel

    bad_q = site.parent / "quarantined.json"
    bad_q.write_text("[", encoding="utf-8")

    await discover.refresh(installed_path=site)
    for name in ("keep_a", "incompat_b", "upgrade_c"):
        rec = registry.by_name(name)
        assert rec is not None
        rec.info.enabled = True
        await rec.commit()

    # 第 1 次启动：A 保留启用、C 升到 0.2.0 启用、B 绝不导入执行且写入新隔离记录，坏文件另存备份。
    mgr1 = _PluginManager()
    try:
        await mgr1.initialize()
        assert mgr1.initialized
        assert not b_executed.exists(), "不兼容旧插件 B 绝不能被导入执行"
        assert "incompat_b" not in sys.modules
        assert registry.by_name("keep_a").info.state == PluginState.ENABLED
        assert registry.by_name("keep_a")._plugin.started
        assert registry.by_name("upgrade_c").info.version == "0.2.0"
        assert registry.by_name("upgrade_c").info.state == PluginState.ENABLED
        assert registry.by_name("incompat_b").info.state != PluginState.FAULT_LOAD
        assert registry.by_name("incompat_b").info.enabled is True
        assert set(environment.distributions(site)) == {
            "automas-keep-a",
            "automas-upgrade-c",
        }
        assert environment.read_quarantine(site) == {"automas-incompat-b"}
        backup = site.parent / "quarantined.corrupt.json"
        assert backup.is_file()
        assert backup.read_text(encoding="utf-8") == "["
    finally:
        await mgr1.shutdown()
        for name in ("keep_a", "incompat_b", "upgrade_c"):
            sys.modules.pop(name, None)

    # 第 2 次启动：补发合规兼容新版 incompat_b 0.3.0 后重启，B 自动装回启用且不再停留在 fault_load。
    make_wheel("incompat_b", version="0.3.0", core=">=5,<6")
    await config_manager.flush()
    config_manager.unregister_root(registry)
    registry = PluginRegistryCollection.build([PluginRecord], file=registry_path)
    await registry.activate()
    monkeypatch.setattr(config, "plugin_registry", registry)

    mgr2 = _PluginManager()
    try:
        await mgr2.initialize()
        assert mgr2.initialized
        rec_b = registry.by_name("incompat_b")
        assert rec_b.info.version == "0.3.0"
        assert rec_b.info.state == PluginState.ENABLED
        assert rec_b._plugin.started
        assert registry.by_name("keep_a").info.state == PluginState.ENABLED
        assert registry.by_name("upgrade_c").info.version == "0.2.0"
        assert registry.by_name("upgrade_c").info.state == PluginState.ENABLED
        assert not (site.parent / "quarantined.json").exists()
        assert (site.parent / "quarantined.corrupt.json").read_text(
            encoding="utf-8"
        ) == "["
    finally:
        await mgr2.shutdown()
        for name in ("keep_a", "incompat_b", "upgrade_c"):
            sys.modules.pop(name, None)


@pytest.mark.asyncio
async def test_startup_preserves_and_isolates_explicit_extras_dependencies(
    isolated_app_paths, monkeypatch, tmp_path: Path
) -> None:
    """回归（Dot 0c42187 P1）：A 依赖 B[feature]，B 的 feature 依赖 C。
    1. A 的 wheel 从索引下架后触发重建 → A、B 与 extras 依赖 C 均保留，A 能导入 C 并启用，无关插件正常升级；
    2. 同套依赖关系用于隔离：C 被隔离时依赖 B[feature] 的 A 连带隔离，仅依赖基础 B 的无关插件不受牵连。
    """
    from app.core.i18n import I18n
    from app.core.plugin.manager import _PluginManager
    from app.models.config import PluginRecord, PluginRegistryCollection
    from app.plugin.runtime import discover
    from app.plugin.types import PluginState
    from app.plugin.uv import environment, ops, precheck

    config = isolated_app_paths
    registry = PluginRegistryCollection.build([PluginRecord])
    await registry.activate()
    monkeypatch.setattr(config, "plugin_registry", registry)
    monkeypatch.setenv("AUTO_MAS_ENV", "production")
    monkeypatch.setattr(config, "VERSION", "v5.10.0-beta.2")
    monkeypatch.setenv("AUTO_MAS_PLUGIN_MARKET_COMPLIANCE", "enforce-new")
    monkeypatch.setattr(precheck, "host_constraints", lambda: [])
    monkeypatch.setattr(precheck, "host_dependencies", lambda: [])
    monkeypatch.setattr(precheck, "candidates", lambda: ["https://offline.test/simple"])
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(I18n, "_plugin_sources", dict(I18n._plugin_sources))

    site = ops.site_dir(activate=False)
    wheels = tmp_path / "wheels"
    wheels.mkdir()

    def make_plain_wheel(
        pkg: str,
        version: str,
        *,
        provides_extra: tuple[str, ...] = (),
        requires: tuple[str, ...] = (),
    ) -> Path:
        whl = wheels / f"{pkg}-{version}-py3-none-any.whl"
        meta_lines = [
            "Metadata-Version: 2.1",
            f"Name: {pkg.replace('_', '-')}",
            f"Version: {version}",
            *(f"Provides-Extra: {ex}" for ex in provides_extra),
            *(f"Requires-Dist: {req}" for req in requires),
            "",
        ]
        with zipfile.ZipFile(whl, "w") as archive:
            archive.writestr(f"{pkg}/__init__.py", f"VERSION = {version!r}\n")
            archive.writestr(
                f"{pkg}-{version}.dist-info/METADATA", "\n".join(meta_lines)
            )
            archive.writestr(
                f"{pkg}-{version}.dist-info/WHEEL",
                "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
            )
            write_record(archive, f"{pkg}-{version}.dist-info")
        return whl

    def make_plugin_wheel(
        plugin_id: str,
        *,
        version: str = "0.1.0",
        core: str = ">=5,<6",
        requires: tuple[str, ...] = (),
        body: str = "        self.started = True\n",
    ) -> Path:
        code = (
            "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
            "__all__ = ['PLUGIN', 'PLUGIN_API_VERSION']\n"
            "class Demo(BasePlugin):\n"
            "    async def on_enable(self):\n"
            f"{body}"
            "PLUGIN = Demo\n"
        )
        project = _make_plugin(
            tmp_path, plugin_id=plugin_id, pkg_name=plugin_id, init_code=code
        )
        return _pack_wheel(
            project,
            wheels / f"automas_{plugin_id}-{version}-py3-none-any.whl",
            plugin_id=plugin_id,
            pkg_name=plugin_id,
            version=version,
            requires=(f"auto-mas-core{core}", *requires),
        )

    execute = precheck.ProcessRunner.run_process

    async def offline(*args, **kwargs):
        args = list(args)
        if "--index-url" in args:
            index = args.index("--index-url")
            args[index : index + 2] = ["--no-index", "--find-links", str(wheels)]
        return await execute(*args, **kwargs)

    monkeypatch.setattr(precheck.ProcessRunner, "run_process", offline)

    # 1. A -> B[feature]==1.0.0 -> C；索引同时存在 B 1.0.0 与 B 2.0.0，
    #    另一插件 plain_b_user 要求 B>=1.0.0 并有新版 0.2.0，无关插件 good_u 有新版 0.2.0。
    #    A 下架后，uv 必须按保留约束选中 B 1.0.0（不选 2.0.0 导致整批撤回），三方全部成功！
    w_c = make_plain_wheel("extra_c", "1.0.0")
    w_b_1 = make_plain_wheel(
        "helper_b",
        "1.0.0",
        provides_extra=("feature",),
        requires=("extra-c>=1.0.0; extra == 'feature'",),
    )
    make_plain_wheel("helper_b", "2.0.0")
    w_a = make_plugin_wheel(
        "extras_a",
        version="0.1.0",
        core=">=5,<6",
        requires=("helper-b[feature]==1.0.0",),
        body="        import extra_c\n        self.c_ver = extra_c.VERSION\n",
    )
    w_u_old = make_plugin_wheel("good_u", version="0.1.0", core=">=4,<5")
    make_plugin_wheel("good_u", version="0.2.0", core=">=5,<5.10.0b3")
    w_plain_b_old = make_plugin_wheel(
        "plain_b_user", version="0.1.0", core=">=4,<5", requires=("helper-b>=1.0.0",)
    )
    make_plugin_wheel(
        "plain_b_user", version="0.2.0", core=">=5,<6", requires=("helper-b>=1.0.0",)
    )

    for path in (w_c, w_b_1, w_a, w_u_old, w_plain_b_old):
        with zipfile.ZipFile(path) as archive:
            archive.extractall(site)
    w_a.unlink()  # 从索引下架 A 的 wheel

    await discover.refresh(installed_path=site)
    for name in ("extras_a", "good_u", "plain_b_user"):
        rec = registry.by_name(name)
        assert rec is not None
        rec.info.enabled = True
        await rec.commit()

    mgr = _PluginManager()
    try:
        await mgr.initialize()
        assert mgr.initialized
        dists = environment.distributions(site)
        assert {
            "automas-extras-a",
            "helper-b",
            "extra-c",
            "automas-good-u",
            "automas-plain-b-user",
        } <= set(dists)
        assert dists["helper-b"].version == "1.0.0"
        rec_a = registry.by_name("extras_a")
        assert rec_a.info.state == PluginState.ENABLED
        assert rec_a._plugin.c_ver == "1.0.0"
        rec_plain = registry.by_name("plain_b_user")
        assert rec_plain.info.version == "0.2.0"
        assert rec_plain.info.state == PluginState.ENABLED
        rec_u = registry.by_name("good_u")
        assert rec_u.info.version == "0.2.0"
        assert rec_u.info.state == PluginState.ENABLED

        # 2. 验证隔离使用同一套 extras 依赖关系：排除 extra-c 时，请求 B[feature] 的 A 被连带隔离，
        #    只依赖基础 helper-b 的 plain_b_user 不被误伤。
        isolated = ops._compliance_dependents(
            {"extra-c"}, dists, list(registry.values())
        )
        assert "automas-extras-a" in isolated
        assert "automas-plain-b-user" not in isolated
    finally:
        await mgr.shutdown()
        for name in ("extras_a", "good_u", "plain_b_user", "helper_b", "extra_c"):
            sys.modules.pop(name, None)

    # 3. 进一步将 helper_b 1.0.0 也从索引下架（索引仅剩 2.0.0），宿主升至 v5.10.0-beta.3
    #    使 good_u 0.2.0（<5.10.0b3）明确不兼容，迫使真实触发升级到 good_u 0.3.0：
    #    求解器直接复用已验证的本地 helper_b 1.0.0 元数据，旧闭包完整保留且 good_u 实际升至 0.3.0 启用。
    w_b_1.unlink()
    make_plugin_wheel("good_u", version="0.3.0", core=">=5.10.0b3,<6")
    monkeypatch.setattr(config, "VERSION", "v5.10.0-beta.3")
    mgr2 = _PluginManager()
    try:
        await mgr2.initialize()
        assert mgr2.initialized
        dists2 = environment.distributions(site)
        assert {
            "automas-extras-a",
            "helper-b",
            "extra-c",
            "automas-plain-b-user",
            "automas-good-u",
        } <= set(dists2)
        assert dists2["helper-b"].version == "1.0.0"
        assert dists2["automas-good-u"].version == "0.3.0"
        rec_a2 = registry.by_name("extras_a")
        assert rec_a2.info.state == PluginState.ENABLED
        assert rec_a2._plugin.c_ver == "1.0.0"
        assert registry.by_name("plain_b_user").info.state == PluginState.ENABLED
        rec_u2 = registry.by_name("good_u")
        assert rec_u2.info.version == "0.3.0"
        assert rec_u2.info.state == PluginState.ENABLED
        assert rec_u2._plugin.started
    finally:
        await mgr2.shutdown()
        for name in ("extras_a", "good_u", "plain_b_user", "helper_b", "extra_c"):
            sys.modules.pop(name, None)


@pytest.mark.asyncio
async def test_runtime_shadow_matches_off_and_only_adds_diagnostics(
    isolated_app_paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """影子模式只增加诊断，合规违规的候选仍像关闭检查时一样升级并启用。"""
    from loguru import logger as loguru_logger

    from app.core.i18n import I18n
    from app.core.plugin.manager import _PluginManager
    from app.models.config import PluginRecord, PluginRegistryCollection
    from app.plugin.runtime import discover
    from app.plugin.types import PluginState
    from app.plugin.uv import environment, ops, precheck

    config = isolated_app_paths
    monkeypatch.setenv("AUTO_MAS_ENV", "production")
    monkeypatch.setattr(config, "VERSION", "v5.10.0-beta.2")
    monkeypatch.setattr(precheck, "host_constraints", lambda: [])
    monkeypatch.setattr(precheck, "host_dependencies", lambda: [])
    monkeypatch.setattr(precheck, "candidates", lambda: ["https://offline.test/simple"])
    base_sys_path = list(sys.path)
    monkeypatch.setattr(I18n, "_plugin_sources", dict(I18n._plugin_sources))

    wheels = tmp_path / "wheels"
    wheels.mkdir()
    ok_code = (
        "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
        "__all__ = ['PLUGIN', 'PLUGIN_API_VERSION']\n"
        "class Demo(BasePlugin):\n"
        "    async def on_enable(self):\n"
        "        self.started = True\n"
        "PLUGIN = Demo\n"
    )
    bad_import_code = (
        "from app.core.config import Config\n"
        "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
        "__all__ = ['PLUGIN', 'PLUGIN_API_VERSION']\n"
        "class BadDemo(BasePlugin):\n"
        "    async def on_enable(self):\n"
        "        self.started = bool(Config)\n"
        "PLUGIN = BadDemo\n"
    )

    def make_plugin_wheel(
        plugin_id: str,
        *,
        version: str,
        code: str = ok_code,
        requires: tuple[str, ...] = (),
        core: str = ">=5,<6",
    ) -> Path:
        build_dir = tmp_path / "src_builds" / f"{plugin_id}_{version}"
        build_dir.mkdir(parents=True, exist_ok=True)
        project = _make_plugin(
            build_dir, plugin_id=plugin_id, pkg_name=plugin_id, init_code=code
        )
        return _pack_wheel(
            project,
            wheels / f"automas_{plugin_id}-{version}-py3-none-any.whl",
            plugin_id=plugin_id,
            pkg_name=plugin_id,
            version=version,
            requires=(f"auto-mas-core{core}", *requires),
        )

    execute = precheck.ProcessRunner.run_process

    async def offline(*args, **kwargs):
        args = list(args)
        if "--index-url" in args:
            index = args.index("--index-url")
            args[index : index + 2] = ["--no-index", "--find-links", str(wheels)]
        return await execute(*args, **kwargs)

    monkeypatch.setattr(precheck.ProcessRunner, "run_process", offline)

    w_bad_old = make_plugin_wheel("shadow_bad", version="0.1.0", core=">=4,<5")
    make_plugin_wheel(
        "shadow_bad", version="0.2.0", code=bad_import_code, core=">=5,<6"
    )

    async def run_case(mode: str) -> dict[str, object]:
        run_root = tmp_path / mode
        cfg_dir = run_root / "config"
        plg_dir = run_root / "plugins"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        plg_dir.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(config, "config_path", cfg_dir)
        monkeypatch.setattr(config, "plugins_path", plg_dir)
        monkeypatch.setattr(sys, "path", list(base_sys_path))
        if mode == "off":
            monkeypatch.delenv("AUTO_MAS_PLUGIN_MARKET_COMPLIANCE", raising=False)
        else:
            monkeypatch.setenv("AUTO_MAS_PLUGIN_MARKET_COMPLIANCE", mode)

        registry = PluginRegistryCollection.build([PluginRecord])
        await registry.activate()
        monkeypatch.setattr(config, "plugin_registry", registry)
        site = ops.site_dir(activate=False)
        with zipfile.ZipFile(w_bad_old) as archive:
            archive.extractall(site)
        await discover.refresh(installed_path=site)
        record = registry.by_name("shadow_bad")
        assert record is not None
        record.info.enabled = True
        await record.commit()

        warnings: list[str] = []
        sink_id = loguru_logger.add(
            warnings.append, level="WARNING", format="{message}"
        )
        mgr = _PluginManager()
        try:
            await mgr.initialize()
            dists = {
                name: dist.version
                for name, dist in sorted(environment.distributions(site).items())
                if name != "auto-mas-core"
            }
            reg_state = {
                rec.info.plugin_name: (
                    rec.info.version,
                    rec.info.enabled,
                    rec.info.state,
                )
                for rec in sorted(
                    registry.values(), key=lambda r: r.info.plugin_name or ""
                )
            }
            return {
                "initialized": mgr.initialized,
                "installed": dists,
                "registry": reg_state,
                "quarantine_file": (site.parent / "quarantined.json").exists(),
                "warnings": warnings,
            }
        finally:
            loguru_logger.remove(sink_id)
            await mgr.shutdown()
            sys.modules.pop("shadow_bad", None)

    upgrade_off = await run_case("off")
    upgrade_shadow = await run_case("shadow")
    assert upgrade_shadow["initialized"] is True
    assert (
        upgrade_shadow["installed"]
        == upgrade_off["installed"]
        == {"automas-shadow-bad": "0.2.0"}
    )
    assert upgrade_shadow["registry"] == upgrade_off["registry"]
    assert upgrade_shadow["registry"]["shadow_bad"] == (
        "0.2.0",
        True,
        PluginState.ENABLED,
    )
    assert upgrade_shadow["quarantine_file"] is False
    assert upgrade_off["quarantine_file"] is False
    assert not any(
        "候选插件集合合规影子检查告警" in msg for msg in upgrade_off["warnings"]
    )
    assert any(
        "候选插件集合合规影子检查告警（shadow）" in msg and "BASE-S05" in msg
        for msg in upgrade_shadow["warnings"]
    )


@pytest.mark.asyncio
async def test_real_host_dependencies_startup_rebuild_and_local_dev_with_wheel_only(
    isolated_app_paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """带真实宿主依赖（含仅发 sdist 的 pyautogui）验空目录首启、插件重建、本地开发插件与外部 sdist 拒绝。"""
    import tarfile

    from app.core.i18n import I18n
    from app.core.plugin.manager import _PluginManager
    from app.models.config import PluginRecord, PluginRegistryCollection
    from app.plugin.errors import PluginError
    from app.plugin.runtime import discover
    from app.plugin.types import PluginState
    from app.plugin.uv import environment, ops, precheck

    # 明确使用真实宿主依赖，不把 host_dependencies / host_constraints mock 成空列表。
    real_deps = precheck.host_dependencies()
    real_pins = precheck.host_constraints()
    assert len(real_deps) > 0
    assert any(pin.startswith("pyautogui==") for pin in real_pins)

    config = isolated_app_paths
    monkeypatch.setenv("AUTO_MAS_ENV", "production")
    monkeypatch.setattr(config, "VERSION", "v5.10.0-beta.2")
    monkeypatch.setattr(precheck, "candidates", lambda: ["https://offline.test/simple"])
    base_sys_path = list(sys.path)
    monkeypatch.setattr(I18n, "_plugin_sources", dict(I18n._plugin_sources))

    links = tmp_path / "offline_links"
    links.mkdir()

    # 模拟官方 PyPI 上 PyAutoGUI 只有 sdist、没有 wheel 的真实索引环境。
    pyautogui_pin = next(pin for pin in real_pins if pin.startswith("pyautogui=="))
    pyautogui_ver = pyautogui_pin.split("==", 1)[1]
    pygui_sdist = tmp_path / "sdist_pygui" / f"PyAutoGUI-{pyautogui_ver}"
    pygui_sdist.mkdir(parents=True)
    (pygui_sdist / "PKG-INFO").write_text(
        f"Metadata-Version: 2.1\nName: PyAutoGUI\nVersion: {pyautogui_ver}\n",
        encoding="utf-8",
    )
    (pygui_sdist / "setup.py").write_text("raise RuntimeError('must not build')\n")
    with tarfile.open(links / f"PyAutoGUI-{pyautogui_ver}.tar.gz", "w:gz") as tf:
        tf.add(pygui_sdist, arcname=pygui_sdist.name)

    ext_whl = links / "real_host_ext-1.0.0-py3-none-any.whl"
    with zipfile.ZipFile(ext_whl, "w") as zf:
        zf.writestr("real_host_ext/__init__.py", "VERSION = '1.0.0'\n")
        zf.writestr(
            "real_host_ext-1.0.0.dist-info/METADATA",
            "Metadata-Version: 2.1\nName: real-host-ext\nVersion: 1.0.0\n",
        )
        zf.writestr(
            "real_host_ext-1.0.0.dist-info/WHEEL",
            "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        write_record(zf, "real_host_ext-1.0.0.dist-info")

    ok_code = (
        "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
        "__all__ = ['PLUGIN', 'PLUGIN_API_VERSION']\n"
        "class Demo(BasePlugin):\n"
        "    async def on_enable(self):\n"
        "        self.started = True\n"
        "PLUGIN = Demo\n"
    )
    p_old_src = _make_plugin(
        tmp_path / "p_old",
        plugin_id="real_host_plug",
        pkg_name="real_host_plug",
        init_code=ok_code,
    )
    w_plug_old = _pack_wheel(
        p_old_src,
        links / "automas_real_host_plug-0.1.0-py3-none-any.whl",
        plugin_id="real_host_plug",
        pkg_name="real_host_plug",
        version="0.1.0",
        requires=("auto-mas-core>=4,<5",),
    )
    p_new_src = _make_plugin(
        tmp_path / "p_new",
        plugin_id="real_host_plug",
        pkg_name="real_host_plug",
        init_code=ok_code,
    )
    _pack_wheel(
        p_new_src,
        links / "automas_real_host_plug-0.2.0-py3-none-any.whl",
        plugin_id="real_host_plug",
        pkg_name="real_host_plug",
        version="0.2.0",
        requires=("auto-mas-core>=5,<6", "real-host-ext==1.0.0"),
    )

    sdist_marker = tmp_path / "new_ext_sdist_ran.txt"
    new_sdist_src = tmp_path / "new_sdist_src" / "new_ext_sdist-1.0.0"
    new_sdist_src.mkdir(parents=True)
    (new_sdist_src / "setup.py").write_text(
        f"from pathlib import Path\nPath({str(sdist_marker)!r}).write_text('RAN')\n",
        encoding="utf-8",
    )
    (new_sdist_src / "PKG-INFO").write_text(
        "Metadata-Version: 2.1\nName: new-ext-sdist\nVersion: 1.0.0\n",
        encoding="utf-8",
    )
    with tarfile.open(links / "new_ext_sdist-1.0.0.tar.gz", "w:gz") as tf:
        tf.add(new_sdist_src, arcname=new_sdist_src.name)

    sdist_plug_src = _make_plugin(
        tmp_path / "sdist_plug",
        plugin_id="real_sdist_plug",
        pkg_name="real_sdist_plug",
        init_code=ok_code,
    )
    _pack_wheel(
        sdist_plug_src,
        links / "automas_real_sdist_plug-0.1.0-py3-none-any.whl",
        plugin_id="real_sdist_plug",
        pkg_name="real_sdist_plug",
        version="0.1.0",
        requires=("auto-mas-core>=5,<6", "new-ext-sdist==1.0.0"),
    )

    execute = precheck.ProcessRunner.run_process

    async def offline(*args, **kwargs):
        args = list(args)
        if "--index-url" in args:
            index = args.index("--index-url")
            args[index : index + 2] = ["--no-index", "--find-links", str(links)]
        return await execute(*args, **kwargs)

    monkeypatch.setattr(precheck.ProcessRunner, "run_process", offline)

    # 1. 空插件目录首次启动（无 environment.json）：off 与 enforce-new 均必须正常启动，不因 pyautogui 缺 wheel 卡死。
    for mode in ("off", "enforce-new"):
        run_root = tmp_path / f"empty_boot_{mode}"
        (run_root / "config").mkdir(parents=True, exist_ok=True)
        (run_root / "plugins").mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(config, "config_path", run_root / "config")
        monkeypatch.setattr(config, "plugins_path", run_root / "plugins")
        monkeypatch.setattr(sys, "path", list(base_sys_path))
        if mode == "off":
            monkeypatch.delenv("AUTO_MAS_PLUGIN_MARKET_COMPLIANCE", raising=False)
        else:
            monkeypatch.setenv("AUTO_MAS_PLUGIN_MARKET_COMPLIANCE", mode)
        registry = PluginRegistryCollection.build([PluginRecord])
        await registry.activate()
        monkeypatch.setattr(config, "plugin_registry", registry)
        mgr = _PluginManager()
        try:
            await mgr.initialize()
            assert mgr.initialized is True
            assert (ops.site_dir(activate=False).parent / "environment.json").is_file()
        finally:
            await mgr.shutdown()

    # 2. 带真实宿主依赖的插件环境重建（0.1.0 -> 0.2.0 + 外部 wheel 依赖）。
    rebuild_root = tmp_path / "real_host_rebuild"
    (rebuild_root / "config").mkdir(parents=True, exist_ok=True)
    (rebuild_root / "plugins").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "config_path", rebuild_root / "config")
    monkeypatch.setattr(config, "plugins_path", rebuild_root / "plugins")
    monkeypatch.setattr(sys, "path", list(base_sys_path))
    monkeypatch.setenv("AUTO_MAS_PLUGIN_MARKET_COMPLIANCE", "enforce-new")
    reg_rb = PluginRegistryCollection.build([PluginRecord])
    await reg_rb.activate()
    monkeypatch.setattr(config, "plugin_registry", reg_rb)
    site_rb = ops.site_dir(activate=False)
    with zipfile.ZipFile(w_plug_old) as archive:
        archive.extractall(site_rb)
    await discover.refresh(installed_path=site_rb)
    rec = reg_rb.by_name("real_host_plug")
    assert rec is not None
    rec.info.enabled = True
    await rec.commit()
    mgr_rb = _PluginManager()
    try:
        await mgr_rb.initialize()
        assert mgr_rb.initialized is True
        rec = reg_rb.by_name("real_host_plug")
        assert rec is not None
        assert rec.info.version == "0.2.0"
        assert rec.info.state == PluginState.ENABLED
        dists = environment.distributions(site_rb)
        assert dists["automas-real-host-plug"].version == "0.2.0"
        assert dists["real-host-ext"].version == "1.0.0"
        assert "pyautogui" not in dists
    finally:
        await mgr_rb.shutdown()
        for mod in ("real_host_plug", "real_host_ext"):
            sys.modules.pop(mod, None)

    # 3. 显式本地开发插件 + 真实宿主依赖：求解通过且仅安装外部新增 wheel。
    local_dev = _make_plugin(
        tmp_path / "local_real_host_dev",
        plugin_id="local_real_dev",
        pkg_name="local_real_dev",
    )
    (local_dev / "pyproject.toml").write_text(
        "[project]\n"
        'name = "automas-local-real-dev"\n'
        'version = "0.1.0"\n'
        'keywords = ["auto-mas-plugin", "auto-mas-id:local_real_dev"]\n'
        'dependencies = ["auto-mas-core>=5,<6", "real-host-ext==1.0.0"]\n',
        encoding="utf-8",
    )
    dev_dest = tmp_path / "local_real_dest"
    dev_res = await precheck.resolve_environment(
        targets=[str(local_dev)],
        core_version="v5.10.0-beta.2",
        dependencies=real_deps,
        constraints=real_pins,
        destination=dev_dest,
    )
    assert dev_res.ok is True
    assert (dev_dest / "real_host_ext" / "__init__.py").is_file()

    # 4. 强门禁下外部新增 sdist 依赖（不在 Runtime 中）仍必须被 --only-binary :all: 拒绝且不执行 setup.py。
    monkeypatch.setenv("AUTO_MAS_PLUGIN_MARKET_COMPLIANCE", "enforce-new")
    with pytest.raises(PluginError):
        await ops.install(
            "automas-real-sdist-plug==0.1.0",
            plugin_name="real_sdist_plug",
            compliance_mode="enforce-new",
        )
    assert not sdist_marker.exists()


@pytest.mark.asyncio
async def test_corrupt_metadata_and_record_preserve_healthy_plugins_and_old_env(
    isolated_app_paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """已装与暂存的发行元数据损坏均只影响单包：健康插件照常启用，旧环境不被误替换。"""
    from loguru import logger as loguru_logger

    from app.core.i18n import I18n
    from app.core.plugin.manager import _PluginManager
    from app.models.config import PluginRecord, PluginRegistryCollection
    from app.plugin.errors import PluginError, PluginPrecheckError
    from app.plugin.runtime import discover
    from app.plugin.types import PluginState
    from app.plugin.uv import environment, ops, precheck

    config = isolated_app_paths
    monkeypatch.setenv("AUTO_MAS_ENV", "production")
    monkeypatch.setattr(config, "VERSION", "v5.10.0-beta.2")
    monkeypatch.setattr(precheck, "host_constraints", lambda: [])
    monkeypatch.setattr(precheck, "host_dependencies", lambda: [])
    monkeypatch.setattr(precheck, "candidates", lambda: ["https://offline.test/simple"])
    base_sys_path = list(sys.path)
    monkeypatch.setattr(I18n, "_plugin_sources", dict(I18n._plugin_sources))

    wheels = tmp_path / "wheels"
    wheels.mkdir()
    ok_code = (
        "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
        "__all__ = ['PLUGIN', 'PLUGIN_API_VERSION']\n"
        "class Demo(BasePlugin):\n"
        "    async def on_enable(self):\n"
        "        self.started = True\n"
        "PLUGIN = Demo\n"
    )

    def make_wheel(plugin_id: str, version: str, core: str = ">=5,<6") -> Path:
        src = _make_plugin(
            tmp_path / "src" / f"{plugin_id}_{version}",
            plugin_id=plugin_id,
            pkg_name=plugin_id,
            init_code=ok_code,
        )
        return _pack_wheel(
            src,
            wheels / f"automas_{plugin_id}-{version}-py3-none-any.whl",
            plugin_id=plugin_id,
            pkg_name=plugin_id,
            version=version,
            requires=(f"auto-mas-core{core}",),
        )

    w_bad_inst = make_wheel("meta_bad", "0.1.0", ">=5,<6")
    w_ok_inst = make_wheel("meta_ok", "0.1.0", ">=5,<6")
    w_sb_old = make_wheel("meta_staged_bad", "0.1.0", ">=4,<5")
    w_sg_old = make_wheel("meta_staged_ok", "0.1.0", ">=4,<5")
    make_wheel("meta_staged_bad", "0.2.0", ">=5,<6")
    make_wheel("meta_staged_ok", "0.2.0", ">=5,<6")

    execute = precheck.ProcessRunner.run_process

    async def offline(*args, **kwargs):
        args = list(args)
        if "--index-url" in args:
            index = args.index("--index-url")
            args[index : index + 2] = ["--no-index", "--find-links", str(wheels)]
        return await execute(*args, **kwargs)

    monkeypatch.setattr(precheck.ProcessRunner, "run_process", offline)

    # 1. 已装包 METADATA 无法解码，或首启时版本值非法：
    #    在 off / shadow / enforce-new 三档下均不抛 UnicodeDecodeError / InvalidRequirement，
    #    健康插件 meta_ok 正常启用，且旧环境 sentinel 不被误替换；无环境指纹首启同样不卡死。
    for bad_kind in ("METADATA", "INVALID_VERSION_NO_FP"):
        results: dict[str, dict[str, object]] = {}
        write_fp = bad_kind != "INVALID_VERSION_NO_FP"
        for mode in ("off", "shadow", "enforce-new"):
            run_root = tmp_path / f"inst_{bad_kind}_{mode}"
            (run_root / "config").mkdir(parents=True, exist_ok=True)
            (run_root / "plugins").mkdir(parents=True, exist_ok=True)
            monkeypatch.setattr(config, "config_path", run_root / "config")
            monkeypatch.setattr(config, "plugins_path", run_root / "plugins")
            monkeypatch.setattr(sys, "path", list(base_sys_path))
            if mode == "off":
                monkeypatch.delenv("AUTO_MAS_PLUGIN_MARKET_COMPLIANCE", raising=False)
            else:
                monkeypatch.setenv("AUTO_MAS_PLUGIN_MARKET_COMPLIANCE", mode)

            reg = PluginRegistryCollection.build([PluginRecord])
            await reg.activate()
            monkeypatch.setattr(config, "plugin_registry", reg)
            site = ops.site_dir(activate=False)
            for whl in (w_bad_inst, w_ok_inst):
                with zipfile.ZipFile(whl) as archive:
                    archive.extractall(site)
            await discover.refresh(installed_path=site)
            for name in ("meta_bad", "meta_ok"):
                rec = reg.by_name(name)
                assert rec is not None
                rec.info.enabled = True
                await rec.commit()
            if write_fp:
                targets = precheck.plugin_targets(
                    list(reg.values()), installed_path=site
                )
                fp = environment.environment_fingerprint(site, targets=targets, pins=[])
                environment.write_environment_fingerprint(site, fp)
            sentinel = site / "keep_old_env.marker"
            sentinel.write_text("intact", encoding="utf-8")

            if bad_kind == "METADATA":
                corrupt_target = next(
                    site.glob(f"automas_meta_bad-*.dist-info/{bad_kind}")
                )
                corrupt_target.write_bytes(b"\xff\xfe\x80\x81")
            else:
                meta_file = next(site.glob("automas_meta_bad-*.dist-info/METADATA"))
                text = meta_file.read_text(encoding="utf-8")
                meta_file.write_text(
                    text.replace("Version: 0.1.0", "Version: not a version!"),
                    encoding="utf-8",
                )

            warnings: list[str] = []
            sink_id = loguru_logger.add(
                warnings.append, level="WARNING", format="{message}"
            )
            mgr = _PluginManager()
            try:
                await mgr.initialize()
                results[mode] = {
                    "initialized": mgr.initialized,
                    "sentinel": sentinel.is_file(),
                    "ok_state": reg.by_name("meta_ok").info.state,
                    "bad_state": reg.by_name("meta_bad").info.state,
                    "quarantine_file": (site.parent / "quarantined.json").exists(),
                    "warnings": warnings,
                }
            finally:
                loguru_logger.remove(sink_id)
                await mgr.shutdown()
                for mod in ("meta_bad", "meta_ok"):
                    sys.modules.pop(mod, None)

        assert results["off"]["initialized"] is True
        assert results["shadow"]["initialized"] is True
        assert results["enforce-new"]["initialized"] is True
        if write_fp:
            assert results["off"]["sentinel"] is True
            assert results["shadow"]["sentinel"] is True
            assert results["enforce-new"]["sentinel"] is True
        assert results["off"]["ok_state"] == PluginState.ENABLED
        assert results["shadow"]["ok_state"] == PluginState.ENABLED
        assert results["enforce-new"]["ok_state"] == PluginState.ENABLED
        assert results["shadow"]["bad_state"] == results["off"]["bad_state"]
        if write_fp:
            assert results["enforce-new"]["bad_state"] == PluginState.UNLOADED
            assert any(
                "meta_bad" in msg and "shadow 模式仅记录告警，不阻断加载" in msg
                for msg in results["shadow"]["warnings"]
            )
        assert results["off"]["quarantine_file"] is False
        assert results["shadow"]["quarantine_file"] is False

    # 2. 暂存候选的 METADATA 损坏：
    #    - ops.install：off/shadow 均拒绝且保留旧环境（shadow 多诊断日志），enforce-new 抛 PluginPrecheckError 并保留旧环境；
    #    - prepare_environment (enforce-new)：仅隔离损坏候选，健康同级插件照常升级启用。
    monkeypatch.delenv("AUTO_MAS_PLUGIN_MARKET_COMPLIANCE", raising=False)
    real_scan = environment.scan_distributions

    def corrupt_staged_meta_then_scan(directory: Path):
        if directory.parent.name.startswith((".prepare-", ".install-")):
            for meta_file in directory.glob(
                "automas_meta_staged_bad-0.2.0.dist-info/METADATA"
            ):
                # 解除 Windows uv 缓存硬链接后再写入损坏字节，避免污染缓存原文件。
                meta_file.unlink()
                meta_file.write_bytes(b"\xff\xfe\x80\x81")
        return real_scan(directory)

    monkeypatch.setattr(
        environment, "scan_distributions", corrupt_staged_meta_then_scan
    )
    try:
        for mode in ("off", "shadow", "enforce-new"):
            inst_root = tmp_path / f"staged_meta_install_{mode}"
            (inst_root / "config").mkdir(parents=True, exist_ok=True)
            (inst_root / "plugins").mkdir(parents=True, exist_ok=True)
            monkeypatch.setattr(config, "config_path", inst_root / "config")
            monkeypatch.setattr(config, "plugins_path", inst_root / "plugins")
            reg_i = PluginRegistryCollection.build([PluginRecord])
            await reg_i.activate()
            monkeypatch.setattr(config, "plugin_registry", reg_i)
            inst_site = ops.site_dir(activate=False)
            with zipfile.ZipFile(w_ok_inst) as archive:
                archive.extractall(inst_site)
            sentinel = inst_site / "old_env_untouched.marker"
            sentinel.write_text("keep", encoding="utf-8")

            warnings = []
            sink_id = loguru_logger.add(
                warnings.append, level="WARNING", format="{message}"
            )
            try:
                expected_exc = (
                    PluginPrecheckError if mode == "enforce-new" else PluginError
                )
                with pytest.raises(expected_exc) as exc_info:
                    await ops.install(
                        "automas-meta-staged-bad==0.2.0",
                        plugin_name="meta_staged_bad",
                        compliance_mode=None if mode == "off" else mode,
                    )
                if mode == "enforce-new":
                    assert "automas-meta-staged-bad" in exc_info.value.payload.get(
                        "blockedPackages", ()
                    )
                if mode == "shadow":
                    assert any(
                        "automas-meta-staged-bad" in msg
                        and "shadow 模式仅记录告警，不阻断" in msg
                        for msg in warnings
                    )
                assert sentinel.is_file()
                assert set(real_scan(inst_site)[0]) == {"automas-meta-ok"}
            finally:
                loguru_logger.remove(sink_id)

        # 启动重建遇到暂存 METADATA 损坏：
        # - off 与 shadow 取消切换并保留旧环境继续启动（不抛缺少发行包中断后端），shadow 仅多记诊断告警；
        # - enforce-new 仅隔离损坏候选，健康插件 meta_staged_ok 升至 0.2.0 启用。
        startup_results: dict[str, dict[str, object]] = {}
        for mode in ("off", "shadow", "enforce-new"):
            up_root = tmp_path / f"staged_meta_startup_{mode}"
            (up_root / "config").mkdir(parents=True, exist_ok=True)
            (up_root / "plugins").mkdir(parents=True, exist_ok=True)
            monkeypatch.setattr(config, "config_path", up_root / "config")
            monkeypatch.setattr(config, "plugins_path", up_root / "plugins")
            monkeypatch.setattr(sys, "path", list(base_sys_path))
            if mode == "off":
                monkeypatch.delenv("AUTO_MAS_PLUGIN_MARKET_COMPLIANCE", raising=False)
            else:
                monkeypatch.setenv("AUTO_MAS_PLUGIN_MARKET_COMPLIANCE", mode)
            reg_u = PluginRegistryCollection.build([PluginRecord])
            await reg_u.activate()
            monkeypatch.setattr(config, "plugin_registry", reg_u)
            up_site = ops.site_dir(activate=False)
            for whl in (w_sb_old, w_sg_old):
                with zipfile.ZipFile(whl) as archive:
                    archive.extractall(up_site)
            await discover.refresh(installed_path=up_site)
            for name in ("meta_staged_bad", "meta_staged_ok"):
                rec = reg_u.by_name(name)
                assert rec is not None
                rec.info.enabled = True
                await rec.commit()
            keep_marker = up_site / "old_env_kept.marker"
            keep_marker.write_text("keep", encoding="utf-8")

            warnings = []
            sink_id = loguru_logger.add(
                warnings.append, level="WARNING", format="{message}"
            )
            mgr_u = _PluginManager()
            try:
                await mgr_u.initialize()
                startup_results[mode] = {
                    "initialized": mgr_u.initialized,
                    "keep_marker": keep_marker.is_file(),
                    "installed": {
                        k: d.version for k, d in real_scan(up_site)[0].items()
                    },
                    "ok_ver": reg_u.by_name("meta_staged_ok").info.version,
                    "ok_state": reg_u.by_name("meta_staged_ok").info.state,
                    "bad_state": reg_u.by_name("meta_staged_bad").info.state,
                    "quarantine": sorted(environment.read_quarantine(up_site) or set()),
                    "quarantine_file": (up_site.parent / "quarantined.json").exists(),
                    "warnings": warnings,
                }
            finally:
                loguru_logger.remove(sink_id)
                await mgr_u.shutdown()
                for mod in ("meta_staged_bad", "meta_staged_ok"):
                    sys.modules.pop(mod, None)

        assert startup_results["off"]["initialized"] is True
        assert startup_results["shadow"]["initialized"] is True
        assert startup_results["off"]["keep_marker"] is True
        assert startup_results["shadow"]["keep_marker"] is True
        assert (
            startup_results["shadow"]["installed"]
            == startup_results["off"]["installed"]
            == {"automas-meta-staged-bad": "0.1.0", "automas-meta-staged-ok": "0.1.0"}
        )
        assert (
            startup_results["shadow"]["ok_state"] == startup_results["off"]["ok_state"]
        )
        assert (
            startup_results["shadow"]["bad_state"]
            == startup_results["off"]["bad_state"]
        )
        assert startup_results["off"]["quarantine_file"] is False
        assert startup_results["shadow"]["quarantine_file"] is False
        assert any(
            "automas-meta-staged-bad" in msg and "shadow 模式仅记录告警，不阻断" in msg
            for msg in startup_results["shadow"]["warnings"]
        )

        assert startup_results["enforce-new"]["initialized"] is True
        assert startup_results["enforce-new"]["ok_ver"] == "0.2.0"
        assert startup_results["enforce-new"]["ok_state"] == PluginState.ENABLED
        assert startup_results["enforce-new"]["quarantine"] == [
            "automas-meta-staged-bad"
        ]
        assert startup_results["enforce-new"]["installed"] == {
            "automas-meta-staged-ok": "0.2.0"
        }
    finally:
        monkeypatch.setattr(environment, "scan_distributions", real_scan)


@pytest.mark.asyncio
async def test_core_upgrade_precheck_across_python_patch_under_enforce_new(
    isolated_app_paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """强门禁下 MAS 自身跨 Python 补丁版本升级预检：消费目标 uv.lock 宿主元数据，不误报插件冲突且不放宽外部 wheel-only。"""
    import tarfile

    from app.models.config import PluginRecord, PluginRegistryCollection
    from app.plugin.errors import PluginPrecheckError
    from app.plugin.runtime import discover
    from app.plugin.uv import ops, precheck

    config = isolated_app_paths
    monkeypatch.setenv("AUTO_MAS_ENV", "production")
    monkeypatch.setenv("AUTO_MAS_PLUGIN_MARKET_COMPLIANCE", "enforce-new")
    monkeypatch.setattr(precheck, "candidates", lambda: ["https://offline.test/simple"])

    proj_text = (config.source_path / "pyproject.toml").read_text(encoding="utf-8")
    lock_text = (config.source_path / "uv.lock").read_text(encoding="utf-8")
    target_py = "3.12.17" if sys.version_info[:3] != (3, 12, 17) else "3.12.18"
    locked_deps = await precheck.locked_dependencies(
        project=proj_text, lockfile=lock_text, python_version=target_py
    )
    assert any(dep.startswith("pyautogui==") for dep in locked_deps)

    links = tmp_path / "offline_links"
    links.mkdir()
    pygui_ver = next(dep for dep in locked_deps if dep.startswith("pyautogui==")).split(
        "==", 1
    )[1]
    pygui_sdist = tmp_path / "sdist_pygui" / f"PyAutoGUI-{pygui_ver}"
    pygui_sdist.mkdir(parents=True)
    (pygui_sdist / "PKG-INFO").write_text(
        f"Metadata-Version: 2.1\nName: PyAutoGUI\nVersion: {pygui_ver}\n",
        encoding="utf-8",
    )
    (pygui_sdist / "setup.py").write_text("raise RuntimeError('must not build')\n")
    with tarfile.open(links / f"PyAutoGUI-{pygui_ver}.tar.gz", "w:gz") as tf:
        tf.add(pygui_sdist, arcname=pygui_sdist.name)

    ext_sdist = tmp_path / "sdist_ext" / "third_party_sdist_only-1.0.0"
    ext_sdist.mkdir(parents=True)
    (ext_sdist / "PKG-INFO").write_text(
        "Metadata-Version: 2.1\nName: third-party-sdist-only\nVersion: 1.0.0\n",
        encoding="utf-8",
    )
    (ext_sdist / "setup.py").write_text("raise RuntimeError('must not build')\n")
    with tarfile.open(links / "third_party_sdist_only-1.0.0.tar.gz", "w:gz") as tf:
        tf.add(ext_sdist, arcname=ext_sdist.name)

    ok_proj = _make_plugin(
        tmp_path / "ok_plug", plugin_id="bump_ok", pkg_name="bump_ok"
    )
    w_ok = _pack_wheel(
        ok_proj,
        links / "automas_bump_ok-0.1.0-py3-none-any.whl",
        plugin_id="bump_ok",
        pkg_name="bump_ok",
        version="0.1.0",
        requires=("auto-mas-core>=5,<6",),
    )

    sdist_proj = _make_plugin(
        tmp_path / "sdist_plug", plugin_id="bump_sdist", pkg_name="bump_sdist"
    )
    w_sdist = _pack_wheel(
        sdist_proj,
        links / "automas_bump_sdist-0.1.0-py3-none-any.whl",
        plugin_id="bump_sdist",
        pkg_name="bump_sdist",
        version="0.1.0",
        requires=("auto-mas-core>=5,<6", "third-party-sdist-only==1.0.0"),
    )

    execute = precheck.ProcessRunner.run_process

    async def offline(*args, **kwargs):
        args = list(args)
        if "--index-url" in args:
            index = args.index("--index-url")
            args[index : index + 2] = ["--no-index", "--find-links", str(links)]
        return await execute(*args, **kwargs)

    monkeypatch.setattr(precheck.ProcessRunner, "run_process", offline)

    # 1. 空插件列表 + 跨 Python 补丁版本：不得误报插件冲突。
    assert (
        await precheck.precheck_core_bump(
            "v5.10.0-beta.2",
            plugins=[],
            dependencies=locked_deps,
            python_version=target_py,
            lockfile=lock_text,
        )
        == []
    )
    assert (
        await precheck.precheck_core_bump(
            "v5.10.0-beta.2",
            plugins=[],
            dependencies=locked_deps,
            python_version=target_py,
        )
        == []
    )

    # 2. 已装兼容插件 + 提供目标 uv.lock：跨 Python 补丁版本预检通过（消费目标 lockfile 宿主元数据）。
    reg = PluginRegistryCollection.build([PluginRecord])
    await reg.activate()
    monkeypatch.setattr(config, "plugin_registry", reg)
    site = ops.site_dir(activate=False)
    with zipfile.ZipFile(w_ok) as archive:
        archive.extractall(site)
    await discover.refresh(installed_path=site)
    monkeypatch.setattr(
        precheck.importlib_metadata,
        "version",
        lambda pkg: (
            "0.1.0" if pkg in {"automas-bump-ok", "automas-bump-sdist"} else "0.0.0"
        ),
    )
    assert (
        await precheck.precheck_core_bump(
            "v5.10.0-beta.2",
            plugins=list(reg.values()),
            dependencies=locked_deps,
            python_version=target_py,
            lockfile=lock_text,
        )
        == []
    )

    # 3. 未提供目标 lockfile 时，查不到目标 Python 的宿主 sdist 元数据必须报检查未完成，不得误报插件冲突。
    with pytest.raises(PluginPrecheckError):
        await precheck.precheck_core_bump(
            "v5.10.0-beta.2",
            plugins=list(reg.values()),
            dependencies=locked_deps,
            python_version=target_py,
        )

    # 4. 第三方插件自身依赖 sdist-only 包时，即便提供目标 uv.lock，强门禁仍不放宽第三方 wheel-only 要求。
    with zipfile.ZipFile(w_sdist) as archive:
        archive.extractall(site)
    await discover.refresh(installed_path=site)
    conflicts = await precheck.precheck_core_bump(
        "v5.10.0-beta.2",
        plugins=list(reg.values()),
        dependencies=locked_deps,
        python_version=target_py,
        lockfile=lock_text,
    )
    assert conflicts != []


@pytest.mark.asyncio
async def test_staged_record_integrity_across_all_three_entries(
    isolated_app_paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """文件缺失或 RECORD 字段损坏在等待重启、市场热安装、启动重建三入口均拒绝换入坏目录并保留旧插件启用。"""
    from loguru import logger as loguru_logger

    from app.config import config_manager
    from app.core.i18n import I18n
    from app.core.plugin.manager import _PluginManager
    from app.models.config import PluginRecord, PluginRegistryCollection
    from app.plugin.errors import PluginError
    from app.plugin.runtime import discover
    from app.plugin.types import PluginState
    from app.plugin.uv import environment, ops, precheck

    config = isolated_app_paths
    monkeypatch.setenv("AUTO_MAS_ENV", "production")
    monkeypatch.setattr(config, "VERSION", "v5.10.0-beta.2")
    monkeypatch.setattr(precheck, "host_constraints", lambda: [])
    monkeypatch.setattr(precheck, "host_dependencies", lambda: [])
    monkeypatch.setattr(precheck, "candidates", lambda: ["https://offline.test/simple"])
    base_sys_path = list(sys.path)
    monkeypatch.setattr(I18n, "_plugin_sources", dict(I18n._plugin_sources))

    wheels = tmp_path / "wheels"
    wheels.mkdir()
    ok_code = (
        "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
        "__all__ = ['PLUGIN', 'PLUGIN_API_VERSION']\n"
        "class Demo(BasePlugin):\n"
        "    async def on_enable(self):\n"
        "        self.started = True\n"
        "PLUGIN = Demo\n"
    )

    def make_plain_wheel(pkg: str, version: str) -> Path:
        safe = pkg.replace("-", "_")
        whl = wheels / f"{safe}-{version}-py3-none-any.whl"
        with zipfile.ZipFile(whl, "w") as archive:
            archive.writestr(f"{safe}/__init__.py", f"VERSION = {version!r}\n")
            archive.writestr(
                f"{safe}-{version}.dist-info/METADATA",
                f"Metadata-Version: 2.1\nName: {pkg}\nVersion: {version}\n",
            )
            archive.writestr(
                f"{safe}-{version}.dist-info/WHEEL",
                "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
            )
            write_record(archive, f"{safe}-{version}.dist-info")
        return whl

    def make_wheel(
        plugin_id: str, version: str = "0.1.0", requires: tuple[str, ...] = ()
    ) -> Path:
        src = _make_plugin(
            tmp_path / "src" / f"{plugin_id}_{version}",
            plugin_id=plugin_id,
            pkg_name=plugin_id,
            init_code=ok_code,
        )
        return _pack_wheel(
            src,
            wheels / f"automas_{plugin_id}-{version}-py3-none-any.whl",
            plugin_id=plugin_id,
            pkg_name=plugin_id,
            version=version,
            requires=("auto-mas-core>=5,<6", *requires),
        )

    w_shared_1 = make_plain_wheel("rec-shared", "1.0.0")
    make_plain_wheel("rec-shared", "2.0.0")
    w_a = make_wheel("rec_a", "0.1.0", requires=("rec-shared>=1.0.0",))
    make_wheel("rec_b", "0.1.0", requires=("rec-shared==2.0.0",))

    execute = precheck.ProcessRunner.run_process

    async def offline(*args, **kwargs):
        args = list(args)
        if "--index-url" in args:
            index = args.index("--index-url")
            args[index : index + 2] = ["--no-index", "--find-links", str(wheels)]
        return await execute(*args, **kwargs)

    monkeypatch.setattr(precheck.ProcessRunner, "run_process", offline)

    def damage_package(directory: Path, pkg_mod: str, damage: str) -> None:
        if damage == "missing_file":
            entry = directory / pkg_mod / "__init__.py"
            if entry.is_file():
                entry.unlink()
        elif damage == "malformed_record":
            for rec_file in directory.glob(f"automas_{pkg_mod}-*.dist-info/RECORD"):
                lines = rec_file.read_text(encoding="utf-8").splitlines()
                updated = []
                for idx, line in enumerate(lines):
                    if idx == 0:
                        parts = line.split(",")
                        parts = (parts + ["", "", ""])[:3]
                        parts[2] = "not-an-int"
                        updated.append(",".join(parts))
                    else:
                        updated.append(line)
                # 先删硬链接再重写，避免污染 uv 全局缓存。
                rec_file.unlink()
                rec_file.write_text("\n".join(updated) + "\n", encoding="utf-8")
        else:
            raise AssertionError(f"unknown damage: {damage}")

    real_scan = environment.scan_distributions

    # 候选进入等待重启后缺失文件时，接管要失败并恢复原环境。
    run_root = tmp_path / "rec_pending"
    (run_root / "config").mkdir(parents=True, exist_ok=True)
    (run_root / "plugins").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "config_path", run_root / "config")
    monkeypatch.setattr(config, "plugins_path", run_root / "plugins")
    monkeypatch.setattr(sys, "path", list(base_sys_path))
    monkeypatch.delenv("AUTO_MAS_PLUGIN_MARKET_COMPLIANCE", raising=False)

    registry_path = run_root / "config" / "plugins.yaml"
    reg1 = PluginRegistryCollection.build([PluginRecord], file=registry_path)
    await reg1.activate()
    monkeypatch.setattr(config, "plugin_registry", reg1)
    site = ops.site_dir()
    for whl in (w_a, w_shared_1):
        with zipfile.ZipFile(whl) as archive:
            archive.extractall(site)
    await discover.refresh(installed_path=site)
    rec_a = reg1.by_name("rec_a")
    assert rec_a is not None
    rec_a.info.enabled = True
    await rec_a.commit()
    await config_manager.flush()
    targets = precheck.plugin_targets(list(reg1.values()), installed_path=site)
    fp = environment.environment_fingerprint(site, targets=targets, pins=[])
    environment.write_environment_fingerprint(site, fp)
    sentinel = site / "online_rec_a.marker"
    sentinel.write_text("keep", encoding="utf-8")

    restart_needed = await ops.install(
        "automas-rec-b==0.1.0",
        plugin_name="rec_b",
        has_shared_environment_readers=lambda: True,
    )
    assert restart_needed is True
    pending = site.with_suffix(".pending")
    damage_package(pending, "rec_b", "missing_file")

    await config_manager.flush()
    config_manager.unregister_root(reg1)
    reg2 = PluginRegistryCollection.build([PluginRecord], file=registry_path)
    await reg2.activate()
    monkeypatch.setattr(config, "plugin_registry", reg2)
    mgr = _PluginManager()
    try:
        await mgr.initialize()
        assert mgr.initialized is True
        assert sentinel.is_file()
        assert set(real_scan(site)[0]) == {"automas-rec-a", "rec-shared"}
        assert real_scan(site)[0]["rec-shared"].version == "1.0.0"
        assert not (site / "rec_b").exists()
        assert not site.with_suffix(".previous").exists()
        assert reg2.by_name("rec_a").info.state == PluginState.ENABLED
        inst_after = environment.read_installation()
        assert inst_after is not None and inst_after.progress.state == "failed"
    finally:
        await mgr.shutdown()
        config_manager.unregister_root(reg2)
        for mod in ("rec_a", "rec_b", "rec_shared"):
            sys.modules.pop(mod, None)

    # 热安装和启动重建都应拒绝完整性受损的候选。
    for entry_kind, damage, mode in (
        ("hot_install", "malformed_record", "shadow"),
        ("startup_rebuild", "missing_file", "off"),
    ):
        prefix = ".install-" if entry_kind == "hot_install" else ".prepare-"
        target_mod = "rec_b" if entry_kind == "hot_install" else "rec_a"

        def hook_damage(
            directory: Path,
            _prefix: str = prefix,
            _mod: str = target_mod,
            _damage: str = damage,
        ):
            if directory.parent.name.startswith(_prefix):
                damage_package(directory, _mod, _damage)
            return real_scan(directory)

        monkeypatch.setattr(environment, "scan_distributions", hook_damage)
        try:
            run_root = tmp_path / f"rec_{entry_kind}_{damage}_{mode}"
            (run_root / "config").mkdir(parents=True, exist_ok=True)
            (run_root / "plugins").mkdir(parents=True, exist_ok=True)
            monkeypatch.setattr(config, "config_path", run_root / "config")
            monkeypatch.setattr(config, "plugins_path", run_root / "plugins")
            monkeypatch.setattr(sys, "path", list(base_sys_path))
            if mode == "off":
                monkeypatch.delenv("AUTO_MAS_PLUGIN_MARKET_COMPLIANCE", raising=False)
            else:
                monkeypatch.setenv("AUTO_MAS_PLUGIN_MARKET_COMPLIANCE", mode)

            reg = PluginRegistryCollection.build([PluginRecord])
            await reg.activate()
            monkeypatch.setattr(config, "plugin_registry", reg)
            site = ops.site_dir(activate=entry_kind == "hot_install")
            for whl in (w_a, w_shared_1):
                with zipfile.ZipFile(whl) as archive:
                    archive.extractall(site)
            await discover.refresh(installed_path=site)
            rec_a = reg.by_name("rec_a")
            assert rec_a is not None
            rec_a.info.enabled = True
            await rec_a.commit()
            sentinel = site / "online_rec_a.marker"
            sentinel.write_text("keep", encoding="utf-8")

            if entry_kind == "hot_install":
                targets = precheck.plugin_targets(
                    list(reg.values()), installed_path=site
                )
                fp = environment.environment_fingerprint(site, targets=targets, pins=[])
                environment.write_environment_fingerprint(site, fp)
                warnings: list[str] = []
                sink_id = loguru_logger.add(
                    warnings.append, level="WARNING", format="{message}"
                )
                try:
                    with pytest.raises(PluginError):
                        await ops.install(
                            "automas-rec-b==0.1.0",
                            plugin_name="rec_b",
                            compliance_mode=None if mode == "off" else mode,
                        )
                    if mode == "shadow":
                        assert any(
                            "automas-rec-b" in msg
                            and "shadow 模式仅记录告警，不阻断" in msg
                            for msg in warnings
                        )
                finally:
                    loguru_logger.remove(sink_id)
                assert sentinel.is_file()
                assert set(real_scan(site)[0]) == {
                    "automas-rec-a",
                    "rec-shared",
                }
                assert (site / "rec_a" / "__init__.py").is_file()
                assert not (site / "rec_b").exists()
                inst_rec = environment.read_installation()
                assert inst_rec is None or inst_rec.progress.state != "succeeded"

            # 启动重建直接通过完整 initialize 触发；热安装失败后也验证旧环境可完整启动。
            mgr = _PluginManager()
            try:
                await mgr.initialize()
                assert mgr.initialized is True
                assert sentinel.is_file()
                assert (site / "rec_a" / "__init__.py").is_file()
                assert not site.with_suffix(".previous").exists()
                assert reg.by_name("rec_a").info.state == PluginState.ENABLED
            finally:
                await mgr.shutdown()
                for mod in ("rec_a", "rec_b", "rec_shared"):
                    sys.modules.pop(mod, None)
        finally:
            monkeypatch.setattr(environment, "scan_distributions", real_scan)

    # 已安装的坏包只影响自身，健康插件仍可启动。
    w_bad_rec = make_wheel("rec_bad", "0.1.0")
    run_root = tmp_path / "rec_installed_malformed"
    (run_root / "config").mkdir(parents=True, exist_ok=True)
    (run_root / "plugins").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "config_path", run_root / "config")
    monkeypatch.setattr(config, "plugins_path", run_root / "plugins")
    monkeypatch.setattr(sys, "path", list(base_sys_path))
    monkeypatch.setenv("AUTO_MAS_PLUGIN_MARKET_COMPLIANCE", "enforce-new")
    reg = PluginRegistryCollection.build([PluginRecord])
    await reg.activate()
    monkeypatch.setattr(config, "plugin_registry", reg)
    site = ops.site_dir(activate=False)
    for whl in (w_a, w_shared_1, w_bad_rec):
        with zipfile.ZipFile(whl) as archive:
            archive.extractall(site)
    await discover.refresh(installed_path=site)
    for name in ("rec_a", "rec_bad"):
        rec = reg.by_name(name)
        assert rec is not None
        rec.info.enabled = True
        await rec.commit()
    targets = precheck.plugin_targets(list(reg.values()), installed_path=site)
    fp = environment.environment_fingerprint(site, targets=targets, pins=[])
    environment.write_environment_fingerprint(site, fp)
    damage_package(site, "rec_bad", "malformed_record")
    mgr = _PluginManager()
    try:
        await mgr.initialize()
        assert reg.by_name("rec_a").info.state == PluginState.ENABLED
        assert reg.by_name("rec_bad").info.state == PluginState.UNLOADED
    finally:
        await mgr.shutdown()
        for mod in ("rec_a", "rec_bad", "rec_shared"):
            sys.modules.pop(mod, None)


@pytest.mark.asyncio
async def test_corrupt_local_source_fallback_wheel_cancels_rebuild_and_enables_source_and_peer(
    isolated_app_paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """本地源码插件健康但旧发行回退副本文件缺失时，重建前取消切换并保留现场，A 走源码、B 真实启用。"""
    from loguru import logger as loguru_logger

    from app.core.i18n import I18n
    from app.core.plugin.manager import _PluginManager
    from app.models.config import PluginRecord, PluginRegistryCollection
    from app.plugin.runtime import discover
    from app.plugin.types import PluginState
    from app.plugin.uv import ops, precheck

    config = isolated_app_paths
    monkeypatch.setenv("AUTO_MAS_ENV", "development")
    monkeypatch.setattr(config, "VERSION", "v5.10.0-beta.1")
    monkeypatch.setattr(precheck, "host_constraints", lambda: [])
    monkeypatch.setattr(precheck, "host_dependencies", lambda: [])
    monkeypatch.setattr(precheck, "candidates", lambda: ["https://offline.test/simple"])
    base_sys_path = list(sys.path)
    monkeypatch.setattr(I18n, "_plugin_sources", dict(I18n._plugin_sources))

    wheels = tmp_path / "wheels"
    wheels.mkdir()
    src_a_code = (
        "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
        "__all__ = ['PLUGIN', 'PLUGIN_API_VERSION']\n"
        "ORIGIN = 'local-source'\n"
        "class DemoA(BasePlugin):\n"
        "    async def on_enable(self):\n"
        "        self.origin = ORIGIN\n"
        "PLUGIN = DemoA\n"
    )
    whl_a_code = (
        "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
        "__all__ = ['PLUGIN', 'PLUGIN_API_VERSION']\n"
        "ORIGIN = 'old-wheel'\n"
        "class DemoA(BasePlugin):\n"
        "    async def on_enable(self):\n"
        "        self.origin = ORIGIN\n"
        "PLUGIN = DemoA\n"
    )
    peer_b_code = (
        "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
        "__all__ = ['PLUGIN', 'PLUGIN_API_VERSION']\n"
        "class DemoB(BasePlugin):\n"
        "    async def on_enable(self):\n"
        "        self.started = True\n"
        "PLUGIN = DemoB\n"
    )
    w_a_old = _pack_wheel(
        _make_plugin(
            tmp_path / "build_a_old",
            plugin_id="fb_local_a",
            pkg_name="fb_local_a",
            init_code=whl_a_code,
        ),
        wheels / "automas_fb_local_a-0.1.0-py3-none-any.whl",
        plugin_id="fb_local_a",
        pkg_name="fb_local_a",
        version="0.1.0",
        requires=("auto-mas-core>=5,<6",),
    )
    w_b = _pack_wheel(
        _make_plugin(
            tmp_path / "build_b",
            plugin_id="fb_peer_b",
            pkg_name="fb_peer_b",
            init_code=peer_b_code,
        ),
        wheels / "automas_fb_peer_b-0.1.0-py3-none-any.whl",
        plugin_id="fb_peer_b",
        pkg_name="fb_peer_b",
        version="0.1.0",
        requires=("auto-mas-core>=5,<6",),
    )

    execute = precheck.ProcessRunner.run_process

    async def offline(*args, **kwargs):
        args = list(args)
        if "--index-url" in args:
            index = args.index("--index-url")
            args[index : index + 2] = ["--no-index", "--find-links", str(wheels)]
        return await execute(*args, **kwargs)

    monkeypatch.setattr(precheck.ProcessRunner, "run_process", offline)

    for mode in ("off", "shadow", "enforce-new"):
        run_root = tmp_path / f"local_fb_{mode}"
        (run_root / "config").mkdir(parents=True, exist_ok=True)
        plugins_dir = run_root / "plugins"
        plugins_dir.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(config, "config_path", run_root / "config")
        monkeypatch.setattr(config, "plugins_path", plugins_dir)
        monkeypatch.setattr(sys, "path", list(base_sys_path))
        if mode == "off":
            monkeypatch.delenv("AUTO_MAS_PLUGIN_MARKET_COMPLIANCE", raising=False)
        else:
            monkeypatch.setenv("AUTO_MAS_PLUGIN_MARKET_COMPLIANCE", mode)

        # 本地源码覆盖插件 A，显式选入开发配置
        local_a_dir = _make_plugin(
            plugins_dir,
            plugin_id="fb_local_a",
            pkg_name="fb_local_a",
            init_code=src_a_code,
        )
        monkeypatch.setenv("AUTO_MAS_DEV_PLUGINS", "fb_local_a")

        reg = PluginRegistryCollection.build([PluginRecord])
        await reg.activate()
        monkeypatch.setattr(config, "plugin_registry", reg)
        site = ops.site_dir(activate=False)
        for whl in (w_a_old, w_b):
            with zipfile.ZipFile(whl) as archive:
                archive.extractall(site)
        await discover.refresh(installed_path=site)
        for name in ("fb_local_a", "fb_peer_b"):
            rec = reg.by_name(name)
            assert rec is not None
            rec.info.enabled = True
            await rec.commit()

        # 仅删除 A 旧发行副本中的入口文件，保留 METADATA 与 RECORD，且不写 environment.json 以触发重建
        sentinel = site / "keep_before_rebuild.marker"
        sentinel.write_text("keep", encoding="utf-8")
        (site / "fb_local_a" / "__init__.py").unlink()

        warnings: list[str] = []
        sink_id = loguru_logger.add(
            warnings.append, level="WARNING", format="{message}"
        )
        mgr = _PluginManager()
        try:
            await mgr.initialize()
            assert mgr.initialized is True
            assert sentinel.is_file()
            assert not site.with_suffix(".previous").exists()

            rec_a = reg.by_name("fb_local_a")
            rec_b = reg.by_name("fb_peer_b")
            assert rec_a is not None and rec_b is not None
            assert rec_a.info.source == "local"
            assert rec_a.info.state == PluginState.ENABLED
            assert rec_a._plugin is not None
            assert getattr(rec_a._plugin, "origin", None) == "local-source"
            assert (
                Path(sys.modules["fb_local_a"].__file__)
                .resolve()
                .is_relative_to(local_a_dir.resolve())
            )
            assert rec_b.info.source == "installed"
            assert rec_b.info.state == PluginState.ENABLED
            assert rec_b._plugin is not None
            assert getattr(rec_b._plugin, "started", False) is True
            assert any(
                "automas-fb-local-a" in msg and "回退副本" in msg for msg in warnings
            )
        finally:
            loguru_logger.remove(sink_id)
            await mgr.shutdown()
            for mod in ("fb_local_a", "fb_peer_b"):
                sys.modules.pop(mod, None)


@pytest.mark.asyncio
async def test_enforce_startup_respects_local_source_library_version_and_priority(
    isolated_app_paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """强制档下已装插件依赖本地源码库（plugins/ 下）时，按实际导入优先级复核版本，不误跳兼容包也不放宽约束。"""
    from app.core.i18n import I18n
    from app.core.plugin.manager import _PluginManager
    from app.models.config import PluginRecord, PluginRegistryCollection
    from app.plugin.runtime import discover
    from app.plugin.types import PluginState
    from app.plugin.uv import environment, ops, precheck

    config = isolated_app_paths
    monkeypatch.setenv("AUTO_MAS_ENV", "development")
    monkeypatch.setenv("AUTO_MAS_PLUGIN_MARKET_COMPLIANCE", "enforce-new")
    monkeypatch.setattr(config, "VERSION", "v5.10.0-beta.1")
    monkeypatch.setattr(precheck, "host_constraints", lambda: [])
    monkeypatch.setattr(precheck, "host_dependencies", lambda: [])
    base_sys_path = list(sys.path)
    monkeypatch.setattr(I18n, "_plugin_sources", dict(I18n._plugin_sources))

    plug_code = (
        "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
        "import local_shared_iface\n"
        "__all__ = ['PLUGIN', 'PLUGIN_API_VERSION']\n"
        "class Demo(BasePlugin):\n"
        "    async def on_enable(self):\n"
        "        self.lib_ver = local_shared_iface.VERSION\n"
        "PLUGIN = Demo\n"
    )
    w_plug = _pack_wheel(
        _make_plugin(
            tmp_path / "build_consumer",
            plugin_id="lib_consumer",
            pkg_name="lib_consumer",
            init_code=plug_code,
        ),
        tmp_path / "automas_lib_consumer-0.1.0-py3-none-any.whl",
        plugin_id="lib_consumer",
        pkg_name="lib_consumer",
        version="0.1.0",
        requires=("auto-mas-core>=5,<6", "local-shared-iface>=2.0.0"),
    )

    for (
        case,
        compliance_mode,
        lib_version,
        lib_code,
        stale_installed,
        expected_state,
    ) in (
        (
            "compatible_local_lib",
            "enforce-new",
            "2.1.0",
            None,
            None,
            PluginState.ENABLED,
        ),
        (
            "incompatible_local_lib",
            "enforce-new",
            "1.0.0",
            None,
            None,
            PluginState.UNLOADED,
        ),
        (
            "strict_local_ok",
            "enforce-strict",
            "2.1.0",
            None,
            ("2.0.0", "auto-mas-core>=5.10.0b3,<6", "VERSION = '2.0.0'\n"),
            PluginState.ENABLED,
        ),
        (
            "strict_local_bad",
            "enforce-strict",
            "2.1.0",
            "import app.core\nVERSION = '2.1.0'\n",
            ("2.0.0", "auto-mas-core>=5,<6", "VERSION = '2.0.0'\n"),
            PluginState.UNLOADED,
        ),
    ):
        monkeypatch.setenv("AUTO_MAS_PLUGIN_MARKET_COMPLIANCE", compliance_mode)
        run_root = tmp_path / case
        (run_root / "config").mkdir(parents=True, exist_ok=True)
        plugins_dir = run_root / "plugins"
        plugins_dir.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(config, "config_path", run_root / "config")
        monkeypatch.setattr(config, "plugins_path", plugins_dir)
        monkeypatch.setattr(sys, "path", list(base_sys_path))
        monkeypatch.delenv("AUTO_MAS_DEV_PLUGINS", raising=False)

        lib_dir = plugins_dir / "local_shared_iface"
        (lib_dir / "src" / "local_shared_iface").mkdir(parents=True)
        (lib_dir / "pyproject.toml").write_text(
            "[project]\n"
            'name = "local-shared-iface"\n'
            f'version = "{lib_version}"\n'
            'requires-python = ">=3.12"\n'
            'keywords = ["auto-mas-library"]\n',
            encoding="utf-8",
        )
        (lib_dir / "src" / "local_shared_iface" / "__init__.py").write_text(
            lib_code if lib_code is not None else f"VERSION = {lib_version!r}\n",
            encoding="utf-8",
        )

        reg = PluginRegistryCollection.build([PluginRecord])
        await reg.activate()
        monkeypatch.setattr(config, "plugin_registry", reg)
        site = ops.site_dir(activate=False)
        with zipfile.ZipFile(w_plug) as archive:
            archive.extractall(site)
        if stale_installed is not None:
            stale_ver, stale_core_req, stale_code = stale_installed
            pkg_dir = site / "local_shared_iface"
            pkg_dir.mkdir(exist_ok=True)
            (pkg_dir / "__init__.py").write_text(stale_code, encoding="utf-8")
            dist_info = site / f"local_shared_iface-{stale_ver}.dist-info"
            dist_info.mkdir(exist_ok=True)
            (dist_info / "METADATA").write_text(
                "Metadata-Version: 2.1\n"
                "Name: local-shared-iface\n"
                f"Version: {stale_ver}\n"
                "Keywords: auto-mas-library\n"
                "Requires-Python: >=3.12\n"
                f"Requires-Dist: {stale_core_req}\n",
                encoding="utf-8",
            )
            (dist_info / "RECORD").write_text(
                "local_shared_iface/__init__.py,,\n"
                f"local_shared_iface-{stale_ver}.dist-info/METADATA,,\n"
                f"local_shared_iface-{stale_ver}.dist-info/RECORD,,\n",
                encoding="utf-8",
            )
        await discover.refresh(installed_path=site)
        rec = reg.by_name("lib_consumer")
        assert rec is not None
        rec.info.enabled = True
        await rec.commit()
        targets = precheck.plugin_targets(list(reg.values()), installed_path=site)
        fp = environment.environment_fingerprint(site, targets=targets, pins=[])
        environment.write_environment_fingerprint(site, fp)

        mgr = _PluginManager()
        try:
            await mgr.initialize()
            assert mgr.initialized is True
            rec_after = reg.by_name("lib_consumer")
            assert rec_after is not None
            assert rec_after.info.state == expected_state
            if expected_state == PluginState.ENABLED:
                assert getattr(rec_after._plugin, "lib_ver", None) == lib_version
        finally:
            await mgr.shutdown()
            for mod in ("lib_consumer", "local_shared_iface"):
                sys.modules.pop(mod, None)


@pytest.mark.parametrize("bad", [False, True])
@pytest.mark.parametrize("mode", ["shadow", "enforce-strict"])
def test_same_candidate_before_each_import(
    preload_environment, tmp_path, monkeypatch, bad, mode
):
    from contextlib import nullcontext

    from loguru import logger

    from app.core.plugin.manager import _PluginManager
    from app.models.config import PluginRecord
    from app.plugin.errors import PluginPrecheckError
    from app.plugin.runtime import loader
    from app.plugin.uv import environment, ops

    name = "preload_bad" if bad else "preload_good"
    wheel = _write_preload_wheel(tmp_path, name, forbidden_import=bad)
    _, site = preload_environment
    _extract_preload_wheels(site, wheel)
    monkeypatch.setenv("AUTO_MAS_PLUGIN_DEV_COMPLIANCE", "1")
    monkeypatch.setenv("AUTO_MAS_PLUGIN_MARKET_COMPLIANCE", mode)
    record = PluginRecord()
    record.info.plugin_name = record.info.import_name = name
    record.info.package_name = f"automas-{name}"
    record.info.source = "local"
    record._project_dir = tmp_path / name / "src"
    manager = _PluginManager()
    warnings = []
    sink = logger.add(warnings.append, level="WARNING", format="{message}")
    try:
        manager._verify_before_load(record)
        assert any("BASE-S05" in message for message in warnings) == bad
        with (
            pytest.raises(PluginPrecheckError, match="BASE-S05")
            if bad
            else nullcontext()
        ):
            loader.load(record)
        assert (name in sys.modules) == (not bad)
        loader.clear(record)

        record.info.source = "installed"
        record._project_dir = site
        for check in (
            lambda: manager._verify_before_load(record),
            lambda: ops._verify_staged_compliance(
                site,
                tmp_path / "empty",
                environment.distributions(site),
                primary_packages=[record.info.package_name],
                core_version="5.10.0b2",
            ),
        ):
            warnings.clear()
            with (
                pytest.raises(PluginPrecheckError, match="BASE-S05")
                if bad and mode == "enforce-strict"
                else nullcontext()
            ):
                check()
            if mode == "shadow":
                assert any("BASE-S05" in message for message in warnings) == bad
            assert name not in sys.modules
    finally:
        logger.remove(sink)
        loader.clear(record)


@pytest.mark.asyncio
async def test_game_registration_failure_leaves_unreached_probes_unrun():
    from types import SimpleNamespace

    from app.plugin.compliance.runtime_worker import _audit_game_adapter_runtime

    findings, coverage = await _audit_game_adapter_runtime(
        SimpleNamespace(game_type_key=""), "demo", "demo"
    )
    assert findings[0].rule == "GAME-R01"
    assert all(coverage[f"GAME-R{i:02}"] == "NOT_RUN" for i in range(4, 8))


@pytest.mark.parametrize("mode,expected_exit", [("shadow", 0), ("enforce-strict", 1)])
def test_cli_batch_reports_each_release_wheel(tmp_path, capsys, mode, expected_exit):
    import hashlib
    import runpy

    from app.plugin.compliance.sdk_manifest import ROOT

    main = runpy.run_path(str(ROOT / "scripts/plugin_compliance_check.py"))["main"]
    good = _write_preload_wheel(tmp_path, "preload_good")
    bad = _write_preload_wheel(tmp_path, "preload_bad", forbidden_import=True)
    foreign = good.with_name(
        good.name.replace("py3-none-any", "cp311-cp311-macosx_11_0_arm64")
    )
    foreign.write_bytes(good.read_bytes())
    args = [str(p) for p in (good, bad, foreign)] + [
        "--json",
        "--select-platform-wheels",
        "--enforcement",
        mode,
    ]
    assert main(args) == expected_exit
    report = json.loads(capsys.readouterr().out)
    assert len(report["host_commit"]) == 40
    for path in (good, bad):
        artifact = next(a for a in report["provenance"] if a["path"] == path.as_posix())
        assert artifact["wheel_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
        rules = report["artifact_coverage"][path.as_posix()]
        assert rules["BASE-S05"] == ("FAIL" if path == bad else "PASS")
        assert "BASE-R01" not in rules
    assert report["rule_coverage"]["BASE-S05"] == "FAIL"
    (skipped,) = report["skipped_wheels"]
    assert skipped["reason"] and skipped["path"] == foreign.as_posix()
    assert skipped["wheel_sha256"] == hashlib.sha256(foreign.read_bytes()).hexdigest()
    assert not report["tool_error"]
    assert report["blocked"] == (expected_exit == 1)


@pytest.mark.parametrize(
    ("failure", "status"),
    [
        ("timeout", 2),
        ("HTTP status client error (429 Too Many Requests)", 2),
        ("no space left on device", 2),
        ("unexpected termination", 2),
        ("No solution found when resolving dependencies", 1),
    ],
)
def test_uv_failures_keep_install_and_static_results_separate(
    tmp_path, monkeypatch, capsys, failure, status
):
    import runpy
    import subprocess

    from app.plugin.compliance import static_packaging
    from app.plugin.compliance.sdk_manifest import ROOT

    def fail(cmd, timeout):
        if failure == "timeout":
            raise subprocess.TimeoutExpired(cmd, timeout)
        return subprocess.CompletedProcess(
            cmd, 1 if failure != "unexpected termination" else 2, "", failure
        )

    monkeypatch.setattr(static_packaging, "_run_uv", fail)
    main = runpy.run_path(str(ROOT / "scripts/plugin_compliance_check.py"))["main"]
    wheel = _write_preload_wheel(tmp_path, "preload_good")
    assert (
        main(
            [str(wheel), "--enforcement", "enforce-strict", "--json", "--install-deps"]
        )
        == status
    )
    report = json.loads(capsys.readouterr().out)
    assert report["tool_error"] == (status == 2)
    assert report["blocked"] == (status == 1)
    assert report["stage_status"]["install"] == (
        "tool_error" if status == 2 else "FAIL"
    )
    assert (
        report["stage_status"]["static"]
        == report["rule_coverage"]["BASE-S03"]
        == "PASS"
    )


def test_candidate_core_metadata_conflict_is_an_install_violation(
    tmp_path, monkeypatch
):
    import subprocess

    from app.plugin.compliance import static_packaging

    def install_with_conflicting_core(cmd, timeout):
        site = Path(cmd[cmd.index("--target") + 1])
        for version in ("1", "2"):
            info = site / f"auto_mas_core-{version}.dist-info"
            info.mkdir()
            (info / "METADATA").write_text(f"Name: auto-mas-core\nVersion: {version}\n")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(static_packaging, "_run_uv", install_with_conflicting_core)
    wheel = _write_preload_wheel(tmp_path, "preload_good")
    report = run_compliance_check(
        [wheel], install_deps=True, enforcement="enforce-strict"
    )
    assert report.blocked and not report.tool_error
    assert report.stage_status["static"] == "PASS"
    assert report.stage_status["install"] == "FAIL"
    assert {finding.category for finding in report.findings} == {
        "PACKAGING_METADATA_VIOLATION"
    }


def test_conflicting_wheel_identity_and_tags(tmp_path):
    wheel = _write_preload_wheel(tmp_path, "preload_good")
    for name, diagnostic in [
        (
            wheel.name.replace("py3-none-any", "cp311-cp311-macosx_11_0_arm64"),
            "WHEEL_TAG_MISMATCH",
        ),
        (wheel.name.replace("good", "other"), "WHEEL_IDENTITY_MISMATCH"),
        (wheel.name.replace("0.1.0", "0.2.0"), "WHEEL_IDENTITY_MISMATCH"),
    ]:
        renamed = wheel.with_name(name)
        renamed.write_bytes(wheel.read_bytes())
        report = run_compliance_check([renamed])
        assert report.blocked and any(f.category == diagnostic for f in report.findings)


@pytest.mark.parametrize("partial", [True, False])
def test_partial_build_retains_successful_wheel(tmp_path, monkeypatch, partial):
    import hashlib

    from app.plugin import compliance
    from app.plugin.compliance.models import Finding

    good = _write_preload_wheel(tmp_path, "preload_good")
    second = _write_preload_wheel(tmp_path, "second")

    def build(source, output):
        if source.name == "preload_good":
            return good, []
        if not partial:
            return second, []
        return None, [
            Finding(
                "BASE-S02",
                "PACKAGING_METADATA_VIOLATION",
                source.as_posix(),
                1,
                "构建失败",
                "修复构建",
            )
        ]

    monkeypatch.setattr(compliance, "build_wheel_isolated", build)
    result = run_compliance_check(
        [tmp_path / "preload_good", tmp_path / "second"],
        candidate_origin="official",
        build_wheels=True,
        run_runtime=partial,
    )
    assert result.stage_status == {
        "build": "FAIL" if partial else "PASS",
        "static": "PASS",
        "runtime": "NOT_RUN",
    }
    assert (
        result.provenance[0].wheel_sha256
        == hashlib.sha256(good.read_bytes()).hexdigest()
    )
    assert result.artifact_coverage[good.as_posix()]["BASE-S05"] == "PASS"
    assert (
        set(result.artifact_coverage)
        == set(result.artifacts)
        == {
            good.as_posix(),
            (tmp_path / "second" if partial else second).as_posix(),
        }
    )


def test_runtime_batch_does_not_hide_unverified_cleanup(tmp_path):
    good = _make_plugin(tmp_path, pkg_name="cleanup_idle", plugin_id="cleanup_idle")
    fails_enable = _make_plugin(
        tmp_path,
        pkg_name="cleanup_used",
        plugin_id="cleanup_used",
        init_code=(
            "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
            "class Plugin(BasePlugin):\n"
            "    async def on_enable(self):\n"
            "        raise RuntimeError('exercise cleanup')\n"
            "PLUGIN = Plugin\n"
        ),
    )
    report = run_compliance_check(
        [good, fails_enable], candidate_origin="official", run_runtime=True
    )
    assert report.artifact_coverage[good.as_posix()]["BASE-R05"] == "NOT_VERIFIED"
    assert report.artifact_coverage[fails_enable.as_posix()]["BASE-R05"] == "PASS"
    assert report.rule_coverage["BASE-R05"] == "NOT_VERIFIED"


def test_runtime_atexit_stdout_pollution_classified_as_plugin_violation(tmp_path):
    """回归：候选注册 atexit 向 stdout 输出污染 JSON 末尾行时，按插件违规记为 LIFECYCLE_OUTPUT_VIOLATION。"""
    polluter = _make_plugin(
        tmp_path,
        pkg_name="atexit_polluter",
        plugin_id="atexit_polluter",
        init_code=(
            "import atexit\n"
            "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
            "class Plugin(BasePlugin):\n"
            "    async def on_enable(self):\n"
            "        atexit.register(print, 'done')\n"
            "PLUGIN = Plugin\n"
        ),
    )
    shadow = run_compliance_check(
        [polluter],
        candidate_origin="official",
        run_runtime=True,
        enforcement="shadow",
    )
    assert not shadow.tool_error and not shadow.blocked
    assert shadow.artifact_coverage[polluter.as_posix()]["BASE-R01"] == "FAIL"
    assert any(f.category == "LIFECYCLE_OUTPUT_VIOLATION" for f in shadow.findings)

    strict = run_compliance_check(
        [polluter],
        candidate_origin="official",
        run_runtime=True,
        enforcement="enforce-strict",
    )
    assert not strict.tool_error and strict.blocked
    assert strict.artifact_coverage[polluter.as_posix()]["BASE-R01"] == "FAIL"


def test_host_precheck_fails_closed_on_tool_error(tmp_path, monkeypatch):
    """回归：宿主导入前检查遇到 TOOL_ERROR 时在 enforce-strict 下必须阻断，不 fail-open。"""
    import importlib.metadata as importlib_metadata
    from types import SimpleNamespace

    from app.core.plugin import manager as plugin_manager
    from app.plugin.compliance import inspect_staged_distribution
    from app.plugin.compliance.models import Finding

    # 1. inspect_staged_distribution 对 tool_error 在非 shadow 模式下必须返回 blocked=True
    dist_info = tmp_path / "demo_pkg-1.0.0.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: demo-pkg\nVersion: 1.0.0\n"
        "Requires-Dist: auto-mas-core>=5.10.0b1\n",
        encoding="utf-8",
    )
    dist = importlib_metadata.PathDistribution(dist_info)
    tool_finding = Finding(
        "BASE-S01",
        "TOOL_ERROR",
        str(dist_info),
        1,
        "无法读取发行包文件：PermissionError",
        "检查权限后重试",
        severity="BLOCKER",
        owner="environment",
    )
    monkeypatch.setattr(
        "app.plugin.compliance._run_static_on_extracted",
        lambda *args, **kwargs: [tool_finding],
    )
    _, blocked_strict = inspect_staged_distribution(
        dist, tmp_path, enforcement="enforce-strict"
    )
    _, blocked_shadow = inspect_staged_distribution(
        dist, tmp_path, enforcement="shadow"
    )
    assert blocked_strict is True
    assert blocked_shadow is False

    # 2. _PluginManager._verify_before_load 对本地依赖库 TOOL_ERROR 在 enforce-strict 下抛出 PluginPrecheckError
    mgr = plugin_manager._PluginManager()
    record = SimpleNamespace(
        info=SimpleNamespace(
            plugin_name="demo_plugin",
            source="installed",
            package_name="demo-pkg",
        ),
    )
    ctx = SimpleNamespace(
        core_version="5.10.0b1",
        distributions={"demo-pkg": dist},
        unreadable={},
        constraints={},
    )
    monkeypatch.setattr(
        "app.plugin.runtime.dev_selection.market_compliance_mode",
        lambda: "enforce-strict",
    )
    monkeypatch.setattr(
        "app.plugin.uv.precheck.audit_installed_package",
        lambda *args, **kwargs: SimpleNamespace(status="ok", error=None),
    )
    monkeypatch.setattr(
        "app.plugin.uv.precheck.effective_library_dependencies",
        lambda pkgs, dists: ((), (("local-lib", tmp_path / "local_lib"),)),
    )
    monkeypatch.setattr(mgr, "_inspect_installed", lambda *args, **kwargs: ([], False))
    monkeypatch.setattr(
        "app.plugin.compliance.inspect_artifact",
        lambda *args, **kwargs: [tool_finding],
    )
    with pytest.raises(plugin_manager.PluginPrecheckError):
        mgr._verify_before_load(record, ctx)
