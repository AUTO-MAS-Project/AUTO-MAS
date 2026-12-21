"""Stage 1 静态零执行插件合规检查测试（覆盖 Base / Game / UI 及 Dot 负例）。"""

from __future__ import annotations

import json
import zipfile
from datetime import date, timedelta
from hashlib import sha256
from importlib.metadata import PathDistribution
from pathlib import Path

import pytest

from app.plugin.compliance import (
    inspect_artifact,
    inspect_staged_distribution,
    run_compliance_check,
    select_platform_wheels,
)
from app.plugin.compliance.models import LegacyException, apply_policy
from tests.wheel_support import library_wheel, write_record

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_community_wheel_payload_policy_and_exact_artifact_exemptions(tmp_path):
    wheel = library_wheel(
        tmp_path,
        files={
            "sample_lib/__init__.py": "",
            "sample_lib/bin/helper.DLL": "",
            "sample_lib/bin/bridge.so.1": "",
            "sample_lib/bin/worker": "\x7fELF\x02\x01\x01" + "\0" * 57,
            "sample_lib/ui/packed.js": "/*! generated */ eval(function(p,a,c,k,e,r){e=function(c){return c};return p}('',0,0,[],0,{}))",
            "sample_lib/packed.py": "from pyarmor_runtime_000000 import __pyarmor__\n__pyarmor__(__name__, __file__, b'PY000000')\n",
            "sample_lib/ui/bundle.js": "const a=(b)=>b.map(c=>c.id);export{a};",
            "sample_lib/examples.py": 'example = """\n__pyarmor__(__name__, __file__, b\'PY000000\')\n"""\n',
            "sample_lib/assets/model.bin": "MZ weights",
            "sample_lib-1.0.dist-info/hidden.pyd": "",
        },
    )
    digest = sha256(wheel.read_bytes()).hexdigest()
    options = {"enforcement": "enforce-strict"}
    rejected = run_compliance_check([wheel], **options)
    assert rejected.blocked and rejected.rule_coverage["BASE-S14"] == "FAIL"
    findings = [item for item in rejected.findings if item.rule == "BASE-S14"]
    assert {item.file.split("!/")[-1] for item in findings} == {
        "sample_lib/bin/helper.DLL",
        "sample_lib/bin/bridge.so.1",
        "sample_lib/bin/worker",
        "sample_lib/ui/packed.js",
        "sample_lib/packed.py",
        "sample_lib-1.0.dist-info/hidden.pyd",
    }
    assert all(item.severity == "BLOCKER" for item in findings)
    for exemption in (
        {"candidate_origin": "official"},
        {"allowed_artifacts": {digest: "已审核配套工具"}},
    ):
        report = run_compliance_check([wheel], **options, **exemption)
        assert not report.blocked and report.rule_coverage["BASE-S14"] == "PASS"
        assert all(
            item.exempted and "已豁免" in item.expected for item in report.findings
        )
    wrong_digest = run_compliance_check(
        [wheel], **options, allowed_artifacts={"0" * 64: "其他制品"}
    )
    assert wrong_digest.blocked


def test_wheel_scans_files_at_their_install_paths(tmp_path):
    wheel = library_wheel(
        tmp_path,
        files={
            "sample_lib/": "",
            "sample_lib/__init__.py": "",
            "sample_lib/model.data": "weights",
            "sample_lib/assets.data/weights.bin": "bin",
            "Sample_Lib-1.0.data/purelib/sample_lib/": "",
            "Sample_Lib-1.0.data/purelib/sample_lib/private.PY": "import app.core",
        },
    )
    report = run_compliance_check([wheel], enforcement="enforce-strict")
    assert report.blocked and not report.tool_error
    assert {(f.rule, f.file.split("!/")[-1]) for f in report.findings} == {
        ("BASE-S05", "sample_lib/private.PY")
    }


def test_core_dependency_markers_follow_target_python(tmp_path):
    plugin = _write_plugin(
        tmp_path,
        deps=[
            "auto-mas-core>=0.1.0; python_version == '3.13' and python_full_version >= '3.13.2'",
            "auto-mas-core>=99; python_full_version < '3.13.2'",
        ],
    )
    supported = run_compliance_check([plugin], target_python_version="3.13.2")
    assert not supported.findings and supported.rule_coverage["BASE-S03"] == "PASS"
    unsupported = run_compliance_check([plugin], target_python_version="3.13.1")
    assert unsupported.blocked
    assert any(
        item.category == "CORE_VERSION_MISMATCH" for item in unsupported.findings
    )


@pytest.mark.parametrize(
    "extra", ["../out.py", "/out.py", "sample_lib-1.0.data/scripts/run"]
)
def test_wheel_rejects_paths_outside_python_install_root(tmp_path, extra):
    wheel = library_wheel(tmp_path, files={"sample_lib/__init__.py": "", extra: ""})
    assert any(
        f.category == "PACKAGING_METADATA_VIOLATION" for f in inspect_artifact(wheel)
    )


def test_wheel_rejects_unreadable_zip(tmp_path):
    wheel = library_wheel(tmp_path)
    wheel.write_bytes(b"not a zip")
    report = run_compliance_check([wheel], enforcement="enforce-strict")
    assert report.blocked and not report.tool_error
    assert any("BadZipFile" in f.error for f in report.findings)


def test_wheel_rejects_duplicate_metadata(tmp_path):
    wheel = library_wheel(tmp_path)
    metadata = "sample_lib-1.0.dist-info/METADATA"
    with (
        zipfile.ZipFile(wheel, "a") as archive,
        pytest.warns(UserWarning, match="Duplicate name"),
    ):
        archive.writestr(metadata, archive.read(metadata))

    report = run_compliance_check([wheel], enforcement="enforce-strict")
    assert report.blocked and not report.tool_error
    assert [finding.rule for finding in report.findings] == ["BASE-S01"]


def _write_plugin(
    root: Path,
    *,
    plugin_id: str = "sample_ok",
    pkg_name: str = "sample_ok",
    deps: list[str] | None = None,
    keywords: list[str] | None = None,
    init_code: str | None = None,
    extra_py: dict[str, str] | None = None,
    ui_files: dict[str, str] | None = None,
    readme: str | None = None,
) -> Path:
    proj = root / pkg_name
    src = proj / "src" / pkg_name
    src.mkdir(parents=True, exist_ok=True)
    kw = (
        keywords
        if keywords is not None
        else ["auto-mas-plugin", f"auto-mas-id:{plugin_id}"]
    )
    dep_list = deps if deps is not None else ["auto-mas-core>=0.1.0"]
    (proj / "pyproject.toml").write_text(
        "[project]\n"
        f'name = "automas-{pkg_name}"\n'
        'version = "0.1.0"\n'
        f"keywords = {json.dumps(kw)}\n"
        f"dependencies = {json.dumps(dep_list)}\n",
        encoding="utf-8",
    )
    if readme is None:
        readme = (
            '<!-- auto-mas:i18n {"display_name_i18n":{"zh-CN":"示例"},"description_i18n":{"zh-CN":"描述"},"tags_i18n":{"zh-CN":["工具"]}} -->\n'
            "# Sample\n"
        )
    if readme:
        (proj / "README.md").write_text(readme, encoding="utf-8")
    (src / "__init__.py").write_text(
        init_code
        if init_code is not None
        else (
            "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n\n"
            "class SamplePlugin(BasePlugin):\n"
            "    def _internal_helper(self) -> int:\n"
            "        return 42\n\n"
            "PLUGIN = SamplePlugin\n"
        ),
        encoding="utf-8",
    )
    for rel, content in (extra_py or {}).items():
        target = src / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    for rel, content in (ui_files or {}).items():
        target = src / "ui" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return proj


def test_compliant_plugin_and_internal_freedom(tmp_path: Path) -> None:
    """合法插件可自由使用自身私有方法与普通第三方库私有属性，零误报。"""
    proj = _write_plugin(
        tmp_path,
        extra_py={
            "helper.py": (
                "import json\n\n"
                "class LocalWorker:\n"
                "    def __init__(self):\n"
                "        self._cache = {}\n"
                "    def run(self, third_party_obj):\n"
                "        return self._cache, third_party_obj._config, json.dumps({})\n"
            )
        },
        ui_files={
            "manifest.json": json.dumps(
                {
                    "manifestVersion": 1,
                    "pages": {
                        "settings": {
                            "web": {
                                "entry": "panel.js",
                                "panelApi": 2,
                                "styles": ["panel.css"],
                            }
                        }
                    },
                    "bindings": [{"surface": "settings", "page": "settings"}],
                }
            ),
            "panel.js": (
                "(function () {\n"
                "  const { vue, controls } = globalThis.__AUTO_MAS_HOST__;\n"
                "  const MyCtrl = controls.createCustomControl({\n"
                "    name: 'stage_picker',\n"
                "    component: { render: () => vue.h('span') },\n"
                "    valueType: 'string',\n"
                "  });\n"
                "  globalThis.__AUTO_MAS_PLUGIN_MODULE__ = { setup() { return () => vue.h(MyCtrl); } };\n"
                "})();\n"
            ),
            "panel.css": '.mas-plugin-root[data-plugin-id="sample_ok"] .card { padding: 8px; }\n',
        },
    )
    report = run_compliance_check([proj], enforcement="enforce-strict")
    assert report.findings == [], [str(f) for f in report.findings]
    assert report.blocked is False
    assert report.stage_status == {"static": "PASS", "runtime": "NOT_RUN"}
    assert report.market_credential is None


