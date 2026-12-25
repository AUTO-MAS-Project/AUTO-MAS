"""通过真实插件生命周期和 ASGI 验证 wheel 界面挂载。"""

import importlib.metadata
import json
import os
import sys
from dataclasses import replace
from shutil import copytree, ignore_patterns
from typing import TYPE_CHECKING, Annotated, cast
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import pytest_asyncio
from fastapi import APIRouter, FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import Field

from app.api import (
    games,
    plan_router,
    plugin_router,
    scripts_router,
    setting_router,
)
from app.config import (
    ConfigCollection,
    ConfigGroup,
    DeclarativeBlock,
    HostBlock,
    PluginBlock,
    UiVisibility,
    collection,
    config_manager,
    ui,
    virtual_field,
)
from app.core import Config, Plugin
from app.core.i18n import I18n
from app.models.config import (
    GeneralConfig,
    PluginRegistryCollection,
    ScriptEntry,
    ToolEntry,
    UserEntry,
)
from app.plugin.base.tool import ToolDecl, ToolPlugin
from app.plugin.errors import PluginOperationError, PluginPrecheckError
from app.plugin.http import HttpRegistry
from app.plugin.runtime import discover
from app.plugin.types import PluginState

if TYPE_CHECKING:
    from demo15 import Demo15Config, Demo15PlanConfig, Demo15UserConfig

pytestmark = pytest.mark.asyncio
DEMO_SRC = Config.source_path / "examples/demo15/src/demo15"


@pytest_asyncio.fixture
async def host(monkeypatch, isolated_app_paths):
    monkeypatch.setattr(I18n, "_plugin_sources", {})
    monkeypatch.setattr(I18n, "_package_roots", {})
    monkeypatch.setattr(I18n, "_snapshot", None)
    scripts = ConfigCollection.build(
        [GeneralConfig],
        file=Config.config_path / "scripts.yaml",
    )
    plans = ConfigCollection.build()
    tools = ConfigCollection[ToolEntry].build(
        [], file=Config.config_path / "plugin_tools.yaml"
    )
    monkeypatch.setattr(Config, "ToolConfig", tools)
    monkeypatch.setattr(Plugin, "tool_types", {})
    registry = PluginRegistryCollection.build()
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    monkeypatch.setattr(Config, "PlanConfig", plans)
    monkeypatch.setattr(Config, "plugin_registry", registry)
    monkeypatch.setitem(config_manager._collections, "PlanConfig", plans)
    monkeypatch.setattr(Plugin, "script_types", {})
    monkeypatch.setattr(Plugin, "http", HttpRegistry())
    for root in (scripts, plans, registry, tools):
        await root.activate()
    app = FastAPI()
    for router in (
        scripts_router,
        plan_router,
        plugin_router,
        games.router,
        setting_router,
    ):
        app.include_router(router)
    Plugin.http.bind_app(app)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        try:
            yield client
        finally:
            for record in registry.values():
                if record.info.state == PluginState.ENABLED:
                    await Plugin.disable(record)


async def registry_document(client, record):
    response = await client.post(
        "/api/plugin_registry/get", json={"recordId": str(record.uid)}
    )
    return response.json()["data"][str(record.uid)]


def asset_url(record, revision, asset):
    return f"/api/plugin/{record.info.plugin_name}/ui/{revision}/{asset}"


@pytest_asyncio.fixture
async def demo_package(host, monkeypatch):
    project = copytree(
        DEMO_SRC.parents[1],
        Config.plugins_path / "demo15",
        ignore=ignore_patterns("__pycache__"),
    )
    package = project / "src/demo15"
    locales = package / "i18n"
    locales.mkdir()
    (locales / "en.json").write_text(
        '{"plugins.demo15.name": "Demo 15"}', encoding="utf8"
    )
    monkeypatch.setitem(sys.modules, "demo15", None)
    monkeypatch.setattr(discover, "_source_projects", lambda: {project})
    monkeypatch.setattr(discover.importlib_metadata, "distributions", lambda **kw: [])
    await discover.refresh()
    record = Config.plugin_registry.by_name("demo15")
    assert record is not None
    await Plugin.load(record)
    return record, package / "ui"


@pytest_asyncio.fixture
async def demo(host, demo_package):
    record, ui = demo_package
    await Plugin.enable(record)
    return host, record, ui


async def test_local_tool_requires_proof_for_current_page(
    host, demo_package, monkeypatch
):
    from hmac import digest
    from time import time

    from app.core import local_control_auth
    from app.plugin.http import plugin_route
    from app.utils.remote_origin import REMOTE_CLIENT_HOST

    record, ui = demo_package
    manifest = ui / "manifest.json"
    data = json.loads(manifest.read_bytes())
    data["bindings"] = [{"surface": "tools", "page": "plan"}]
    manifest.write_text(json.dumps(data), encoding="utf8")
    monkeypatch.setattr(local_control_auth, "_control_token", "test-secret")

    class LocalTool(ToolPlugin):
        tool_type_key = "local"
        decl = ToolDecl(tool_class=ToolEntry)

        @plugin_route("/local", local_tool=True)
        def read_local(self):
            return True

    monkeypatch.setattr(record, "_plugin_cls", LocalTool)
    await Plugin.enable(record)
    activation = (await registry_document(host, record))["frontend"]["activationId"]
    issued = str(int(time()))
    payload = "\n".join(
        ("local-tool-v1", "demo15", activation, "plan", issued)
    ).encode()
    proof = issued + "." + digest(b"test-secret", payload, "sha256").hex()
    url = "/api/plugin/demo15/local"
    headers = {"x-plugin-ui-page": "plan", "x-mas-local-tool": proof}
    assert (await host.get(url)).status_code == 403
    assert (
        await host.get(url, headers={**headers, "x-plugin-ui-page": "other"})
    ).status_code == 403
    remote = FastAPI()
    remote.include_router(plugin_router)
    transport = ASGITransport(app=remote, client=(REMOTE_CLIENT_HOST, 0))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get(url, headers=headers)).status_code == 403
    allowed = await host.get(url, headers=headers)
    assert allowed.json() is True
    assert allowed.headers["cache-control"] == "no-store"
    await Plugin.disable(record)
    await Plugin.enable(record)
    assert (await host.get(url, headers=headers)).status_code == 403


