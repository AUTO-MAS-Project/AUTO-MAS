"""Stage 2 子进程隔离动态边界契约检查测试（BASE-R* / GAME-R* / UI-R01 + 实锤回归 #8/#9/#10）。"""

from __future__ import annotations

import json
import sys
import zipfile
from hashlib import sha256
from importlib.metadata import PathDistribution
from pathlib import Path

import pytest

from app.plugin.calls import CallGate
from app.plugin.compliance import inspect_staged_distribution, run_compliance_check
from app.plugin.frontend import MountedFrontend
from tests.wheel_support import write_record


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


@pytest.mark.asyncio
async def test_production_loads_prepared_wheel_without_market_check(
    isolated_app_paths, monkeypatch, tmp_path: Path
) -> None:
    from app.core.plugin.manager import _PluginManager
    from app.models.config import PluginRecord, PluginRegistryCollection
    from app.plugin.runtime import discover
    from app.plugin.types import PluginState

    name = "preload_bad"
    wheel = _write_preload_wheel(tmp_path, name, forbidden_import=True)
    report = run_compliance_check([wheel], enforcement="enforce-strict")
    assert report.blocked and report.rule_coverage["BASE-S05"] == "FAIL"

    config = isolated_app_paths
    monkeypatch.setenv("AUTO_MAS_ENV", "production")
    monkeypatch.setenv("AUTO_MAS_PLUGIN_MARKET_COMPLIANCE", "enforce-strict")
    monkeypatch.setattr(config, "VERSION", "v5.10.0-beta.2")
    site = tmp_path / "ready"
    with zipfile.ZipFile(wheel) as archive:
        archive.extractall(site)
    monkeypatch.setattr(discover.site, "getsitepackages", lambda: [str(site)])
    monkeypatch.syspath_prepend(str(site))
    registry = PluginRegistryCollection.build([PluginRecord])
    await registry.activate()
    monkeypatch.setattr(config, "plugin_registry", registry)
    manager = _PluginManager()
    try:
        await manager.initialize()
        record = registry.by_name(name)
        assert record is not None
        await manager.load(record)
        await manager.enable(record)
    finally:
        await manager.shutdown()
        sys.modules.pop(name, None)

    restarted = _PluginManager()
    try:
        await restarted.initialize()
        assert registry.by_name(name).info.state == PluginState.ENABLED
    finally:
        await restarted.shutdown()
        sys.modules.pop(name, None)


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
            "from auto_mas_core import BasePlugin, PluginConfig, plugin_route\n\n"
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
            "    GameTypeDecl, LockTicket,\n"
            ")\n\n"
            "PLUGIN_API_VERSION = '1'\n\n"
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
    for project in (base_proj, game_proj):
        assert report.artifact_coverage[project.as_posix()]["BASE-S04"] == "PASS"
        assert report.artifact_coverage[project.as_posix()]["BASE-R01"] == "PASS"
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
async def test_core_upgrade_precheck_across_python_patch(
    isolated_app_paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """发行态跨 Python 补丁版本预检读取目标锁文件，保留外部依赖的 wheel-only 约束。"""
    import tarfile

    from app.models.config import PluginRecord, PluginRegistryCollection
    from app.plugin.errors import PluginPrecheckError
    from app.plugin.runtime import discover
    from app.plugin.uv import precheck

    config = isolated_app_paths
    monkeypatch.setenv("AUTO_MAS_ENV", "production")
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
    site = tmp_path / "ready"
    monkeypatch.setattr(discover.site, "getsitepackages", lambda: [str(site)])
    with zipfile.ZipFile(w_ok) as archive:
        archive.extractall(site)
    await discover.refresh()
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

    # 4. 提供目标锁文件也不放宽外部依赖的 wheel-only 要求。
    with zipfile.ZipFile(w_sdist) as archive:
        archive.extractall(site)
    await discover.refresh()
    conflicts = await precheck.precheck_core_bump(
        "v5.10.0-beta.2",
        plugins=list(reg.values()),
        dependencies=locked_deps,
        python_version=target_py,
        lockfile=lock_text,
    )
    assert conflicts != []


@pytest.mark.parametrize(
    ("env", "switch", "should_block"),
    [
        ("development", None, True),
        ("development", "1", True),
        ("development", "0", False),
        ("development", "false", False),
        ("development", "off", False),
        ("development", "no", False),
        ("production", None, False),
        ("production", "1", False),
    ],
)
def test_local_source_compliance_is_development_only(
    tmp_path, monkeypatch, env, switch, should_block
):
    from app.models.config import PluginRecord
    from app.plugin.errors import PluginPrecheckError
    from app.plugin.runtime import loader

    name = "preload_bad"
    _write_preload_wheel(tmp_path, name, forbidden_import=True)
    monkeypatch.setenv("AUTO_MAS_ENV", env)
    if switch is None:
        monkeypatch.delenv("AUTO_MAS_PLUGIN_DEV_COMPLIANCE", raising=False)
    else:
        monkeypatch.setenv("AUTO_MAS_PLUGIN_DEV_COMPLIANCE", switch)
    record = PluginRecord()
    record.info.plugin_name = record.info.import_name = name
    record.info.package_name = "automas-preload-bad"
    record.info.source = "local"
    record._project_dir = tmp_path / name / "src"
    try:
        if should_block:
            with pytest.raises(PluginPrecheckError, match="BASE-S05"):
                loader.load(record)
        else:
            assert loader.load(record).__name__ == "Demo"
    finally:
        loader.clear(record)


def test_local_source_compliance_aligns_with_current_core_version(
    tmp_path, monkeypatch
):
    from app.plugin.runtime import core_version
    from app.plugin.runtime.dev_selection import check_local_source_compliance

    proj = _make_plugin(tmp_path, plugin_id="sdk_ver_probe", pkg_name="sdk_ver_probe")
    pyproject = proj / "pyproject.toml"
    pyproject.write_text(
        pyproject.read_text(encoding="utf-8").replace(
            'dependencies = ["auto-mas-core>=0.1.0"]',
            'dependencies = ["auto-mas-core>=5.10.0b2,<6"]',
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(core_version, "current_core_version", lambda: "5.10.0b2.dev1")
    dev_findings = check_local_source_compliance(proj)
    assert any(item.rule == "BASE-S03" for item in dev_findings)

    monkeypatch.setattr(core_version, "current_core_version", lambda: "5.10.0b2")
    assert check_local_source_compliance(proj) == []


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


def test_independent_staged_check_reports_tool_error(tmp_path, monkeypatch):
    """独立静态检查遇到工具错误时，严格档阻断，影子档保留诊断。"""
    import importlib.metadata as importlib_metadata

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