def test_direct_websocket_is_blocked_without_legacy_exception(tmp_path: Path) -> None:
    """直接连接、挂载和发布都应触发不可豁免的 WebSocket 边界。"""
    bypasses = {
        "import websockets.asyncio.client": "websockets.asyncio.client",
        "import websocket as ws": "websocket",
        "import websocket_client": "websocket_client",
        "import httpx_ws": "httpx_ws",
        "from fastapi import WebSocket as Socket": "fastapi.WebSocket",
        "from fastapi import websockets as ws_routes": "fastapi.websockets",
        "from starlette.websockets import WebSocket": "starlette.websockets",
        "from tornado import websocket": "tornado.websocket",
        "from auto_mas_core.host.core_ws import MainConnection": "auto_mas_core.host.core_ws",
        "from auto_mas_core import Publisher": "auto_mas_core.Publisher",
        "auto_mas_core.Publisher.send({})": "auto_mas_core.Publisher",
        "getattr(auto_mas_core, 'Publisher')": "auto_mas_core.Publisher",
        "importlib.import_module('websockets')": "websockets",
        "local = 'ws://127.0.0.1:36164/api/core/ws'": "MAS WebSocket URL",
        "loopback = 'wss://localhost/stream'": "MAS WebSocket URL",
        "ipv6 = 'ws://[::1]:36164/stream'": "MAS WebSocket URL",
        "proxy = 'wss://mas.example/api/core/ws?session=redacted'": "MAS WebSocket URL",
    }
    proj = _write_plugin(
        tmp_path,
        extra_py={
            "bypass.py": (
                "import auto_mas_core\nimport importlib\n" + "\n".join(bypasses) + "\n"
            )
        },
    )
    report = run_compliance_check([proj], enforcement="enforce-new")
    findings = [finding for finding in report.findings if finding.rule == "BASE-S13"]
    expected = list(enumerate(bypasses.values(), start=3))
    assert sorted((finding.line, finding.symbol) for finding in findings) == expected
    assert all(
        f.severity == "BLOCKER" and f.category == "WS_DIRECT_BYPASS" for f in findings
    )
    assert all("self.ws_relay" in f.expected for f in findings)
    assert report.blocked

    finding = findings[0]
    exception = LegacyException(
        plugin_id="sample_ok",
        rule=finding.rule,
        category=finding.category,
        symbol=finding.symbol or "",
        expires_at=date.today() + timedelta(days=30),
        reason="test",
    )
    adjusted, blocked = apply_policy(
        [finding], mode="enforce-new", exceptions=[exception]
    )
    assert blocked and not adjusted[0].exempted


def test_websocket_call_checks_resolved_receiver_and_type_only_use(
    tmp_path: Path,
) -> None:
    plugin = _write_plugin(
        tmp_path,
        init_code=(
            "from __future__ import annotations\n"
            "from typing import TYPE_CHECKING\n"
            "from aiohttp import ClientSession\n"
            "from fastapi import APIRouter, FastAPI\n"
            "from starlette.applications import Starlette\n"
            "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
            "if TYPE_CHECKING:\n"
            "    from fastapi import WebSocket\n"
            "    import fastapi as types_api\n"
            "    SOCKET = types_api.WebSocket\n"
            "class Helper:\n"
            "    def websocket(self): pass\n"
            "    def ws_connect(self, label): pass\n"
            "def local(socket: WebSocket, other: types_api.WebSocket):\n"
            "    helper = Helper()\n"
            "    helper.websocket()\n"
            "    helper.ws_connect('local-label')\n"
            "router = APIRouter()\n"
            "class Demo(BasePlugin):\n"
            "    api_router = router\n"
            "    def websocket(self): pass\n"
            "    async def on_enable(self):\n"
            "        self.websocket()\n"
            "        self.api_router.websocket('/bound') # block\n"
            "        Demo.api_router.add_api_websocket_route('/bound', local) # block\n"
            "PLUGIN = Demo\n"
            "@router.websocket('/decorated') # block\n"
            "async def endpoint(socket: WebSocket): pass\n"
            "router.add_api_websocket_route('/ws', endpoint) # block\n"
            "app: FastAPI = FastAPI()\n"
            "app.websocket('/app') # block\n"
            "starlette_app = Starlette()\n"
            "starlette_app.add_api_websocket_route('/ws', endpoint) # block\n"
            "api_router = make_router()\n"
            "api_router.websocket('/private') # block\n"
            "async def client(url):\n"
            "    async with ClientSession() as session:\n"
            "        await session.ws_connect(url) # block\n"
            "    session = ClientSession()\n"
            "    await session.ws_connect(url) # block\n"
            "    unknown.ws_connect(url='wss://remote.example/stream') # block\n"
            "    WebSocket(None) # block\n"
            "    types_api.WebSocket(None) # block\n"
        ),
    )
    entry = plugin / "src" / "sample_ok" / "__init__.py"
    expected_lines = [
        number
        for number, line in enumerate(entry.read_text(encoding="utf-8").splitlines(), 1)
        if line.endswith("# block")
    ]
    assert (
        sorted(
            finding.line
            for finding in inspect_artifact(plugin)
            if finding.rule == "BASE-S13" and finding.severity == "BLOCKER"
        )
        == expected_lines
    )


def test_websocket_relay_is_public_sdk_and_used_at_runtime(tmp_path: Path) -> None:
    """生命周期与 worker 可使用中继，模块导入期的调用仍触发副作用规则。"""
    proj = _write_plugin(
        tmp_path,
        init_code=(
            "from auto_mas_core import (BasePlugin, PLUGIN_API_VERSION, PluginWsImage,\n"
            "    PluginWsMessageKind, PluginWsRelay, WSPluginMessageData,\n"
            "    WSPluginMessageImageData, send_plugin_ws_message)\n"
            "class Sample(BasePlugin):\n"
            "    async def on_enable(self):\n"
            "        await self.ws_relay.send_completed('Done')\n"
            "async def worker():\n"
            "    await send_plugin_ws_message(plugin_id='sample_ok', project_name='Sample',\n"
            "                                 kind='error', content='Error')\n"
            "PLUGIN = Sample\n"
        ),
    )
    report = run_compliance_check([proj], enforcement="enforce-strict")
    assert report.findings == [], [str(f) for f in report.findings]

    entry = proj / "src" / "sample_ok" / "__init__.py"
    with entry.open("a", encoding="utf-8") as file:
        file.write(
            "relay = PluginWsRelay(plugin_id='sample_ok', default_project_name='Sample')\n"
            "send_plugin_ws_message(plugin_id='sample_ok', project_name='Sample',\n"
            "                       kind='error', content='Error')\n"
        )
    report = run_compliance_check([proj], enforcement="enforce-strict")
    assert {f.rule for f in report.findings} == {"BASE-S08"}
    assert {f.symbol for f in report.findings} == {
        "auto_mas_core.PluginWsRelay",
        "auto_mas_core.send_plugin_ws_message",
    }


def test_dot_negative_case_host_private_attr_via_sdk_object(tmp_path: Path) -> None:
    """Dot 负例：经 SDK 对象直接/别名/反射访问 _cfg_group_fields 必须精准命中 BASE-S07。"""
    proj = _write_plugin(
        tmp_path,
        extra_py={
            "config_signals.py": (
                "from auto_mas_core import ConfigEntry\n\n"
                "def touch(entry: ConfigEntry):\n"
                "    alias = entry\n"
                "    a = entry._cfg_group_fields\n"
                "    b = alias._cfg_group_fields\n"
                "    c = getattr(alias, '_cfg_group_fields')\n"
                "    return a, b, c\n"
            )
        },
    )
    findings = inspect_artifact(proj)
    hits = [
        f
        for f in findings
        if f.rule == "BASE-S07" and f.category == "HOST_PRIVATE_MEMBER"
    ]
    assert len(hits) == 3, [str(f) for f in findings]


def test_dot_negative_case_type_checking_vs_runtime_sdk_exports(tmp_path: Path) -> None:
    """Dot 负例：区分 TYPE_CHECKING 缺失导出（类型契约错）与运行期缺失导出（导入阻断）。"""
    proj = _write_plugin(
        tmp_path,
        extra_py={
            "types_only.py": (
                "from typing import TYPE_CHECKING\n"
                "if TYPE_CHECKING:\n"
                "    from auto_mas_core import NonExistentTypeSymbol\n\n"
                "def ok_hint(ev: 'NonExistentTypeSymbol') -> None:\n"
                "    return None\n"
            ),
            "runtime_bad.py": "from auto_mas_core import NonExistentRuntimeSymbol\n",
            "runtime_type_ref.py": (
                "from typing import TYPE_CHECKING\n"
                "if TYPE_CHECKING:\n"
                "    from auto_mas_core import ConfigEntry\n"
                "X = ConfigEntry\n"
            ),
        },
    )
    findings = inspect_artifact(proj)
    cats = {(f.rule, f.category, f.severity) for f in findings}
    assert ("BASE-S06", "SDK_TYPE_EXPORT_MISSING", "ERROR") in cats
    assert ("BASE-S06", "SDK_RUNTIME_EXPORT_MISSING", "BLOCKER") in cats
    assert ("BASE-S06", "SDK_RUNTIME_TYPE_ONLY_REFERENCE", "BLOCKER") in cats


def test_dot_negative_case_core_version_mismatch_and_reserved_id(
    tmp_path: Path,
) -> None:
    """Dot 负例：要求高于当前宿主的 auto-mas-core 版本与命中保留插件 ID 分别精准报错。"""
    proj = _write_plugin(
        tmp_path,
        plugin_id="options",
        pkg_name="bad_ver",
        deps=["auto-mas-core>=99.0.0"],
    )
    findings = inspect_artifact(proj)
    cats = {(f.rule, f.category) for f in findings}
    assert ("BASE-S01", "PACKAGING_METADATA_VIOLATION") in cats
    assert ("BASE-S03", "CORE_VERSION_MISMATCH") in cats


def test_type_only_imports_are_exempt_from_base_s05(tmp_path: Path) -> None:
    """TYPE_CHECKING 分支的导入不进入运行期，不触发 app.* / 跨插件导入拦截。"""
    peer = _write_plugin(
        tmp_path, plugin_id="peer_type_only", pkg_name="peer_type_only"
    )
    proj = _write_plugin(
        tmp_path,
        plugin_id="type_only_imports",
        pkg_name="type_only_imports",
        init_code=(
            "from typing import TYPE_CHECKING\n"
            "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n\n"
            "if TYPE_CHECKING:\n"
            "    from app.core import config\n"
            "    import peer_type_only\n\n"
            "class TypeOnlyPlugin(BasePlugin):\n"
            "    pass\n\n"
            "PLUGIN = TypeOnlyPlugin\n"
            'PLUGIN_API_VERSION = "6"\n'
        ),
    )
    findings = run_compliance_check([peer, proj]).findings
    assert not [f for f in findings if f.rule == "BASE-S05"]