async def test_demo_assets_and_csp(host, demo_package):
    client = host
    record, ui = demo_package
    router = APIRouter(prefix="/api/plugin/demo15")
    router.add_api_route("/{section}/{path:path}", lambda: {"via": "typed"})
    record._plugin_cls.api_router = router
    await Plugin.enable(record)
    assert (await client.get("/api/plugin/demo15/custom/test")).json() == {
        "via": "typed"
    }
    frontend = (await registry_document(client, record))["frontend"]
    assert frontend["manifestVersion"] == 1
    assert frontend["pages"] == {
        "plan": {
            "web": {
                "entry": "plan.js",
                "panelApi": 2,
                "styles": ["plan.css"],
                "components": {},
                "blueprint": [],
            }
        }
    }
    assert frontend["diagnostics"] == []
    (binding,) = frontend["bindings"]
    assert (binding["surface"], binding["planType"], binding["page"]) == (
        "plan",
        "Demo15PlanConfig",
        "plan",
    )
    revision = frontend["revision"]
    expected_assets = {
        "plan.js": ("text/javascript; charset=utf-8", (ui / "plan.js").read_bytes()),
        "plan.css": ("text/css; charset=utf-8", (ui / "plan.css").read_bytes()),
        "plan.svg": ("image/svg+xml", (ui / "plan.svg").read_bytes()),
    }
    for asset, (mime, expected_bytes) in expected_assets.items():
        response = await client.get(asset_url(record, revision, asset))
        assert response.status_code == 200
        assert response.content == expected_bytes
        assert response.headers["content-type"] == mime
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["referrer-policy"] == "no-referrer"
        if asset == "plan.svg":
            assert (
                response.headers["content-security-policy"]
                == "sandbox; default-src 'none'"
            )


@pytest.mark.parametrize(
    ("revision", "asset"),
    [
        (None, "extra.js"),
        (None, "../plan.js"),
        (None, r"..\plan.js"),
        (None, "%2e%2e/plan.js"),
        (None, "%70lan.js"),
        (None, "plan.js/"),
        ("wrong", "plan.js"),
    ],
)
async def test_asset_requires_declared_canonical_path(demo, revision, asset):
    client, record, ui = demo
    (ui / "extra.js").write_text("undeclared")
    revision = (
        revision or (await registry_document(client, record))["frontend"]["revision"]
    )
    assert (await client.get(asset_url(record, revision, asset))).status_code == 404


async def test_typed_route_cannot_shadow_static_resources(host, demo_package):
    record, _ = demo_package
    router = APIRouter(prefix="/api/plugin/demo15")
    router.add_api_route("/ui/{revision}/plan.js", lambda: {})
    record._plugin_cls.api_router = router
    with pytest.raises(PluginOperationError, match="/ui 路径保留"):
        await Plugin.enable(record)
    assert (await registry_document(host, record))["frontend"] is None


async def test_partial_manifest_and_ownership(host, demo_package):
    record, ui = demo_package
    manifest = ui / "manifest.json"
    data = json.loads(manifest.read_bytes())
    (ui / "Plan.qml").write_text("Item {}", encoding="utf8")
    outside = ui.parent / "outside"
    outside.mkdir()
    (outside / "external.js").write_bytes(b"external")
    link = ui / "linked"
    if os.name == "nt":
        from _winapi import CreateJunction

        CreateJunction(str(outside), str(link))
    else:
        link.symlink_to(outside, target_is_directory=True)
    data["pages"]["plan"]["qt-quick"] = {"entry": "Plan.qml", "panelApi": 2}
    data["bindings"][0].pop("page")
    data["pages"]["plan"]["invalid"] = {"entry": "plan.js", "panelApi": True}
    data["pages"]["lost"] = {"web": {"entry": "../outside/plan.js", "panelApi": 2}}
    data["pages"]["missing"] = {"web": {"entry": "missing.js", "panelApi": 2}}
    data["bindings"] += [
        {"surface": "settings", "page": "plan"},
        {"surface": "notification", "channel": "demo15", "page": "plan"},
        {"surface": "plan", "planType": "ForeignPlanConfig", "page": "plan"},
        {"surface": "script", "scriptType": "General", "page": "plan"},
        {"surface": "setup", "scriptType": "Demo15", "page": "lost"},
    ]
    (ui / "private.py").write_bytes(b"private")
    manifest.write_text(json.dumps(data), encoding="utf8")
    await Plugin.enable(record)
    frontend = (await registry_document(host, record))["frontend"]
    assert frontend["pages"] == {
        "plan": {
            "web": {
                "entry": "plan.js",
                "panelApi": 2,
                "styles": ["plan.css"],
                "components": {},
                "blueprint": [],
            },
            "qt-quick": {
                "entry": "Plan.qml",
                "panelApi": 2,
                "styles": [],
                "components": {},
                "blueprint": [],
            },
        }
    }
    assert [binding["surface"] for binding in frontend["bindings"]] == [
        "plan",
        "settings",
        "notification",
    ]
    diagnostics = "\n".join(frontend["diagnostics"])
    for target in (
        "pages.plan.invalid",
        "pages.lost",
        "pages.missing",
        "bindings[3]",
        "bindings[4]",
        "bindings[5]",
    ):
        assert target in diagnostics
    assert (
        await host.get(asset_url(record, frontend["revision"], "Plan.qml"))
    ).content == b"Item {}"
    for asset in ("linked/external.js", "private.py", "manifest.json"):
        assert (
            await host.get(asset_url(record, frontend["revision"], asset))
        ).status_code == 404


