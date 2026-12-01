"""Stage 2 隔离动态边界契约检查测试（BASE-R* / GAME-R* / UI-R01）。"""

from __future__ import annotations

import json
from pathlib import Path

from app.plugin.compliance import run_compliance_check


def _make_plugin(
    root: Path,
    *,
    plugin_id: str,
    pkg_name: str,
    init_code: str,
    ui_files: dict[str, str] | None = None,
) -> Path:
    proj = root / pkg_name
    src = proj / "src" / pkg_name
    src.mkdir(parents=True, exist_ok=True)
    (proj / "pyproject.toml").write_text(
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


def test_runtime_compliant_base_and_game_plugins_pass(tmp_path: Path) -> None:
    """合规的基础插件与游戏适配插件应完整通过 Stage 1 + Stage 2。"""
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
            "        self._opt = self.services.get('optional.missing.svc')\n\n"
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
            "main.css": '[data-plugin-ui="rt_base_ok"] .box { gap: 8px; }\n',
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
            "PLUGIN = OkGamePlugin\n"
        ),
    )

    report = run_compliance_check(
        [base_proj, game_proj], run_runtime=True, enforcement="enforce-strict"
    )
    assert report.findings == [], [str(f) for f in report.findings]
    assert report.stage_status == {"static": "PASS", "runtime": "PASS"}
    assert report.blocked is False


def test_runtime_catches_unauthenticated_game_control_and_bad_blockers(
    tmp_path: Path,
) -> None:
    """动态检查必须捕获未调 check_subscription 的设备操作与非 list[str] 的 teardown_blockers。"""
    bad_game = _make_plugin(
        tmp_path,
        plugin_id="rt_game_noauth",
        pkg_name="rt_game_noauth",
        init_code=(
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
            "    async def refresh(self) -> None: pass\n"
            "    async def open(self, uid: UUID, *, ticket: LockTicket) -> None:\n"
            "        return None  # 漏掉 check_subscription\n"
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
            "    game_type_key = 'bad_game_noauth'\n"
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
        [bad_game], run_runtime=True, enforcement="enforce-new"
    )
    assert report.blocked is True
    pairs = {(f.rule, f.category) for f in report.findings}
    assert ("BASE-R04", "LIFECYCLE_OUTPUT_VIOLATION") in pairs
    assert ("GAME-R01", "GAME_SIGNATURE") in pairs
    assert ("GAME-R05", "DEVICE_AUTH_ORDER") in pairs