def test_base_and_game_static_boundaries(tmp_path: Path) -> None:
    """验证 app.* 导入、跨插件导入、钩子/路由违约及游戏票据/进程红线。"""
    peer = _write_plugin(tmp_path, plugin_id="peer_a", pkg_name="peer_a")
    bad = _write_plugin(
        tmp_path,
        plugin_id="bad_game",
        pkg_name="bad_game",
        init_code=(
            "import subprocess\n"
            "from app.core import config\n"
            "import peer_a\n"
            "from auto_mas_core import GameAdapterPlugin, LockTicket, TRIGGER_TICKET, plugin_route\n\n"
            "class BadGame(GameAdapterPlugin):\n"
            "    provides_services = {'svc': 'missing_method'}\n"
            "    def on_enable(self):\n"
            "        self.services.require('undeclared.svc')\n"
            "    async def system_enable(self):\n"
            "        pass\n"
            "    @plugin_route('/ui/hack/{id}')\n"
            "    def _bad_route(self, a, b):\n"
            "        ticket = LockTicket('S', None, None)\n"
            "        self.ctrl.subscribe_device(TRIGGER_TICKET, None, 'x')\n"
            "        subprocess.run(['taskkill', '/F', '/IM', 'game.exe'])\n\n"
        ),
    )
    report = run_compliance_check([peer, bad])
    pairs = {(f.rule, f.category) for f in report.findings}
    assert any(f.rule == "BASE-S04" and f.symbol == "PLUGIN" for f in report.findings)
    assert ("BASE-S05", "HOST_INTERNAL_IMPORT") in pairs
    assert ("BASE-S05", "CROSS_PLUGIN_IMPLEMENTATION") in pairs
    assert ("BASE-S09", "CONTRACT_SIGNATURE_VIOLATION") in pairs
    assert ("BASE-S10", "CONTRACT_SIGNATURE_VIOLATION") in pairs
    assert ("BASE-S11", "CONTRACT_SIGNATURE_VIOLATION") in pairs
    assert ("GAME-S01", "GAME_DECLARATION") in pairs
    assert ("GAME-S03", "TICKET_BYPASS") in pairs
    assert ("GAME-S03", "PROCESS_SCOPE_BYPASS") in pairs


def test_ui_kicks_iframe_and_catches_global_css_on_repo_examples(
    tmp_path: Path,
) -> None:
    """验证仓库现有已整改示例零 UI 告警，并能精准检出 iframe 废弃、缺导出与全局 CSS 污染。"""
    demo15 = REPO_ROOT / "examples" / "demo15"
    tpl = REPO_ROOT / "examples" / "script-adapter-template"

    demo_ui_findings = [f for f in inspect_artifact(demo15) if f.rule.startswith("UI-")]
    assert demo_ui_findings == []

    tpl_ui_findings = [f for f in inspect_artifact(tpl) if f.rule.startswith("UI-")]
    assert tpl_ui_findings == []

    bad_ui = _write_plugin(
        tmp_path,
        plugin_id="bad_ui_demo",
        pkg_name="bad_ui_demo",
        ui_files={
            "manifest.json": json.dumps(
                {
                    "manifestVersion": 1,
                    "pages": {
                        "legacy": {
                            "web": {
                                "entry": "legacy.html",
                            }
                        },
                        "panel": {
                            "web": {
                                "panelApi": 2,
                                "entry": "panel.js",
                                "styles": ["panel.css"],
                            }
                        },
                    },
                }
            ),
            "legacy.html": "<!doctype html><html><body>legacy</body></html>\n",
            "panel.js": "const unused = 1;\n",
            "panel.css": "button { color: red; }\n",
        },
    )
    bad_pairs = {(f.rule, f.category) for f in inspect_artifact(bad_ui)}
    assert ("UI-S01", "UI_LEGACY_IFRAME_FORBIDDEN") in bad_pairs
    assert ("UI-S02", "UI_PANEL_BUNDLE_CONTRACT") in bad_pairs
    assert ("UI-S03", "UI_GLOBAL_STYLE_LEAK") in bad_pairs


def test_shared_library_source_wheel_and_staged_boundaries(tmp_path: Path) -> None:
    library = _write_plugin(
        tmp_path,
        pkg_name="shared_lib",
        keywords=["auto-mas-library"],
        deps=[],
        init_code="def shared(): return 42\n",
        readme="# Shared library\n",
    )
    plugin = _write_plugin(
        tmp_path,
        deps=["auto-mas-core>=0.1.0", "shared-lib>=0.1.0"],
        init_code=(
            "from auto_mas_core import BasePlugin\n"
            "from shared_lib import shared\n"
            "class Demo(BasePlugin):\n"
            "    helper = staticmethod(shared)\n"
            "PLUGIN = Demo\n"
        ),
    )
    wheel = tmp_path / "shared_lib-0.1.0-py3-none-any.whl"
    dist_info = "shared_lib-0.1.0.dist-info"
    init = "shared_lib/__init__.py"
    site = tmp_path / "site"

    def write_wheel() -> None:
        with zipfile.ZipFile(wheel, "w") as archive:
            archive.writestr(init, (library / "src" / init).read_bytes())
            archive.writestr(
                f"{dist_info}/METADATA",
                "Metadata-Version: 2.1\n"
                "Name: shared-lib\n"
                "Version: 0.1.0\n"
                "Keywords: auto-mas-library,auto-mas-id:sample_ok\n\n"
                "# Shared library\n",
            )
            archive.writestr(
                f"{dist_info}/WHEEL", "Wheel-Version: 1.0\nTag: py3-none-any\n"
            )
            write_record(archive, dist_info)
        with zipfile.ZipFile(wheel) as archive:
            archive.extractall(site)

    write_wheel()
    dist = PathDistribution(site / dist_info)
    assert not inspect_artifact(library, release_mode=True)
    only_lib = run_compliance_check(
        [wheel], run_runtime=True, candidate_origin="official"
    )
    assert only_lib.stage_status["runtime"] == "NOT_APPLICABLE"
    assert not only_lib.runtime_skips
    report = run_compliance_check([plugin, wheel], release_mode=True)
    assert not report.findings, report.findings
    assert not run_compliance_check([plugin], release_mode=True).findings
    assert inspect_staged_distribution(dist, site, release_mode=True) == ([], False)

    (library / "src" / init).write_text("import app.core\n", encoding="utf-8")
    write_wheel()
    staged_findings, blocked = inspect_staged_distribution(
        dist, site, release_mode=True
    )
    assert blocked
    for findings in (
        inspect_artifact(library, release_mode=True),
        inspect_artifact(wheel, release_mode=True),
        staged_findings,
    ):
        assert {(f.rule, f.severity, f.plugin_id) for f in findings} == {
            ("BASE-S05", "BLOCKER", None)
        }


def test_provided_service_lifecycle_bindings(tmp_path: Path) -> None:
    plugin = _write_plugin(
        tmp_path,
        init_code=(
            "from functools import partial as bind\n"
            "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
            "def module_callback(): pass\n"
            "class CallableFactory:\n"
            "    def __call__(self): pass\n"
            "class P(BasePlugin):\n"
            "    provides_services = {\n"
            "        'init': 'init_svc', 'pre': 'pre_svc', 'enable': 'enable_svc',\n"
            "        'none': 'none_svc', 'constant': 'const_svc', 'dict': 'dict_svc',\n"
            "        'later': 'later_svc', 'partial': 'partial_svc',\n"
            "        'module': 'module_svc', 'class': 'class_svc', 'alias': 'alias_svc',\n"
            "        'delegate': 'delegate_svc', 'factory': 'factory_svc',\n"
            "        'conditional': 'conditional_svc', 'overwritten': 'overwritten_svc',\n"
            "        'class_conditional': 'class_conditional_svc',\n"
            "        'private': '_svc', 'missing': 'missing_svc',\n"
            "    }\n"
            "    module_svc = module_callback\n"
            "    class_svc = CallableFactory\n"
            "    def class_handler(self): pass\n"
            "    alias_svc = class_handler\n"
            "    def overwritten_svc(self): pass\n"
            "    if configured:\n"
            "        class_conditional_svc = module_callback\n"
            "    def __init__(self, *, config=None, record=None):\n"
            "        super().__init__(config=config, record=record)\n"
            "        self.init_svc = lambda: None\n"
            "        self.none_svc = None\n"
            "        self.const_svc = 123\n"
            "        self.dict_svc = {}\n"
            "        self.later_svc = None\n"
            "    async def pre_enable(self):\n"
            "        self.pre_svc: object = lambda: None\n"
            "        self.later_svc = {}\n"
            "    async def on_enable(self):\n"
            "        self.enable_svc = self._svc\n"
            "        self.later_svc = self._svc\n"
            "        self.partial_svc = bind(self._svc)\n"
            "        self.delegate_svc = self._helper.run\n"
            "        self.factory_svc = make_cb()\n"
            "        self.overwritten_svc = None\n"
            "        if self.ready:\n"
            "            self.conditional_svc = self._svc\n"
            "        def register():\n"
            "            self.missing_svc = lambda: None\n"
            "    def _svc(self): pass\n"
            "class Dynamic(BasePlugin):\n"
            "    provides_services = {'dynamic': 'dynamic_svc'}\n"
            "    async def on_enable(self):\n"
            "        setattr(self, 'dynamic_svc', lambda: None)\n"
            "class Mixin:\n"
            "    def inherited_svc(self): pass\n"
            "class Inherited(BasePlugin, Mixin):\n"
            "    provides_services = {'inherited': 'inherited_svc'}\n"
            "PLUGIN = P\n"
        ),
    )
    assert [
        (f.actual, f.severity) for f in inspect_artifact(plugin) if f.rule == "BASE-S10"
    ] == [
        ("none_svc", "BLOCKER"),
        ("const_svc", "BLOCKER"),
        ("dict_svc", "BLOCKER"),
        ("delegate_svc", "WARN"),
        ("factory_svc", "WARN"),
        ("conditional_svc", "WARN"),
        ("overwritten_svc", "BLOCKER"),
        ("class_conditional_svc", "WARN"),
        ("_svc", "BLOCKER"),
        ("missing_svc", "BLOCKER"),
        ("dynamic_svc", "WARN"),
        ("inherited_svc", "WARN"),
    ]