async def test_panel_event_never_follows_a_replaced_plugin_or_target(demo, monkeypatch):
    from app.core.ws import MainConnection

    client, record, _ = demo
    assert record._plugin is not None
    relay = record._plugin.ws_relay
    activation = (await registry_document(client, record))["frontend"]["activationId"]
    uid, _ = await Config.add_script("Demo15")
    target = Config.ScriptConfig[uid]
    send = AsyncMock(return_value=True)
    monkeypatch.setattr(MainConnection, "send", send)
    assert await relay.emit("progress", {"nested": {"percent": 0}}, target=target)
    assert send.await_args.args[0] == {
        "id": "Plugin",
        "type": "plugin.event",
        "data": {
            "pluginName": "demo15",
            "activationId": activation,
            "configUid": str(uid),
            "event": "progress",
            "payload": {"nested": {"percent": 0}},
        },
    }
    with pytest.raises(ValueError):
        await relay.emit("progress", {}, target=GeneralConfig())
    with pytest.raises(ValueError):
        await relay.emit("progress", {}, target=target.model_copy())
    with pytest.raises(ValueError):
        await relay.emit(" ", {})
    with pytest.raises(ValueError):
        await relay.emit("progress", {"bad": object()})  # type: ignore[dict-item]
    await Plugin.disable(record)
    await Plugin.enable(record)
    send.reset_mock()
    assert not await relay.emit("progress", {})
    send.assert_not_awaited()
    assert record._plugin is not None
    assert await record._plugin.ws_relay.emit("progress", {})
    event = send.await_args.args[0]["data"]
    assert event["configUid"] is None
    assert event["activationId"] != activation


async def test_disable_reenable_and_reload_asset_revision(demo):
    client, record, ui = demo
    before = (await registry_document(client, record))["frontend"]
    old_url = asset_url(record, before["revision"], "plan.js")
    original = (ui / "plan.js").read_bytes()
    assert (await client.get(old_url)).content == original

    await Plugin.disable(record)
    assert (await client.get(old_url)).status_code == 404
    assert (await registry_document(client, record))["frontend"] is None
    messages, _ = await I18n.get_messages("en-US")
    assert (
        cast(dict[str, dict[str, str]], messages["plugins"])["demo15"]["name"]
        == "Demo 15"
    )
    await Plugin.enable(record)
    current = (await registry_document(client, record))["frontend"]
    assert current["revision"] == before["revision"]
    assert current["activationId"] != before["activationId"]
    assert (await client.get(old_url)).status_code == 200

    updated = original + b"\n// Updated wheel\n"
    (ui / "plan.js").write_bytes(updated)
    assert (await client.get(old_url)).content == original
    await Plugin.reload(record)
    reloaded = (await registry_document(client, record))["frontend"]
    assert reloaded["revision"] != current["revision"]
    assert reloaded["activationId"] != current["activationId"]
    assert (await client.get(old_url)).status_code == 404
    response = await client.get(asset_url(record, reloaded["revision"], "plan.js"))
    assert response.status_code == 200
    assert response.content == updated


