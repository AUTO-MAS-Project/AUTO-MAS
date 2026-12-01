"""Stage 1 静态零执行插件合规检查测试（覆盖 Base / Game / UI 及 Dot 负例）。"""

from __future__ import annotations

import json
import zipfile
from datetime import date, timedelta
from pathlib import Path

from app.plugin.compliance import inspect_artifact, run_compliance_check
from app.plugin.compliance.models import LegacyException, apply_policy

REPO_ROOT = Path(__file__).resolve().parents[2]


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
                "        return self._cache, third_party_obj._internal_detail, json.dumps({})\n"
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
            "panel.css": '[data-plugin-ui="sample_ok"] .card { padding: 8px; }\n',
        },
    )
    report = run_compliance_check([proj], enforcement="enforce-strict")
    assert report.findings == [], [str(f) for f in report.findings]
    assert report.blocked is False
    assert report.stage_status == {"static": "PASS", "runtime": "NOT_RUN"}
    assert report.market_credential is None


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
                "    from auto_mas_core import CollectionChangeEvent\n\n"
                "def ok_hint(ev: 'CollectionChangeEvent') -> None:\n"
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
            "PLUGIN = BadGame\n"
        ),
    )
    report = run_compliance_check([peer, bad])
    pairs = {(f.rule, f.category) for f in report.findings}
    assert (
        "BASE-S04",
        "CONTRACT_SIGNATURE_VIOLATION",
    ) in pairs  # 缺 PLUGIN_API_VERSION
    assert ("BASE-S05", "HOST_INTERNAL_IMPORT") in pairs
    assert ("BASE-S05", "CROSS_PLUGIN_IMPLEMENTATION") in pairs
    assert ("BASE-S09", "CONTRACT_SIGNATURE_VIOLATION") in pairs
    assert ("BASE-S10", "CONTRACT_SIGNATURE_VIOLATION") in pairs
    assert ("BASE-S11", "CONTRACT_SIGNATURE_VIOLATION") in pairs
    assert ("GAME-S01", "GAME_DECLARATION") in pairs
    assert ("GAME-S03", "TICKET_BYPASS") in pairs
    assert ("GAME-S03", "PROCESS_SCOPE_BYPASS") in pairs


def test_ui_kicks_iframe_and_catches_global_css_on_repo_examples() -> None:
    """验证仓库现有损坏示例被精准指出 iframe 废弃、缺导出与全局 CSS 污染。"""
    demo15 = REPO_ROOT / "examples" / "demo15"
    tpl = REPO_ROOT / "examples" / "script-adapter-template"

    demo_findings = inspect_artifact(demo15)
    demo_pairs = {(f.rule, f.category) for f in demo_findings}
    assert ("UI-S01", "UI_LEGACY_IFRAME_FORBIDDEN") in demo_pairs
    assert ("UI-S02", "UI_PANEL_BUNDLE_CONTRACT") in demo_pairs
    assert ("UI-S03", "UI_GLOBAL_STYLE_LEAK") in demo_pairs

    tpl_findings = inspect_artifact(tpl)
    assert any(
        f.rule == "UI-S01" and f.category == "UI_LEGACY_IFRAME_FORBIDDEN"
        for f in tpl_findings
    )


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
            "wheel_bad/__init__.py",
            "from typing import TYPE_CHECKING\n"
            "from auto_mas_core import BasePlugin, PLUGIN_API_VERSION\n"
            "if TYPE_CHECKING:\n"
            "    from auto_mas_core import CollectionChangeEvent\n"
            "class P(BasePlugin):\n"
            "    pass\n"
            "PLUGIN = P\n",
        )
    report_shadow = run_compliance_check([whl], enforcement="shadow")
    assert report_shadow.blocked is False
    assert any(f.category == "SDK_TYPE_EXPORT_MISSING" for f in report_shadow.findings)

    exc = LegacyException(
        plugin_id="wheel_bad",
        rule="BASE-S06",
        category="SDK_TYPE_EXPORT_MISSING",
        symbol="auto_mas_core.CollectionChangeEvent",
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