def test_wheel_artifact_and_shadow_vs_legacy_exception(tmp_path: Path) -> None:
    """验证 .whl 零执行静态扫描、影子模式与存量豁免到期语义。"""
    whl = tmp_path / "automas_wheel_bad-0.1.0-py3-none-any.whl"
    with zipfile.ZipFile(whl, "w") as zf:
        zf.writestr(
            "automas_wheel_bad-0.1.0.dist-info/METADATA",
            "Metadata-Version: 2.1\n"
            "Name: automas-wheel-bad\n"
            "Version: 0.1.0\n"
            "Keywords: auto-mas-plugin,auto-mas-id:wheel_bad\n"
            "Requires-Dist: auto-mas-core>=0.1.0\n\n"
            '<!-- auto-mas:i18n {"display_name_i18n":{"zh-CN":"W"},"description_i18n":{"zh-CN":"D"},"tags_i18n":{"zh-CN":["T"]}} -->\n',
        )
        zf.writestr(
            "automas_wheel_bad-0.1.0.dist-info/WHEEL",
            "Wheel-Version: 1.0\nTag: py3-none-any\n",
        )
        zf.writestr(
            "wheel_bad/__init__.py",
            "from typing import TYPE_CHECKING\n"
            "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
            "if TYPE_CHECKING:\n"
            "    from auto_mas_core import NonExistentTypeSymbol\n"
            "class P(BasePlugin):\n"
            "    pass\n"
            "PLUGIN = P\n",
        )
        write_record(zf, "automas_wheel_bad-0.1.0.dist-info")
    report_shadow = run_compliance_check([whl], enforcement="shadow")
    assert report_shadow.blocked is False
    assert any(f.category == "SDK_TYPE_EXPORT_MISSING" for f in report_shadow.findings)

    exc = LegacyException(
        plugin_id="wheel_bad",
        rule="BASE-S06",
        category="SDK_TYPE_EXPORT_MISSING",
        symbol="auto_mas_core.NonExistentTypeSymbol",
        expires_at=date.today() + timedelta(days=30),
        reason="transition",
    )
    adjusted, blocked = apply_policy(
        report_shadow.findings, mode="enforce-new", exceptions=[exc]
    )
    assert blocked is False
    assert any(f.exempted and f.severity == "WARN" for f in adjusted)

    expired_exc = LegacyException(
        plugin_id="wheel_bad",
        rule="BASE-S06",
        category="SDK_TYPE_EXPORT_MISSING",
        symbol="auto_mas_core.CollectionChangeEvent",
        expires_at=date.today() - timedelta(days=1),
        reason="expired",
    )
    _, blocked_expired = apply_policy(
        report_shadow.findings, mode="enforce-new", exceptions=[expired_exc]
    )
    assert blocked_expired is True

    exceptions = tmp_path / "exceptions.toml"
    exceptions.write_text(
        "[[exception]]\n"
        f"plugin_id = {json.dumps(exc.plugin_id)}\n"
        f"rule = {json.dumps(exc.rule)}\n"
        f"category = {json.dumps(exc.category)}\n"
        f"symbol = {json.dumps(exc.symbol)}\n"
        f"expires_at = {exc.expires_at.isoformat()}\n"
    )
    report = run_compliance_check(
        [whl], enforcement="enforce-new", exceptions_file=exceptions
    )
    assert not report.blocked and report.stage_status["static"] == "PASS"
    assert report.rule_coverage["BASE-S06"] == "PASS"


def test_syntax_error_leaves_ast_coverage_unverified(tmp_path):
    project = _write_plugin(tmp_path)
    (project / "src/sample_ok/broken.py").write_text("def broken(")
    report = run_compliance_check([project])
    assert report.blocked and report.rule_coverage["BASE-S04"] == "FAIL"
    assert all(
        report.rule_coverage[f"BASE-S{i:02}"] == "NOT_VERIFIED" for i in range(5, 14)
    )
    assert all(
        report.rule_coverage[f"GAME-S{i:02}"] == "NOT_VERIFIED" for i in range(1, 4)
    )


def test_regression_5_non_table_project_does_not_abort_batch(tmp_path: Path) -> None:
    """回归 #5：非表格 [project] 元数据应产出 BASE-S01 诊断，绝不抛 AttributeError 炸断整批。"""
    broken = tmp_path / "broken_toml"
    broken.mkdir(parents=True)
    (broken / "pyproject.toml").write_text(
        'project = "not-a-table"\n', encoding="utf-8"
    )
    good = _write_plugin(tmp_path, plugin_id="batch_good", pkg_name="batch_good")

    report = run_compliance_check([broken, good], enforcement="enforce-new")
    assert any(
        f.rule == "BASE-S01" and "broken_toml" in f.file for f in report.findings
    )
    assert not any("batch_good" in f.file for f in report.findings)


def test_dev_and_release_checks_use_actual_sdk_without_environment_override(
    tmp_path: Path, monkeypatch
) -> None:
    """开发、发行校验都使用同一 SDK 声明，不被环境变量伪装成兼容版本。"""
    from app.plugin.uv.environment import effective_core_version

    actual = effective_core_version()
    proj = _write_plugin(
        tmp_path,
        plugin_id="beta2_plugin",
        pkg_name="beta2_plugin",
        deps=[f"auto-mas-core=={actual}"],
    )
    monkeypatch.setenv("AUTO_MAS_DEV_CORE_VERSION", "99.0")
    dev_report = run_compliance_check([proj], release_mode=False)
    assert not any(f.category == "CORE_VERSION_MISMATCH" for f in dev_report.findings)
    assert dev_report.host_core_version == actual

    monkeypatch.delenv("AUTO_MAS_DEV_CORE_VERSION", raising=False)
    prod_report = run_compliance_check([proj], release_mode=True)
    assert not any(f.category == "CORE_VERSION_MISMATCH" for f in prod_report.findings)
    assert prod_report.host_core_version == actual


def test_regression_4_and_5_shared_dev_allowlist_and_loader_quarantine(
    tmp_path: Path, monkeypatch
) -> None:
    """回归 #4 & #5：开发白名单供预检与宿主 discover 共用；单候选违约仅拦自己不拖死健康插件。"""
    from app.plugin.runtime.dev_selection import (
        is_local_source_selected,
        selected_dev_plugins,
    )

    p1 = _write_plugin(tmp_path, plugin_id="plug_one", pkg_name="plug_one")
    p2 = _write_plugin(tmp_path, plugin_id="plug_two", pkg_name="plug_two")
    core_dir = tmp_path / "auto_mas_core"
    core_dir.mkdir()

    monkeypatch.setenv("AUTO_MAS_DEV_PLUGINS", "plug_one")
    selected = selected_dev_plugins(tmp_path)
    assert selected is not None
    assert is_local_source_selected(p1, selected) is True
    assert is_local_source_selected(core_dir, selected) is True
    assert is_local_source_selected(p2, selected) is False

    # 未配置时保持默认全量扫描（返回 None）；配置语法错或 plugins 类型错时只保留核心，绝不回退全量扫描
    monkeypatch.delenv("AUTO_MAS_DEV_PLUGINS", raising=False)
    assert selected_dev_plugins(tmp_path) is None

    toml_file = tmp_path / ".automas-dev-plugins.toml"
    toml_file.write_text("plugins = [\n", encoding="utf-8")
    bad_syntax = selected_dev_plugins(tmp_path)
    assert bad_syntax == {"auto_mas_core"}
    assert is_local_source_selected(core_dir, bad_syntax) is True
    assert is_local_source_selected(p1, bad_syntax) is False
    assert is_local_source_selected(p2, bad_syntax) is False

    for invalid_toml in ('plugins = "plug_one"\n', "plugins = [123]\n", "other = 1\n"):
        toml_file.write_text(invalid_toml, encoding="utf-8")
        bad_type = selected_dev_plugins(tmp_path)
        assert bad_type == {"auto_mas_core"}
        assert is_local_source_selected(p1, bad_type) is False
        assert is_local_source_selected(p2, bad_type) is False

    toml_file.write_text('plugins = ["plug_two"]\n', encoding="utf-8")
    valid_toml = selected_dev_plugins(tmp_path)
    assert valid_toml == {"auto_mas_core", "plug_two"}
    assert is_local_source_selected(p1, valid_toml) is False
    assert is_local_source_selected(p2, valid_toml) is True
    toml_file.unlink()

    # 验证 loader 开发期合规门禁仅拦截单个坏候选，不执行其顶层代码
    marker = tmp_path / "bad_executed.txt"
    bad = _write_plugin(
        tmp_path,
        plugin_id="bad_isolated",
        pkg_name="bad_isolated",
        init_code=(
            "from pathlib import Path\n"
            f"Path({str(marker)!r}).write_text('RAN')\n"
            "from app.core import Config\n"
            "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
            "class B(BasePlugin): pass\n"
            "PLUGIN = B\n"
        ),
    )
    from app.models.config import PluginRecord
    from app.plugin.errors import PluginPrecheckError
    from app.plugin.runtime import loader

    monkeypatch.setenv("AUTO_MAS_PLUGIN_DEV_COMPLIANCE", "1")
    rec = PluginRecord()
    rec.info.plugin_name = "bad_isolated"
    rec.info.import_name = "bad_isolated"
    rec.info.source = "local"
    rec._project_dir = (bad / "src").resolve()

    raised = False
    try:
        loader.load(rec)
    except PluginPrecheckError as exc:
        raised = True
        assert "静态合规检查" in str(exc)
    assert raised is True
    assert not marker.exists(), "坏候选在合规拦截前不得执行任何顶层代码"