async def test_stale_activation_rejects_config_and_trigger_writes(demo):
    client, record, _ = demo
    frontend = (await registry_document(client, record))["frontend"]
    headers = {
        "X-Plugin-Ui-Provider": record.info.plugin_name,
        "X-Plugin-Ui-Activation": frontend["activationId"],
        "X-Plugin-Ui-Page": "plan",
    }
    # 业务体使用合法形状，陈旧请求在定位配置或派发触发器之前即被拒绝。
    uid = str(uuid4())
    writes = {
        "/api/scripts/update": {"scriptId": uid, "data": {}},
        "/api/scripts/user/update": {"scriptId": uid, "userId": uid, "data": {}},
        "/api/plan/update": {"planId": uid, "data": {}},
        "/api/games/update": {"gameId": uid, "data": {"action": {"refresh": True}}},
        "/api/games/device/update": {
            "gameId": uid,
            "deviceId": uid,
            "data": {"action": {"open": True}},
        },
        "/api/plugin_registry/update": {
            "recordId": uid,
            "data": {"info": {"enable": True}},
        },
    }
    script_id, _ = await Config.add_script("Demo15")
    plan_id, _ = await Config.add_plan("Demo15PlanConfig")
    detail = (await client.post("/api/plan/get", json={"planId": str(plan_id)})).json()
    assert detail["editor"]["frontendSurfaces"] == {
        "plan": {
            "pageId": "plan",
            "artifacts": {
                "web": {
                    "entry": "plan.js",
                    "panelApi": 2,
                    "styles": ["plan.css"],
                    "components": {},
                    "blueprint": [],
                }
            },
            "pluginName": record.info.plugin_name,
            "revision": frontend["revision"],
            "activationId": frontend["activationId"],
        }
    }
    response = await client.post(
        "/api/scripts/update",
        json={"scriptId": str(script_id), "data": {"Info": {"DiscoverPath": None}}},
        headers=headers,
    )
    assert response.status_code == 403
    user_id, _ = await Config.add_user(str(script_id))
    for path, ids in (
        ("/api/scripts/update", {"scriptId": str(script_id)}),
        (
            "/api/scripts/user/update",
            {"scriptId": str(script_id), "userId": str(user_id)},
        ),
    ):
        assert (
            await client.post(path, json={**ids, "data": {}}, headers=headers)
        ).status_code == 403
    assert (
        await client.post(
            "/api/plan/update",
            json={"planId": str(plan_id), "data": {}},
            headers={**headers, "X-Plugin-Ui-Page": "other"},
        )
    ).status_code == 403
    await Plugin.disable(record)
    assert (
        await client.post(
            "/api/plan/update", json=writes["/api/plan/update"], headers=headers
        )
    ).status_code == 409
    await Plugin.enable(record)
    plan_id, plan_entry = await Config.add_plan("Demo15PlanConfig")
    plan = cast("Demo15PlanConfig", plan_entry)
    writes["/api/plan/update"] = {
        "planId": str(plan_id),
        "data": {"First": {"Count": 3}},
    }
    for path, data in writes.items():
        assert (await client.post(path, json=data, headers=headers)).status_code == 409
    assert plan.First.Count == 1
    partial = {"X-Plugin-Ui-Provider": record.info.plugin_name}
    assert (
        await client.post(
            "/api/plan/update", json=writes["/api/plan/update"], headers=partial
        )
    ).status_code == 403
    current = (await registry_document(client, record))["frontend"]
    headers["X-Plugin-Ui-Activation"] = current["activationId"]
    response = await client.post(
        "/api/plan/update", json=writes["/api/plan/update"], headers=headers
    )
    assert response.status_code == 200 and response.json()["code"] == 200
    assert plan.First.Count == 3


async def test_script_and_user_bindings_authorize_actual_targets(
    host, demo_package, monkeypatch
):
    record, ui = demo_package
    manifest = ui / "manifest.json"
    data = json.loads(manifest.read_bytes())
    data["pages"]["editor"] = data["pages"]["plan"]
    data["bindings"].extend(
        {"surface": surface, "scriptType": "Demo15", "page": "editor"}
        for surface in ("script", "setup", "user", "extra")
    )
    manifest.write_text(json.dumps(data), encoding="utf8")
    await Plugin.enable(record)
    frontend = (await registry_document(host, record))["frontend"]
    headers = {
        "X-Plugin-Ui-Provider": "demo15",
        "X-Plugin-Ui-Activation": frontend["activationId"],
        "X-Plugin-Ui-Page": "editor",
    }
    script_id, script = await Config.add_script("Demo15")
    user_id, user = await Config.add_user(str(script_id))
    ids = {"scriptId": str(script_id)}
    user_ids = {**ids, "userId": str(user_id)}
    for route, target, expected in (
        ("get", ids, {"script", "setup"}),
        ("user/get", user_ids, {"user"}),
    ):
        editor = (await host.post(f"/api/scripts/{route}", json=target)).json()[
            "editor"
        ]
        mounts = editor["frontendSurfaces"]
        assert set(mounts) == expected
        assert all(mount["pageId"] == "editor" for mount in mounts.values())
        assert editor["extraPages"]["editor"]["artifacts"]["web"]["entry"] == "plan.js"
    for path, body in (
        ("/api/scripts/update", {**ids, "data": {"Run": {"Retries": 4}}}),
        ("/api/scripts/user/update", {**user_ids, "data": {"Info": {"Id": "demo"}}}),
        (
            "/api/scripts/update",
            {"scriptId": str(script_id), "data": {"Info": {"DiscoverPath": None}}},
        ),
    ):
        response = await host.post(path, json=body, headers=headers)
        assert response.status_code == 200 and response.json()["code"] == 200
    assert cast("Demo15Config", script).Run.Retries == 4
    assert cast("Demo15UserConfig", user).Info.Id == "demo"

    foreign_id, _ = await Config.add_script("General")
    foreign_user, _ = await Config.add_user(str(foreign_id))
    for path, target in (
        ("update", {"scriptId": str(foreign_id)}),
        ("user/update", {"scriptId": str(foreign_id), "userId": str(foreign_user)}),
    ):
        response = await host.post(
            f"/api/scripts/{path}", json={**target, "data": {}}, headers=headers
        )
        assert response.status_code == 403


async def test_block_only_page_projects_and_authorizes_owning_user(
    host, demo_package, monkeypatch
):
    record, ui_dir = demo_package
    plugin = record._plugin_cls
    decl = plugin.decl

    class HiddenFields(ConfigGroup):
        Value: str = ""

    class BlockUser(UserEntry):
        ui_blocks = (
            HostBlock("game_binding"),
            DeclarativeBlock(("Hidden",)),
            PluginBlock("stage", ("info",)),
            PluginBlock("missing", ("notify",)),
        )
        Hidden: Annotated[HiddenFields, ui(visibility=UiVisibility.HIDE)] = Field(
            default_factory=HiddenFields
        )

    class BlockScript(ScriptEntry):
        users: ConfigCollection[BlockUser] = collection(BlockUser)  # pyright: ignore[reportIncompatibleVariableOverride]

    class BlockPlan(decl.plan_type):
        ui_blocks = (DeclarativeBlock(("First",)),)

    monkeypatch.setattr(
        plugin,
        "decl",
        replace(
            decl, script_type=BlockScript, user_type=BlockUser, plan_type=BlockPlan
        ),
    )
    manifest = ui_dir / "manifest.json"
    data = json.loads(manifest.read_bytes())
    data["pages"]["stage"] = data["pages"]["plan"]
    data["pages"]["missing"] = {"web": {"entry": "missing.html", "panelApi": 1}}
    data["bindings"] = []
    manifest.write_text(json.dumps(data), encoding="utf8")
    await Plugin.enable(record)

    document = await registry_document(host, record)
    assert document["providedScript"]["blockSurfaces"] == ["user", "plan"]
    frontend = document["frontend"]
    assert frontend["bindings"] == []
    assert any("block_pages.missing" in message for message in frontend["diagnostics"])
    assert (
        await host.get(asset_url(record, frontend["revision"], "plan.js"))
    ).status_code == 200

    script_id, script = await Config.add_script("Demo15")
    user_id, user = await Config.add_user(str(script_id))
    ids = {"scriptId": str(script_id), "userId": str(user_id)}
    response = (await host.post("/api/scripts/user/get", json=ids)).json()
    detail = response["editor"]
    assert "Hidden" not in response["data"][str(user_id)]["ui"]["hints"]
    assert detail["blocks"] == [
        {"kind": "host", "name": "game_binding"},
        {"kind": "declarative", "groups": ["Hidden"]},
        {
            "kind": "plugin",
            "pageId": "stage",
            "fallbackGroups": ["info"],
            "mount": {
                "pageId": "stage",
                "pluginName": "demo15",
                "revision": frontend["revision"],
                "activationId": frontend["activationId"],
                "artifacts": {
                    "web": {
                        "entry": "plan.js",
                        "panelApi": 2,
                        "styles": ["plan.css"],
                        "components": {},
                        "blueprint": [],
                    }
                },
            },
        },
        {
            "kind": "plugin",
            "pageId": "missing",
            "fallbackGroups": ["notify"],
            "mount": None,
        },
    ]

    headers = {
        "X-Plugin-Ui-Provider": "demo15",
        "X-Plugin-Ui-Activation": frontend["activationId"],
        "X-Plugin-Ui-Page": "stage",
    }
    update = {**ids, "data": {"info": {"name": "from-block"}}}
    response = await host.post("/api/scripts/user/update", json=update, headers=headers)
    assert response.status_code == 200 and response.json()["code"] == 200
    assert isinstance(user, BlockUser)
    assert user.info.name == "from-block"
    response = await host.post(
        "/api/scripts/update",
        json={"scriptId": str(script_id), "data": {"info": {"name": "denied"}}},
        headers=headers,
    )
    assert isinstance(script, BlockScript)
    assert response.status_code == 403 and script.info.name != "denied"
    update["data"]["info"]["name"] = "denied"
    for override, status in (
        ({"X-Plugin-Ui-Page": "plan"}, 403),
        ({"X-Plugin-Ui-Page": "missing"}, 403),
        ({"X-Plugin-Ui-Activation": "stale"}, 409),
    ):
        response = await host.post(
            "/api/scripts/user/update", json=update, headers={**headers, **override}
        )
        assert response.status_code == status
    assert isinstance(user, BlockUser)
    assert user.info.name == "from-block"


async def test_manifest_without_bindings_or_declared_pages_does_not_serve_assets(
    host, demo_package
):
    record, ui_dir = demo_package
    manifest = ui_dir / "manifest.json"
    data = json.loads(manifest.read_bytes())
    data["bindings"] = []
    manifest.write_text(json.dumps(data), encoding="utf8")
    await Plugin.enable(record)

    document = await registry_document(host, record)
    assert document["providedScript"]["blockSurfaces"] == []
    frontend = document["frontend"]
    assert "plan" in frontend["pages"]
    assert (
        await host.get(asset_url(record, frontend["revision"], "plan.js"))
    ).status_code == 404


async def test_host_and_declarative_blocks_enable_without_ui_directory(
    host, demo_package, monkeypatch
):
    record, ui_dir = demo_package
    ui_dir.rename(ui_dir.with_name("unused-ui"))
    plugin = record._plugin_cls
    decl = plugin.decl

    class BlockScript(decl.script_type):
        ui_steps = ()
        ui_sections = {}
        ui_blocks = (HostBlock("config_restore"), DeclarativeBlock(("Info", "Setup")))

    monkeypatch.setattr(plugin, "decl", replace(decl, script_type=BlockScript))
    await Plugin.enable(record)

    document = await registry_document(host, record)
    assert document["frontend"] is None
    assert document["providedScript"]["blockSurfaces"] == ["script", "setup"]