def test_blocker_2_uninstallable_wheel_rejected_and_exact_sha_uv_install_passes(
    tmp_path: Path,
) -> None:
    """回归 Blocker #2：Requires-Python/平台标签不兼容的 wheel 必须阻断；合法 wheel 通过真实 uv 离线安装。"""
    import zipfile

    def make_whl(
        name: str,
        plugin_id: str,
        *,
        requires_python: str = ">=3.12",
        wheel_tag: str = "py3-none-any",
    ) -> Path:
        safe = name.replace("-", "_")
        dist_info = f"{safe}-0.1.0.dist-info"
        whl = tmp_path / f"{safe}-0.1.0-{wheel_tag}.whl"
        with zipfile.ZipFile(whl, "w") as zf:
            zf.writestr(
                f"{dist_info}/METADATA",
                "\n".join(
                    [
                        "Metadata-Version: 2.1",
                        f"Name: {name}",
                        "Version: 0.1.0",
                        f"Requires-Python: {requires_python}",
                        f"Keywords: auto-mas-plugin, auto-mas-id:{plugin_id}",
                        "Requires-Dist: auto-mas-core>=5.9.0b1,<6",
                        "",
                        '<!-- auto-mas:i18n {"display_name_i18n":{"zh-CN":"D"},"description_i18n":{"zh-CN":"D"},"tags_i18n":{"zh-CN":["d"]}} -->',
                        "",
                    ]
                ),
            )
            zf.writestr(
                f"{dist_info}/WHEEL",
                f"Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: {wheel_tag}\n",
            )
            zf.writestr(
                f"{safe}/__init__.py",
                "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
                "__all__ = ['PLUGIN', 'PLUGIN_API_VERSION']\n"
                "class Demo(BasePlugin):\n"
                "    pass\n"
                "PLUGIN = Demo\n",
            )
            write_record(zf, dist_info)
        return whl

    py313 = make_whl("py313-only", "py313_only", requires_python=">=3.13")
    rep_py = run_compliance_check(
        [py313],
        install_deps=True,
        no_index=True,
        enforcement="enforce-strict",
        target_python_version="3.12.13",
    )
    assert rep_py.blocked is True
    assert rep_py.stage_status["static"] == "FAIL"
    assert any(f.category == "WHEEL_PYTHON_INCOMPATIBLE" for f in rep_py.findings)

    wrong_plat = make_whl(
        "wrong-plat",
        "wrong_plat",
        requires_python=">=3.12",
        wheel_tag="cp312-cp312-macosx_11_0_arm64",
    )
    rep_plat = run_compliance_check(
        [wrong_plat],
        install_deps=True,
        no_index=True,
        enforcement="enforce-strict",
    )
    assert rep_plat.blocked is True
    assert any(f.category == "WHEEL_TAG_INCOMPATIBLE" for f in rep_plat.findings)

    valid_whl = make_whl("good-exact-whl", "good_exact_whl")
    rep_ok = run_compliance_check(
        [valid_whl],
        install_deps=True,
        no_index=True,
        enforcement="enforce-strict",
        release_mode=True,
    )
    assert rep_ok.blocked is False, [str(f) for f in rep_ok.findings]
    assert rep_ok.stage_status["static"] == "PASS"
    assert rep_ok.provenance[0].wheel_sha256 is not None


def test_blocker_5_community_source_build_blocked_without_executing_backend(
    tmp_path: Path,
) -> None:
    """回归 Blocker #5：社区源码候选未显式允许隔离构建时，禁止执行 PEP 517 构建后端。"""
    marker = tmp_path / "backend_ran.txt"
    cand = tmp_path / "evil_backend_pkg"
    (cand / "src" / "evil_backend_pkg").mkdir(parents=True)
    (cand / "evil_backend.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran')\n",
        encoding="utf-8",
    )
    (cand / "pyproject.toml").write_text(
        '[build-system]\nrequires=["setuptools"]\nbuild-backend="evil_backend"\nbackend-path=["."]\n\n'
        '[project]\nname="evil-backend-pkg"\nversion="0.1.0"\nrequires-python=">=3.12"\n'
        'keywords=["auto-mas-plugin","auto-mas-id:evil_backend_pkg"]\n'
        'dependencies=["auto-mas-core>=5.9.0b1,<6"]\n',
        encoding="utf-8",
    )
    (cand / "src" / "evil_backend_pkg" / "__init__.py").write_text(
        "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
        "__all__ = ['PLUGIN', 'PLUGIN_API_VERSION']\n"
        "class P(BasePlugin): pass\nPLUGIN = P\n",
        encoding="utf-8",
    )
    rep = run_compliance_check(
        [cand],
        candidate_origin="community",
        build_wheels=True,
        allow_source_build=False,
        enforcement="enforce-new",
    )
    assert rep.blocked is True
    assert not marker.exists(), "只读扫描阶段绝不得执行社区源码的构建后端"
    assert any(f.category == "COMMUNITY_SOURCE_BUILD_FORBIDDEN" for f in rep.findings)

    # 进一步验证 _uv_solve_check 强制 --only-binary :all:，绝不编译 sdist 依赖；
    # 以及 compile() 捕获能通过 ast.parse 但无法编译的顶层 return。
    import tarfile

    sdist_dir = tmp_path / "sdist_links"
    sdist_dir.mkdir()
    sdist_root = tmp_path / "sdist_src" / "only_sdist_dep-1.0.0"
    sdist_root.mkdir(parents=True)
    sdist_marker = tmp_path / "sdist_setup_ran.txt"
    (sdist_root / "setup.py").write_text(
        f"from pathlib import Path\nPath({str(sdist_marker)!r}).write_text('RAN')\n",
        encoding="utf-8",
    )
    (sdist_root / "PKG-INFO").write_text(
        "Metadata-Version: 2.1\nName: only-sdist-dep\nVersion: 1.0.0\n",
        encoding="utf-8",
    )
    with tarfile.open(sdist_dir / "only_sdist_dep-1.0.0.tar.gz", "w:gz") as tf:
        tf.add(sdist_root, arcname=sdist_root.name)

    dep_plug = _write_plugin(
        tmp_path,
        plugin_id="sdist_consumer",
        pkg_name="sdist_consumer",
        deps=["auto-mas-core>=5.9.0b1,<6", "only-sdist-dep==1.0.0"],
    )
    rep_sdist = run_compliance_check(
        [dep_plug],
        verify_index_with_uv=True,
        find_links=[sdist_dir],
        no_index=True,
        enforcement="enforce-strict",
    )
    assert rep_sdist.blocked is True
    assert not sdist_marker.exists(), (
        "依赖求解阶段必须禁源码构建，不得执行 sdist setup.py"
    )

    uncompilable = _write_plugin(
        tmp_path,
        plugin_id="uncompilable_src",
        pkg_name="uncompilable_src",
        init_code=(
            "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
            "return 1\n"
            "class U(BasePlugin): pass\nPLUGIN = U\n"
        ),
    )
    rep_compile = run_compliance_check([uncompilable], enforcement="enforce-new")
    assert rep_compile.blocked is True
    assert any(f.rule == "BASE-S04" for f in rep_compile.findings)


def test_select_platform_wheels_filters_multi_platform_and_keeps_unmatched(
    tmp_path: Path,
) -> None:
    """回归 Fix B：多平台产物只选匹配本平台的最佳 wheel；单包或本平台缺包绝不静默跳过。"""
    import sys

    from packaging.tags import sys_tags

    from app.plugin.compliance import select_platform_wheels

    native_tag = str(next(sys_tags()))
    foreign_a = (
        "cp312-cp312-manylinux_2_17_x86_64"
        if sys.platform == "win32"
        else "cp312-cp312-win_amd64"
    )
    foreign_b = "cp312-cp312-macosx_14_0_arm64"

    # (a) 同一版本的多平台变体：命中本平台最佳变体并跳过其余平台
    w_native = tmp_path / f"demo_pkg-1.0.0-{native_tag}.whl"
    w_foreign_a = tmp_path / f"demo_pkg-1.0.0-{foreign_a}.whl"
    w_foreign_b = tmp_path / f"demo_pkg-1.0.0-{foreign_b}.whl"
    selected, skipped = select_platform_wheels([w_foreign_a, w_native, w_foreign_b])
    assert selected == [w_native]
    assert set(skipped) == {w_foreign_a.name, w_foreign_b.name}

    # (b) 仅含单个不兼容 wheel：原样保留，交由 WHEEL_TAG_INCOMPATIBLE 拦截
    solo = tmp_path / f"solo_pkg-1.0.0-{foreign_a}.whl"
    sel_solo, skip_solo = select_platform_wheels([solo])
    assert sel_solo == [solo]
    assert skip_solo == []

    # (c) 多平台变体但本平台 0 匹配：保留首个触发不兼容拦截，不因重复变体误报重名
    miss_a = tmp_path / f"miss_pkg-1.0.0-{foreign_a}.whl"
    miss_b = tmp_path / f"miss_pkg-1.0.0-{foreign_b}.whl"
    sel_miss, skip_miss = select_platform_wheels([miss_a, miss_b])
    assert len(sel_miss) == 1
    assert sel_miss[0] == min(miss_a, miss_b, key=lambda p: p.name)
    assert len(skip_miss) == 1

    # (d) 同包不同版本：不合并，保留两份让批次重名规则拦截
    v1 = tmp_path / "dup_pkg-1.0.0-py3-none-any.whl"
    v2 = tmp_path / "dup_pkg-2.0.0-py3-none-any.whl"
    sel_dup, skip_dup = select_platform_wheels([v1, v2])
    assert sel_dup == [v1, v2]
    assert skip_dup == []

    # (e) 同一平台最高优先级并列（如 build 1 与 build 2）：全部保留交给重名检查，不静默择一
    b1 = tmp_path / f"tie_pkg-1.0.0-1-{native_tag}.whl"
    b2 = tmp_path / f"tie_pkg-1.0.0-2-{native_tag}.whl"
    tie_foreign = tmp_path / f"tie_pkg-1.0.0-{foreign_a}.whl"
    sel_tie, skip_tie = select_platform_wheels([b1, b2, tie_foreign])
    assert sel_tie == [b1, b2]
    assert skip_tie == [tie_foreign.name]