async def test_manifest_only_reload_revokes_session(demo):
    client, record, ui = demo
    before = (await registry_document(client, record))["frontend"]
    path = ui / "manifest.json"
    manifest = json.loads(path.read_bytes())
    manifest["pages"]["plan"]["web"]["styles"] = []
    path.write_text(json.dumps(manifest), encoding="utf8")
    await Plugin.reload(record)
    after = (await registry_document(client, record))["frontend"]
    assert after["revision"] != before["revision"]
    assert after["pages"]["plan"]["web"]["styles"] == []
    assert (
        await client.get(asset_url(record, before["revision"], "plan.js"))
    ).status_code == 404
    plan_id, plan_entry = await Config.add_plan("Demo15PlanConfig")
    plan = cast("Demo15PlanConfig", plan_entry)
    response = await client.post(
        "/api/plan/update",
        json={"planId": str(plan_id), "data": {"First": {"Count": 8}}},
        headers={
            "X-Plugin-Ui-Provider": "demo15",
            "X-Plugin-Ui-Page": "plan",
            "X-Plugin-Ui-Activation": before["activationId"],
        },
    )
    assert response.status_code == 409 and plan.First.Count == 1


async def test_installed_plugin_cannot_take_demo_plan_and_releases_resources(
    host, demo, tmp_path, monkeypatch
):
    """用另一个已安装发行包认领正在运行的计划，仅隔离实际的 uv 卸包操作。"""
    _, owner, _ = demo
    package = tmp_path / "panel_probe"
    ui = package / "ui"
    ui.mkdir(parents=True)
    (package / "__init__.py").write_text(
        "from auto_mas_core import BasePlugin, PluginConfig\nclass Probe(BasePlugin): config_class = PluginConfig\nPLUGIN = Probe\n",
        encoding="utf8",
    )
    (ui / "settings.js").write_bytes(b"settings")
    (ui / "manifest.json").write_text(
        json.dumps(
            {
                "manifestVersion": 1,
                "pages": {"settings": {"web": {"entry": "settings.js", "panelApi": 2}}},
                "bindings": [
                    {"surface": "settings", "page": "settings"},
                    {
                        "surface": "plan",
                        "page": "settings",
                        "planType": "Demo15PlanConfig",
                    },
                    {"surface": "tools", "page": "settings"},
                ],
            }
        ),
        encoding="utf8",
    )
    (package / "i18n").mkdir()
    (package / "i18n/en.json").write_text(
        '{"plugins.panel_probe.name":"Probe"}', encoding="utf8"
    )
    info = tmp_path / "panel_probe-1.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(
        "Metadata-Version: 2.2\nName: panel-probe\nVersion: 1\nKeywords: auto-mas-plugin,auto-mas-id:panel_probe\n",
        encoding="utf8",
    )
    (info / "RECORD").write_text("panel_probe/__init__.py,,\n", encoding="utf8")
    dist = importlib.metadata.Distribution.at(info)
    monkeypatch.setattr(
        discover.importlib_metadata, "distributions", lambda **kw: [dist]
    )
    await discover.refresh()
    record = Config.plugin_registry.by_name("panel_probe")
    assert record is not None
    await Plugin.load(record)
    await Plugin.enable(record)
    frontend = (await registry_document(host, record))["frontend"]
    assert [binding["surface"] for binding in frontend["bindings"]] == ["settings"]
    catalog = (await host.get("/api/tool_config/list")).json()["data"]
    assert all(item["pluginId"] != str(record.uid) for item in catalog)
    for index in (1, 2):
        assert any(f"bindings[{index}]" in msg for msg in frontend["diagnostics"])
    plan_id, plan_entry = await Config.add_plan("Demo15PlanConfig")
    plan = cast("Demo15PlanConfig", plan_entry)
    response = await host.post(
        "/api/plan/update",
        json={"planId": str(plan_id), "data": {"First": {"Count": 9}}},
        headers={
            "X-Plugin-Ui-Page": "settings",
            "X-Plugin-Ui-Activation": frontend["activationId"],
            "X-Plugin-Ui-Provider": "panel_probe",
        },
    )
    assert response.status_code == 403 and plan.First.Count == 1
    settings = {"recordId": str(record.uid), "data": {}}
    headers = {
        "X-Plugin-Ui-Provider": "panel_probe",
        "X-Plugin-Ui-Page": "settings",
        "X-Plugin-Ui-Activation": frontend["activationId"],
    }
    assert (
        await host.post("/api/plugin_config/update", json=settings, headers=headers)
    ).json()["code"] == 200
    assert (
        await host.post(
            "/api/plugin_config/update",
            json=settings,
            headers={**headers, "X-Plugin-Ui-Activation": "stale"},
        )
    ).status_code == 409
    other_ui = (await registry_document(host, owner))["frontend"]
    headers = {
        "X-Plugin-Ui-Provider": "demo15",
        "X-Plugin-Ui-Page": "plan",
        "X-Plugin-Ui-Activation": other_ui["activationId"],
    }
    assert (
        await host.post("/api/plugin_config/update", json=settings, headers=headers)
    ).status_code == 403
    url = asset_url(record, frontend["revision"], "settings.js")
    assert (await host.get(url)).content == b"settings"

    from app.plugin import uv as uv_tool

    monkeypatch.setattr(uv_tool, "uninstall", AsyncMock())
    monkeypatch.setattr(Config, "setting", type(Config.setting).build())
    await Plugin.uninstall(record)
    assert (await host.get(url)).status_code == 404
    messages, _ = await I18n.get_messages("en-US")
    assert "panel_probe" not in cast(dict[str, object], messages["plugins"])
    assert (await registry_document(host, owner))["frontend"]["pages"]["plan"]