def test_css_selector_lists_and_vue_scoping(tmp_path: Path) -> None:
    plugin = _write_plugin(
        tmp_path,
        ui_files={
            "manifest.json": (
                '{"manifestVersion":1,"pages":{"main":{"web":{"entry":"main.js",'
                '"panelApi":2,"styles":["main.css"]}}},"bindings":[]}'
            ),
            "main.js": "var __AUTO_MAS_PLUGIN_MODULE__ = {};",
            "main.css": (
                '.mas-plugin-sample_ok :where([title=";,{}"], :is(.ant-select-lg, .ant-btn)) {}\n'
                "[data-plugin-id='sample_ok'] .a\\,.ant-btn {}\n"
                "@scope (.mas-plugin-sample_ok:is(.one, .two), .other) { button {} }\n"
                ".my-card[data-v-1a2b3c4d] {}\n"
                ".foo[data-v-1a2b3c4d] .ant-select, [data-v-ABCD] button {}\n"
                "[data-v-1a2b3c4d] :root, body [data-v-1a2b3c4d], *[data-v-1a2b3c4d] {}\n"
                '*:focus-visible, *:hover, *::before, *[type="text"], *.foo {}\n'
                '.mas-plugin-sample_ok *:focus-visible, [data-plugin-id="sample_ok"] *::before {}\n'
                ':is(.mas-plugin-sample_ok, [data-plugin-id="sample_ok"]) .ant-btn {}\n'
                ':where(.mas-plugin-sample_ok, :is([data-plugin-id="sample_ok"])) *:focus-visible {}\n'
                ":is(.mas-plugin-sample_ok, .other-panel) .ant-btn {}\n"
                ":not(.mas-plugin-sample_ok) .ant-btn {}\n"
                ":has(.mas-plugin-sample_ok) .ant-btn {}\n"
                ":where(.mas-plugin-sample_ok, ) .ant-btn {}\n"
                ".malformed) {}\n"
                ".ant-btn {}\n"
            ),
        },
    )
    assert [
        (f.actual, f.severity) for f in inspect_artifact(plugin) if f.rule == "UI-S03"
    ] == [
        ("button", "BLOCKER"),
        (".foo[data-v-1a2b3c4d] .ant-select", "WARN"),
        ("[data-v-ABCD] button", "WARN"),
        ("[data-v-1a2b3c4d] :root", "BLOCKER"),
        ("body [data-v-1a2b3c4d]", "BLOCKER"),
        ("*[data-v-1a2b3c4d]", "BLOCKER"),
        ("*:focus-visible", "BLOCKER"),
        ("*:hover", "BLOCKER"),
        ("*::before", "BLOCKER"),
        ('*[type="text"]', "BLOCKER"),
        ("*.foo", "BLOCKER"),
        (":is(.mas-plugin-sample_ok, .other-panel) .ant-btn", "BLOCKER"),
        (":not(.mas-plugin-sample_ok) .ant-btn", "BLOCKER"),
        (":has(.mas-plugin-sample_ok) .ant-btn", "BLOCKER"),
        (":where(.mas-plugin-sample_ok, ) .ant-btn", "BLOCKER"),
        (".ant-btn", "BLOCKER"),
    ]


def test_css_at_scope_and_init_signature_boundaries(tmp_path: Path) -> None:
    """回归：CSS @scope 合法根放行/错根拦截，以及仅位置参数或多余必填关键字参数的 __init__ 拦截。"""
    from app.plugin.compliance.static_ui import check_ui_manifest_and_assets

    manifest = (
        '{"manifestVersion":1,"pages":{"main":{"web":{"entry":"main.js","panelApi":2,"styles":["main.css"]}}},"bindings":[]}'
    ).encode("utf-8")
    good_js = (
        b"globalThis.__AUTO_MAS_PLUGIN_MODULE__ = { setup() { return () => null } };"
    )

    # 1. #2326 官方示例写法 @scope (.mas-plugin-root[data-plugin-id='demo15']) 与无引号属性选择器均应放行
    good_css = (
        b"@layer components {\n"
        b"  @scope (.mas-plugin-root[data-plugin-id='demo15']) {\n"
        b"    button { color: inherit; }\n"
        b"  }\n"
        b"}\n"
        b"[data-plugin-id=demo15] .ant-select { min-width: 120px; }\n"
    )
    ok_findings = check_ui_manifest_and_assets(
        {
            "demo/ui/manifest.json": manifest,
            "demo/ui/main.js": good_js,
            "demo/ui/main.css": good_css,
        },
        "demo/ui/manifest.json",
        prefix="",
        plugin_id="demo15",
    )
    assert not any(f.rule == "UI-S03" for f in ok_findings)

    # 错误 @scope 根容器内的全局标签选择器必须被拦截
    bad_css = b"@scope (.other-root) { button { color: red; } }\n"
    bad_findings = check_ui_manifest_and_assets(
        {
            "demo/ui/manifest.json": manifest,
            "demo/ui/main.js": good_js,
            "demo/ui/main.css": bad_css,
        },
        "demo/ui/manifest.json",
        prefix="",
        plugin_id="demo15",
    )
    assert any(f.rule == "UI-S03" for f in bad_findings)

    # 2. __init__ 位置专用或多余必填关键字参数必须被 BASE-S09 拦截；合法仅关键字参数放行
    posonly = _write_plugin(
        tmp_path,
        plugin_id="posonly_init",
        pkg_name="posonly_init",
        init_code=(
            "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
            "__all__ = ['PLUGIN', 'PLUGIN_API_VERSION']\n"
            "class P(BasePlugin):\n"
            "    def __init__(self, config=None, record=None, /):\n"
            "        super().__init__(config=config, record=record)\n"
            "PLUGIN = P\n"
        ),
    )
    extra_kw = _write_plugin(
        tmp_path,
        plugin_id="extra_kw_init",
        pkg_name="extra_kw_init",
        init_code=(
            "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
            "__all__ = ['PLUGIN', 'PLUGIN_API_VERSION']\n"
            "class P(BasePlugin):\n"
            "    def __init__(self, config=None, record=None, *, secret):\n"
            "        super().__init__(config=config, record=record)\n"
            "PLUGIN = P\n"
        ),
    )
    valid_kw = _write_plugin(
        tmp_path,
        plugin_id="valid_kw_init",
        pkg_name="valid_kw_init",
        init_code=(
            "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
            "__all__ = ['PLUGIN', 'PLUGIN_API_VERSION']\n"
            "class P(BasePlugin):\n"
            "    def __init__(self, *, config=None, record=None):\n"
            "        super().__init__(config=config, record=record)\n"
            "PLUGIN = P\n"
        ),
    )
    assert any(f.rule == "BASE-S09" for f in run_compliance_check([posonly]).findings)
    assert any(f.rule == "BASE-S09" for f in run_compliance_check([extra_kw]).findings)
    assert not any(
        f.rule == "BASE-S09" for f in run_compliance_check([valid_kw]).findings
    )


def test_external_wheel_check_pins_target_sdk_and_blocks_future_sdk_bypass(
    tmp_path: Path,
) -> None:
    """外部 wheel 检查必须将目标宿主 SDK 绑定为唯一可选版本，索引出现未来 SDK 也不得绕过。"""
    from app.plugin.compliance.sdk_manifest import load_sdk_manifest
    from app.plugin.compliance.static_packaging import (
        _write_synthetic_core_wheel,
        check_dependencies,
        extract_artifact,
        install_wheel_isolated,
    )

    def make_wheel(
        out_dir: Path,
        *,
        pkg: str,
        version: str,
        requires: tuple[str, ...] = (),
        keywords: str = "",
        code: str = "VALUE = 1\n",
    ) -> Path:
        safe = pkg.replace("-", "_")
        whl = out_dir / f"{safe}-{version}-py3-none-any.whl"
        meta_lines = [
            "Metadata-Version: 2.1",
            f"Name: {pkg}",
            f"Version: {version}",
        ]
        if keywords:
            meta_lines.append(f"Keywords: {keywords}")
        meta_lines.extend(f"Requires-Dist: {req}" for req in requires)
        with zipfile.ZipFile(whl, "w") as zf:
            zf.writestr(f"{safe}/__init__.py", code)
            zf.writestr(
                f"{safe}-{version}.dist-info/METADATA",
                "\n".join(meta_lines) + "\n\n# Demo\n",
            )
            zf.writestr(
                f"{safe}-{version}.dist-info/WHEEL",
                "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
            )
            write_record(zf, f"{safe}-{version}.dist-info")
        return whl

    idx = tmp_path / "offline_index"
    idx.mkdir()
    _write_synthetic_core_wheel(idx, "5.10.0b1")
    make_wheel(
        idx,
        pkg="helper-future-sdk",
        version="1.0.0",
        requires=("auto-mas-core>=5.10.0b2,<6",),
    )

    plugin_whl = make_wheel(
        tmp_path,
        pkg="automas-future-bypass",
        version="0.1.0",
        keywords="auto-mas-plugin,auto-mas-id:future_bypass",
        requires=("auto-mas-core>=5.10.0b1,<6", "helper-future-sdk==1.0.0"),
        code=(
            "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
            "__all__ = ['PLUGIN', 'PLUGIN_API_VERSION']\n"
            "class Demo(BasePlugin): pass\n"
            "PLUGIN = Demo\n"
        ),
    )

    manifest = load_sdk_manifest(
        REPO_ROOT, production=True, core_version="v5.10.0-beta.1"
    )
    art = extract_artifact(plugin_whl, release_mode=True)

    # 1. 索引仅含 beta.1：依赖求解和真实安装均必须拒绝
    compile_f1 = check_dependencies(
        art,
        manifest,
        verify_index_with_uv=True,
        find_links=[idx],
        no_index=True,
    )
    assert any(f.severity in {"BLOCKER", "ERROR"} for f in compile_f1)
    install_f1 = install_wheel_isolated(
        art,
        tmp_path / "site_beta1_only",
        manifest,
        find_links=[idx],
        no_index=True,
    )
    assert any(f.severity in {"BLOCKER", "ERROR"} for f in install_f1)

    # 2. 索引补入未来 SDK beta.2：仍必须严格绑定目标 beta.1，两种检查均拒绝该插件
    _write_synthetic_core_wheel(idx, "5.10.0b2")
    compile_f2 = check_dependencies(
        art,
        manifest,
        verify_index_with_uv=True,
        find_links=[idx],
        no_index=True,
    )
    assert any(f.severity in {"BLOCKER", "ERROR"} for f in compile_f2)
    install_f2 = install_wheel_isolated(
        art,
        tmp_path / "site_with_beta2",
        manifest,
        find_links=[idx],
        no_index=True,
    )
    assert any(f.severity in {"BLOCKER", "ERROR"} for f in install_f2)


def test_ui_classic_script_module_export_detection() -> None:
    """UI-S02 正确放行各类 classic script / IIFE / UMD 全局导出，并继续拦截无效导出。"""
    from app.plugin.compliance.static_ui import check_ui_manifest_and_assets

    manifest = (
        '{"manifestVersion":1,"pages":{"main":{"web":{"entry":"main.js","panelApi":2}}},"bindings":[]}'
    ).encode("utf-8")

    def audit(js_code: str) -> list[str]:
        findings = check_ui_manifest_and_assets(
            {
                "demo/ui/manifest.json": manifest,
                "demo/ui/main.js": js_code.encode("utf-8"),
            },
            "demo/ui/manifest.json",
            prefix="",
            plugin_id="demo_ui",
        )
        return [f.error for f in findings if f.rule == "UI-S02"]

    # 合法 classic script 导出形式：全部应放行
    valid_bundles = {
        "explicit_globalThis": (
            "globalThis.__AUTO_MAS_PLUGIN_MODULE__ = { setup() { return () => null } };"
        ),
        "explicit_window_bracket": (
            "window['__AUTO_MAS_PLUGIN_MODULE__'] = { setup() { return () => null } };"
        ),
        "explicit_define_property": (
            "Object.defineProperty(globalThis, '__AUTO_MAS_PLUGIN_MODULE__', { value: { setup() { return () => null } } });"
        ),
        "vite_rollup_iife_var": (
            "var __AUTO_MAS_PLUGIN_MODULE__ = (function (vue) {\n"
            '  "use strict";\n'
            "  return { setup() { return () => vue.h('div'); } };\n"
            "})(__AUTO_MAS_HOST__.vue);\n"
        ),
        "minified_strict_iife_var": (
            '"use strict";var __AUTO_MAS_PLUGIN_MODULE__=function(e){return{setup(){return()=>e.h("div")}}}(__AUTO_MAS_HOST__.vue);'
        ),
        "esbuild_iife_var_arrow": (
            "var __AUTO_MAS_PLUGIN_MODULE__ = (() => ({ setup() { return () => null; } }))();"
        ),
        "hoisted_top_var_then_assign": (
            "var __AUTO_MAS_PLUGIN_MODULE__;\n"
            "(function () { __AUTO_MAS_PLUGIN_MODULE__ = { setup() { return () => null; } }; })();"
        ),
        "rollup_extend_top_this": (
            "this.__AUTO_MAS_PLUGIN_MODULE__ = this.__AUTO_MAS_PLUGIN_MODULE__ || {};\n"
            "(function (exports) { exports.default = { setup() { return () => null; } }; })(this.__AUTO_MAS_PLUGIN_MODULE__);"
        ),
        "top_bare_global_assign": (
            "__AUTO_MAS_PLUGIN_MODULE__ = { setup() { return () => null; } };"
        ),
        "rollup_umd_unminified": (
            "(function (global, factory) {\n"
            "  typeof exports === 'object' && typeof module !== 'undefined' ? module.exports = factory() :\n"
            "  typeof define === 'function' && define.amd ? define(factory) :\n"
            "  (global = typeof globalThis !== 'undefined' ? globalThis : global || self, global.__AUTO_MAS_PLUGIN_MODULE__ = factory());\n"
            "})(this, function () { return { setup() { return () => null; } }; });"
        ),
        "rollup_umd_minified": (
            '!function(e,t){"object"==typeof exports&&"undefined"!=typeof module?module.exports=t():'
            '"function"==typeof define&&define.amd?define(t):'
            '(e="undefined"!=typeof globalThis?globalThis:e||self).__AUTO_MAS_PLUGIN_MODULE__=t()}'
            "(this,function(){return{setup(){return()=>null}}});"
        ),
        "webpack_umd_self": (
            "(function webpackUniversalModuleDefinition(root, factory) {\n"
            "  root['__AUTO_MAS_PLUGIN_MODULE__'] = factory();\n"
            "})(self, function () { return { setup() { return () => null; } }; });"
        ),
        "iife_globalThis_arg": (
            "(function (g) { g.__AUTO_MAS_PLUGIN_MODULE__ = { setup() { return () => null; } }; })(globalThis);"
        ),
        "multiline_template_not_esm": (
            "var __AUTO_MAS_PLUGIN_MODULE__ = (function () {\n"
            "  const help = `\nexport default example\nimport foo from 'bar'\n`;\n"
            "  return { setup() { return () => help; } };\n"
            "})();"
        ),
    }
    for name, code in valid_bundles.items():
        msgs = audit(code)
        assert not msgs, f"{name} 不应误报 UI-S02，实际：{msgs}"

    # 无效导出形式：必须继续拦截 UI-S02
    invalid_bundles = {
        "top_level_const": (
            "const __AUTO_MAS_PLUGIN_MODULE__ = { setup() { return () => null; } };"
        ),
        "top_level_let": (
            "let __AUTO_MAS_PLUGIN_MODULE__ = { setup() { return () => null; } };"
        ),
        "function_local_var": (
            "(function () { var __AUTO_MAS_PLUGIN_MODULE__ = { setup() { return () => null; } }; })();"
        ),
        "comparison_only": (
            "if (globalThis.__AUTO_MAS_PLUGIN_MODULE__ === undefined) { console.log('none'); }"
        ),
        "comment_only": (
            "// globalThis.__AUTO_MAS_PLUGIN_MODULE__ = { setup() { return () => null; } };\n"
            "/* var __AUTO_MAS_PLUGIN_MODULE__ = {}; */\n"
            "console.log('noop');"
        ),
        "string_literal_only": (
            'const msg = "var __AUTO_MAS_PLUGIN_MODULE__ = {}; globalThis.__AUTO_MAS_PLUGIN_MODULE__ = 1;";'
        ),
        "unrelated_local_object": (
            "const box = {}; box.__AUTO_MAS_PLUGIN_MODULE__ = { setup() { return () => null; } };"
        ),
    }
    for name, code in invalid_bundles.items():
        msgs = audit(code)
        assert any(
            "未向 `globalThis.__AUTO_MAS_PLUGIN_MODULE__` 导出" in m for m in msgs
        ), f"{name} 必须被拦截 UI-S02 未导出，实际：{msgs}"


def test_corrupt_wheel_short_circuits_without_cascading_dep_errors(
    tmp_path: Path,
) -> None:
    """回归：损坏 .whl 在 extract_artifact 失败后应早退，不产生 BASE-S02/S03 级联误报。"""
    bad_whl = tmp_path / "broken_pkg-1.0.0-py3-none-any.whl"
    bad_whl.write_bytes(b"not-a-valid-zip")
    report = run_compliance_check([bad_whl], enforcement="enforce-strict")
    assert report.blocked and not report.tool_error
    assert [f.rule for f in report.findings] == ["BASE-S01"]
    assert report.rule_coverage["BASE-S01"] == "FAIL"
    assert report.rule_coverage["BASE-S02"] == "NOT_RUN"
    assert report.rule_coverage["BASE-S03"] == "NOT_RUN"


def test_uv_failure_storage_priority_plugin_id_and_bad_pyproject() -> None:
    """回归：磁盘故障优先于后端错误、_tool_failure 透传 plugin_id/actual、pyproject 解析错误归候选违规。"""
    import subprocess

    from app.plugin.compliance.static_packaging import _uv_failure

    disk_err = _uv_failure(
        subprocess.CompletedProcess(
            ["uv", "build"],
            2,
            "",
            "The build backend returned an error\nOSError: [Errno 28] No space left on device",
        ),
        stage="build",
        location="demo/pyproject.toml",
        plugin_id="demo_pkg",
    )
    assert disk_err.tool_error and disk_err.plugin_id == "demo_pkg"
    assert "RuntimeError" not in disk_err.error
    assert disk_err.actual and "No space left on device" in disk_err.actual

    bad_toml = _uv_failure(
        subprocess.CompletedProcess(
            ["uv", "build"],
            2,
            "",
            "error: Failed to parse: `pyproject.toml`\n  Caused by: invalid TOML",
        ),
        stage="build",
        location="demo/pyproject.toml",
        plugin_id="demo_pkg",
    )
    assert not bad_toml.tool_error
    assert bad_toml.category == "PACKAGING_METADATA_VIOLATION"
    assert bad_toml.plugin_id == "demo_pkg"