async def test_notification_panel_may_only_write_its_channel(
    host, demo_package, monkeypatch
):
    from app.core.notify import bootstrap

    record, ui = demo_package
    manifest = ui / "manifest.json"
    data = json.loads(manifest.read_bytes())
    data["bindings"].append(
        {"surface": "notification", "channel": "demo15", "page": "plan"}
    )
    manifest.write_text(json.dumps(data), encoding="utf8")
    await Plugin.enable(record)
    frontend = (await registry_document(host, record))["frontend"]
    headers = {
        "X-Plugin-Ui-Provider": "demo15",
        "X-Plugin-Ui-Page": "plan",
        "X-Plugin-Ui-Activation": frontend["activationId"],
    }
    mail = next(
        ch
        for ch in bootstrap.get_notify_channels()
        if ch.enable_field == ("Notify", "IfSendMail")
    )
    monkeypatch.setattr(
        bootstrap, "get_notify_channels", lambda: (replace(mail, key="demo15"),)
    )
    write = AsyncMock()
    monkeypatch.setattr(Config, "update_setting", write)

    async def post(patch, identity):
        return await host.post(
            "/api/setting/update", json={"data": patch}, headers=identity
        )

    patch = {"Notify": {"ToAddress": "me@example.org"}}
    assert (await post(patch, headers)).json()["code"] == 200
    write.assert_awaited_once_with(patch)
    for invalid in (
        {"Notify": {"AuthorizationCode": "secret"}},
        {"Notify": {"IfKoishiSupport": True}},
    ):
        assert (await post(invalid, headers)).status_code == 403
    assert (
        await post(patch, {**headers, "X-Plugin-Ui-Page": "unknown"})
    ).status_code == 403
    assert (await post(patch, {"X-Plugin-Ui-Provider": "demo15"})).status_code == 403
    await Plugin.disable(record)
    assert (await post(patch, headers)).status_code == 409
    write.assert_awaited_once()


async def test_tool_tab_owns_configuration_and_revokes_writes(
    host, demo_package, monkeypatch
):
    from app.models.config import PluginConfig
    from app.models.config.tag import TagItem

    class Options(ConfigGroup):
        enabled: bool = False

    class SampleTool(ToolEntry):
        options: Options = Field(default_factory=Options)

        @virtual_field("ui.tag")
        def compute_tag(self):
            return TagItem(text="ON", color="green") if self.options.enabled else None

    class Sample(ToolPlugin):
        tool_type_key = "sample"
        decl = ToolDecl(tool_class=SampleTool)
        config_class = PluginConfig

    record, ui = demo_package
    manifest = ui / "manifest.json"
    data = json.loads(manifest.read_text(encoding="utf8"))
    data["bindings"] = [{"surface": "tools", "page": "plan"}]
    manifest.write_text(json.dumps(data), encoding="utf8")
    tools = Config.ToolConfig
    monkeypatch.setattr(record, "_plugin_cls", Sample)
    await Plugin.enable(record)
    assert Plugin.disable_impact(record) == ["tools"]
    url = "/api/tool_config"
    (item,) = (await host.get(url + "/list")).json()["data"]
    assert item["toolType"] == Sample.tool_type_key
    assert item["configUid"] == str(next(tools.keys()))
    assert item["tag"] is None
    target = {"configUid": item["configUid"]}
    assert record._config is not None and str(record._config.uid) != target["configUid"]
    detail = (await host.post(url + "/get", json=target)).json()
    assert detail["data"]["options"] == {"enabled": False}
    assert target["configUid"] in detail["uiSources"]
    mount = detail["editor"]["frontendSurfaces"]["tools"]
    headers = {
        "x-plugin-ui-provider": mount["pluginName"],
        "x-plugin-ui-activation": mount["activationId"],
        "x-plugin-ui-page": mount["pageId"],
    }
    patch = {**target, "data": {"options": {"enabled": True}}}
    wrong = {**headers, "x-plugin-ui-page": "unbound"}
    assert (
        await host.post(url + "/update", json=patch, headers=wrong)
    ).status_code == 403
    assert (
        await host.post(url + "/update", json={**target, "data": {"ui": {"tag": None}}})
    ).json()["code"] == 422
    response = await host.post(url + "/update", json=patch, headers=headers)
    assert response.json().get("code") == 200, response.text
    assert (await host.get(url + "/list")).json()["data"][0]["tag"]["text"] == "ON"
    assert "options" not in record._config.model_dump()
    await config_manager.flush()
    assert str(item["configUid"]) in (
        Config.config_path / "plugin_tools.yaml"
    ).read_text(encoding="utf8")
    (entry,) = tools.values()
    ticket = await entry.lock_s()
    try:
        with pytest.raises(PluginPrecheckError, match="工具配置"):
            await Plugin.disable(record)
        (retained,) = (await host.get(url + "/list")).json()["data"]
        assert retained["configUid"] == item["configUid"]
        assert retained["tag"]["text"] == "ON"
    finally:
        await entry.unlock(ticket)
    await Plugin.disable(record)
    assert not list(tools.values())
    assert (await host.get(url + "/list")).json()["data"] == []
    assert (await host.post(url + "/update", json=patch)).status_code == 404
    await Plugin.enable(record)
    (replacement,) = (await host.get(url + "/list")).json()["data"]
    assert replacement["tag"] is None
    assert replacement["configUid"] != item["configUid"]
    patch["configUid"] = replacement["configUid"]
    assert (
        await host.post(url + "/update", json=patch, headers=headers)
    ).status_code == 409