def test_target_platform_validates_tags_and_conditional_markers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """显式 target_platform 统一对齐选包、标签、条件依赖、离线 uv 求解与安装。"""

    def build_whl(
        name: str,
        pkg: str,
        *,
        wheel_tag: str,
        requires_python: str = ">=3.12",
        extra_requires: list[str] | None = None,
    ) -> Path:
        whl = tmp_path / f"{pkg}-0.1.0-{wheel_tag}.whl"
        dist_info = f"{pkg}-0.1.0.dist-info"
        requires = ["auto-mas-core>=5.9.0b1,<6", *(extra_requires or [])]
        meta = (
            "Metadata-Version: 2.1\n"
            f"Name: {name}\n"
            "Version: 0.1.0\n"
            f"Requires-Python: {requires_python}\n"
            f"Keywords: auto-mas-plugin,auto-mas-id:{pkg}\n"
            + "".join(f"Requires-Dist: {req}\n" for req in requires)
        )
        wheel_meta = (
            "Wheel-Version: 1.0\n"
            "Generator: test\n"
            "Root-Is-Purelib: true\n"
            f"Tag: {wheel_tag}\n"
        )
        init_src = (
            "from auto_mas_core import BasePlugin\n"
            "class DemoPlugin(BasePlugin):\n"
            "    pass\n"
            "PLUGIN = DemoPlugin\n"
        )
        with zipfile.ZipFile(whl, "w") as zf:
            zf.writestr(f"{pkg}/__init__.py", init_src)
            zf.writestr(f"{dist_info}/METADATA", meta)
            zf.writestr(f"{dist_info}/WHEEL", wheel_meta)
            write_record(zf, dist_info)
        return whl

    # 1. Linux ARM64 wheel：在 linux_aarch64 下通过静态与离线安装并忽略 win32 冲突依赖；在 linux_x86_64 下因架构不同阻断
    arm_whl = build_whl(
        "arm-demo",
        "arm_demo",
        wheel_tag="cp312-cp312-manylinux_2_17_aarch64",
        extra_requires=['pydantic==0.0.1; sys_platform == "win32"'],
    )
    rep_arm_ok = run_compliance_check(
        [arm_whl],
        install_deps=True,
        no_index=True,
        target_python_version="3.12",
        target_platform="linux_aarch64",
        enforcement="enforce-strict",
    )
    assert rep_arm_ok.blocked is False, [str(f) for f in rep_arm_ok.findings]
    assert rep_arm_ok.stage_status["install"] == "PASS"

    rep_arm_x64 = run_compliance_check(
        [arm_whl],
        target_python_version="3.12",
        target_platform="linux_x86_64",
        enforcement="enforce-strict",
    )
    assert rep_arm_x64.blocked is True
    assert any(f.category == "WHEEL_TAG_INCOMPATIBLE" for f in rep_arm_x64.findings)

    # 2. Windows x64 wheel：指定 target_platform=win_amd64 时，无论当前 runner 平台都必须激活 win32 条件依赖检查
    win_whl = build_whl(
        "win-demo",
        "win_demo",
        wheel_tag="py3-none-win_amd64",
        extra_requires=['pydantic==0.0.1; sys_platform == "win32"'],
    )
    rep_win_conflict = run_compliance_check(
        [win_whl],
        target_python_version="3.12",
        target_platform="win_amd64",
        enforcement="enforce-strict",
    )
    assert rep_win_conflict.blocked is True
    assert not any(
        f.category == "WHEEL_TAG_INCOMPATIBLE" for f in rep_win_conflict.findings
    )
    assert any(f.rule == "BASE-S03" for f in rep_win_conflict.findings)

    # 3. 兼容纯 Python wheel（py311-none-any + Requires-Python >=3.11）应通过，而 cp311-cp311 必须阻断
    py311_pure = build_whl(
        "py311-pure",
        "py311_pure",
        wheel_tag="py311-none-any",
        requires_python=">=3.11",
    )
    rep_py311_ok = run_compliance_check(
        [py311_pure],
        target_python_version="3.12",
        target_platform="win_amd64",
        enforcement="enforce-strict",
    )
    assert rep_py311_ok.blocked is False, [str(f) for f in rep_py311_ok.findings]

    bad_abi = build_whl(
        "bad-abi",
        "bad_abi",
        wheel_tag="cp311-cp311-win_amd64",
        requires_python=">=3.11",
    )
    rep_bad_abi = run_compliance_check(
        [bad_abi],
        target_python_version="3.12",
        target_platform="win_amd64",
        enforcement="enforce-strict",
    )
    assert rep_bad_abi.blocked is True
    assert any(f.category == "WHEEL_TAG_INCOMPATIBLE" for f in rep_bad_abi.findings)

    # 4. 离线 uv 求解与安装必须按同一个 target_platform 校验条件依赖（覆盖 sys_platform 与 Windows platform_machine=="AMD64"）
    empty_links = tmp_path / "empty-links"
    empty_links.mkdir()
    win_cond_whl = build_whl(
        "win-cond",
        "win_cond",
        wheel_tag="py3-none-any",
        extra_requires=['missing-win-only-pkg==1.0.0; sys_platform == "win32"'],
    )
    rep_uv_linux = run_compliance_check(
        [win_cond_whl],
        verify_index_with_uv=True,
        find_links=[empty_links],
        no_index=True,
        target_python_version="3.12",
        target_platform="linux_x86_64",
        enforcement="enforce-strict",
    )
    assert rep_uv_linux.blocked is False, [str(f) for f in rep_uv_linux.findings]

    rep_uv_win = run_compliance_check(
        [win_cond_whl],
        verify_index_with_uv=True,
        find_links=[empty_links],
        no_index=True,
        target_python_version="3.12",
        target_platform="win_amd64",
        enforcement="enforce-strict",
    )
    assert rep_uv_win.blocked is True
    assert rep_uv_win.tool_error is False
    assert any(f.rule == "BASE-S03" for f in rep_uv_win.findings)

    def build_dep_whl(dest_dir: Path, name: str, pkg: str, version: str) -> Path:
        whl = dest_dir / f"{pkg}-{version}-py3-none-any.whl"
        dist_info = f"{pkg}-{version}.dist-info"
        with zipfile.ZipFile(whl, "w") as zf:
            zf.writestr(f"{pkg}/__init__.py", f'VERSION = "{version}"\n')
            zf.writestr(
                f"{dist_info}/METADATA",
                f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
            )
            zf.writestr(
                f"{dist_info}/WHEEL",
                "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
            )
            write_record(zf, dist_info)
        return whl

    # 同一依赖对 Windows x64 与其他 Windows 架构声明互斥版本：uv 求解与安装必须只选正确那一条且不报冲突
    both_links = tmp_path / "dep-both"
    both_links.mkdir()
    build_dep_whl(both_links, "win-arch-dep", "win_arch_dep", "1.0.0")
    build_dep_whl(both_links, "win-arch-dep", "win_arch_dep", "2.0.0")
    only_v2_links = tmp_path / "dep-v2-only"
    only_v2_links.mkdir()
    build_dep_whl(only_v2_links, "win-arch-dep", "win_arch_dep", "2.0.0")
    only_v1_links = tmp_path / "dep-v1-only"
    only_v1_links.mkdir()
    build_dep_whl(only_v1_links, "win-arch-dep", "win_arch_dep", "1.0.0")

    win_mutex_whl = build_whl(
        "win-mutex-cond",
        "win_mutex_cond",
        wheel_tag="py3-none-any",
        extra_requires=[
            'win-arch-dep==1.0.0; sys_platform == "win32" and platform_machine == "AMD64"',
            'win-arch-dep==2.0.0; sys_platform == "win32" and platform_machine != "AMD64"',
        ],
    )
    # win_amd64 在两版均存在时应只选 1.0.0（不冲突）；仅 2.0.0 存在时求解和安装都必须失败
    for check_kwargs in (
        {"verify_index_with_uv": True},
        {"install_deps": True},
    ):
        rep_ok = run_compliance_check(
            [win_mutex_whl],
            find_links=[both_links],
            no_index=True,
            target_python_version="3.12",
            target_platform="win_amd64",
            enforcement="enforce-strict",
            **check_kwargs,
        )
        assert rep_ok.blocked is False, (
            check_kwargs,
            [str(f) for f in rep_ok.findings],
        )

        rep_miss_v1 = run_compliance_check(
            [win_mutex_whl],
            find_links=[only_v2_links],
            no_index=True,
            target_python_version="3.12",
            target_platform="win_amd64",
            enforcement="enforce-strict",
            **check_kwargs,
        )
        assert rep_miss_v1.blocked is True and rep_miss_v1.tool_error is False
        assert any(f.rule == "BASE-S03" for f in rep_miss_v1.findings)

        # win_arm64 在两版均存在时只选 2.0.0（不冲突）；仅 1.0.0 存在时求解和安装都必须失败
        rep_arm_mutex_ok = run_compliance_check(
            [win_mutex_whl],
            find_links=[both_links],
            no_index=True,
            target_python_version="3.12",
            target_platform="win_arm64",
            enforcement="enforce-strict",
            **check_kwargs,
        )
        assert rep_arm_mutex_ok.blocked is False, (
            check_kwargs,
            [str(f) for f in rep_arm_mutex_ok.findings],
        )

        rep_miss_v2 = run_compliance_check(
            [win_mutex_whl],
            find_links=[only_v1_links],
            no_index=True,
            target_python_version="3.12",
            target_platform="win_arm64",
            enforcement="enforce-strict",
            **check_kwargs,
        )
        assert rep_miss_v2.blocked is True and rep_miss_v2.tool_error is False
        assert any(f.rule == "BASE-S03" for f in rep_miss_v2.findings)

    # 在非 Windows 运行器上检查 Windows x64 时，不能依赖本机解释器的架构标记。
    with monkeypatch.context() as patch:
        patch.setattr(
            "app.plugin.compliance.static_packaging.current_runner_platform",
            lambda: "linux_x86_64",
        )
        for links, blocked in ((only_v1_links, False), (only_v2_links, True)):
            for check in ("verify_index_with_uv", "install_deps"):
                report = run_compliance_check(
                    [win_mutex_whl],
                    find_links=[links],
                    no_index=True,
                    target_python_version="3.12",
                    target_platform="win_amd64",
                    enforcement="enforce-strict",
                    **{check: True},
                )
                assert report.blocked is blocked and not report.tool_error, (
                    check,
                    links,
                    report.findings,
                )

    # 5. select_platform_wheels 指定 target_platform 时必须按目标平台（与 uv glibc 2.28 同基线）挑包
    multi_win = build_whl("multi-demo", "multi_demo", wheel_tag="cp312-cp312-win_amd64")
    multi_x64 = build_whl(
        "multi-demo", "multi_demo", wheel_tag="cp312-cp312-manylinux_2_17_x86_64"
    )
    multi_arm = build_whl(
        "multi-demo", "multi_demo", wheel_tag="cp312-cp312-manylinux_2_17_aarch64"
    )
    selected, skipped = select_platform_wheels(
        [multi_win, multi_x64, multi_arm],
        target_python_version="3.12",
        target_platform="linux_aarch64",
    )
    assert selected == [multi_arm]
    assert set(skipped) == {multi_win.name, multi_x64.name}

    # glibc 基线对齐：同包有 manylinux_2_28 与 manylinux_2_31 时选 2_28 且 uv 离线安装通过；单独 2_31 静态阻断
    glibc_228 = build_whl(
        "glibc-demo", "glibc_demo", wheel_tag="cp312-cp312-manylinux_2_28_x86_64"
    )
    glibc_231 = build_whl(
        "glibc-demo", "glibc_demo", wheel_tag="cp312-cp312-manylinux_2_31_x86_64"
    )
    glibc_selected, glibc_skipped = select_platform_wheels(
        [glibc_231, glibc_228],
        target_python_version="3.12",
        target_platform="linux_x86_64",
    )
    assert glibc_selected == [glibc_228]
    assert glibc_skipped == [glibc_231.name]
    rep_glibc_ok = run_compliance_check(
        glibc_selected,
        install_deps=True,
        no_index=True,
        target_python_version="3.12",
        target_platform="linux_x86_64",
        enforcement="enforce-strict",
    )
    assert rep_glibc_ok.blocked is False, [str(f) for f in rep_glibc_ok.findings]
    assert rep_glibc_ok.stage_status["install"] == "PASS"

    rep_glibc_231 = run_compliance_check(
        [glibc_231],
        target_python_version="3.12",
        target_platform="linux_x86_64",
        enforcement="enforce-strict",
    )
    assert rep_glibc_231.blocked is True
    assert any(f.category == "WHEEL_TAG_INCOMPATIBLE" for f in rep_glibc_231.findings)