async def test_failed_tool_mount_rolls_back_tool_entry(host, demo_package, monkeypatch):
    class BrokenTool(ToolPlugin):
        tool_type_key = "broken"
        decl = ToolDecl(tool_class=ToolEntry)
        api_router = APIRouter(prefix="/api/plugin/demo15")

    # HTTP 挂载晚于工具类型注册。保留路径冲突时，不应留下无主的配置和工具标签。
    BrokenTool.api_router.add_api_route("/ui/{revision}/plan.js", lambda: {})
    record, _ = demo_package
    monkeypatch.setattr(record, "_plugin_cls", BrokenTool)
    with pytest.raises(PluginOperationError, match="/ui 路径保留"):
        await Plugin.enable(record)
    assert not list(Config.ToolConfig.values())
    assert record.uid not in Plugin.tool_types
    assert (await host.get("/api/tool_config/list")).json()["data"] == []


async def test_blueprint_and_components_manifest_validation_and_serving(
    host, demo_package
):
    record, ui = demo_package
    (ui / "picker.js").write_text(
        "export default { name: 'Picker' }\n", encoding="utf8"
    )
    (ui / "card.js").write_text("export default { name: 'Card' }\n", encoding="utf8")
    manifest = ui / "manifest.json"
    data = json.loads(manifest.read_bytes())
    data["pages"] = {
        "plan": {
            "web": {
                "panelApi": 2,
                "styles": ["plan.css"],
                "components": {
                    "demo:picker": {"kind": "control", "entry": "picker.js"},
                    "demo:card": {"kind": "block", "entry": "card.js"},
                },
                "blueprint": [
                    {"use": "basic-info"},
                    {
                        "use": "demo:picker",
                        "key": "count-picker",
                        "group": "First",
                        "field": "Count",
                        "showWhen": {"First.Count": [1, 1.5, True, "auto"]},
                        "span": 12,
                        "props": {"compact": True},
                    },
                    {"use": "demo:card"},
                ],
            }
        },
        "hybrid": {
            "web": {
                "entry": "plan.js",
                "panelApi": 2,
                "components": {
                    "demo:picker": {"kind": "control", "entry": "picker.js"}
                },
            }
        },
        "empty_page": {"web": {"panelApi": 2}},
        "bad_comp_name": {
            "web": {
                "panelApi": 2,
                "components": {"Bad Name": {"kind": "control", "entry": "picker.js"}},
                "blueprint": [{"use": "basic-info"}],
            }
        },
        "bad_comp_asset": {
            "web": {
                "panelApi": 2,
                "components": {"demo:missing": {"kind": "block", "entry": "nope.js"}},
                "blueprint": [{"use": "basic-info"}],
            }
        },
        "bad_comp_suffix": {
            "web": {
                "panelApi": 2,
                "components": {"demo:css": {"kind": "block", "entry": "plan.css"}},
                "blueprint": [{"use": "basic-info"}],
            }
        },
        "bad_bp_use": {"web": {"panelApi": 2, "blueprint": [{"use": "Bad Name"}]}},
        "bad_bp_span": {
            "web": {"panelApi": 2, "blueprint": [{"use": "basic-info", "span": 25}]}
        },
        "qt_no_entry": {
            "qt-quick": {"panelApi": 2, "blueprint": [{"use": "basic-info"}]}
        },
    }
    data["bindings"] = [
        {"surface": "plan", "planType": "Demo15PlanConfig", "page": "plan"},
        {"surface": "extra", "planType": "Demo15PlanConfig", "page": "hybrid"},
    ]
    manifest.write_text(json.dumps(data), encoding="utf8")
    await Plugin.enable(record)

    frontend = (await registry_document(host, record))["frontend"]
    assert set(frontend["pages"]) == {"plan", "hybrid"}
    plan_web = frontend["pages"]["plan"]["web"]
    assert plan_web["entry"] is None
    assert plan_web["components"] == {
        "demo:picker": {"kind": "control", "entry": "picker.js"},
        "demo:card": {"kind": "block", "entry": "card.js"},
    }
    assert len(plan_web["blueprint"]) == 3
    assert plan_web["blueprint"][1] == {
        "use": "demo:picker",
        "key": "count-picker",
        "group": "First",
        "field": "Count",
        "showWhen": {"First.Count": [1, 1.5, True, "auto"]},
        "span": 12,
        "props": {"compact": True},
    }

    diagnostics = "\n".join(frontend["diagnostics"])
    for invalid in (
        "pages.empty_page.web",
        "pages.bad_comp_name.web",
        "pages.bad_comp_asset.web",
        "pages.bad_comp_suffix.web",
        "pages.bad_bp_use.web",
        "pages.bad_bp_span.web",
        "pages.qt_no_entry.qt-quick",
    ):
        assert invalid in diagnostics

    revision = frontend["revision"]
    for asset in ("picker.js", "card.js", "plan.js", "plan.css"):
        resp = await host.get(asset_url(record, revision, asset))
        assert resp.status_code == 200
        assert resp.content == (ui / asset).read_bytes()
