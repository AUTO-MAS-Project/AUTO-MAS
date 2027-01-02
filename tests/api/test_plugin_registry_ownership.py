"""通过插件注册表 HTTP 接口查询已启用专项的类型归属。"""

import asyncio
from typing import Literal

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import Field

from app.api import plan_router, scripts_router
from app.api.plugin import router
from app.config import ConfigCollection, collection
from app.core import Config, Plugin
from app.models.config import (
    PlanEntry,
    PluginRecord,
    PluginRegistryCollection,
    ScriptEntry,
    UserEntry,
)
from app.plugin.base.extension import ExtensionPlugin
from app.plugin.base.game import GameAdapterPlugin
from app.plugin.base.script import ScriptAdapterPlugin, ScriptTypeDecl
from app.plugin.base.tool import ToolPlugin
from app.plugin.http import HttpRegistry
from app.plugin.openapi import bind_openapi
from app.plugin.types import PluginState
from app.task.user_expander import UserExpander


class Demo15UserConfig(UserEntry):
    pass


class Demo15LoginConfig(Demo15UserConfig):
    class Credentials(UserEntry.Info):
        id: str = ""
        password: str = ""
        mode: Literal["shared", "native"] = "native"

    info: Credentials = Field(default_factory=Credentials)


class Demo15PlanConfig(PlanEntry):
    pass


class Demo15Expander(UserExpander):
    pass


@pytest.mark.asyncio
@pytest.mark.parametrize("with_plan", [True, False], ids=["with-plan", "without-plan"])
async def test_registry_provided_script(monkeypatch, with_plan):
    user_type = Demo15LoginConfig if with_plan else Demo15UserConfig

    class DemoRunnerConfig(ScriptEntry):
        users: ConfigCollection[Demo15UserConfig] = collection(user_type)

    class Demo15Plugin(ScriptAdapterPlugin):
        script_type_key = "Demo15"
        decl = ScriptTypeDecl(
            script_type=DemoRunnerConfig,
            user_type=user_type,
            expander_class=Demo15Expander,
            plan_type=Demo15PlanConfig if with_plan else None,
            activity_game="arknights" if with_plan else None,
            execution_session_check=None
            if with_plan
            else lambda config, context: "unsupported_config",
        )

    registry = PluginRegistryCollection.build()
    await registry.activate()
    uid = registry.add(
        PluginRecord,
        payload={"info": {"plugin_name": "demo15_adapter", "state": "disabled"}},
    )
    await registry.commit()
    record = registry[uid]
    record._plugin_cls = Demo15Plugin
    monkeypatch.setattr(Config, "plugin_registry", registry)
    monkeypatch.setattr(Config, "ScriptConfig", ConfigCollection[ScriptEntry].build())
    monkeypatch.setattr(Config, "PlanConfig", ConfigCollection[PlanEntry].build())

    app = FastAPI()
    app.include_router(router)
    app.include_router(scripts_router)
    app.include_router(plan_router)
    monkeypatch.setattr(Plugin, "http", HttpRegistry())
    Plugin.http.bind_app(app)
    bind_openapi(app)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:

        async def ownership(path):
            response = await client.post(path, json={"recordId": str(uid)})
            response.raise_for_status()
            body = response.json()
            assert body["code"] == 200, body
            document = body["data"][str(uid)]
            assert document["isAdapter"] is True
            return document["providedScript"]

        async def read_during_enable(sender, event):
            # 并发请求只看得到已提交状态，不能让过渡期文档一直留到下次装卸。
            if event.value == PluginState.ENABLED:
                response = await asyncio.create_task(client.get("/openapi.json"))
                response.raise_for_status()

        record.connect(read_during_enable, phase="runtime", group="info", field="state")
        assert await ownership("/api/plugin/registry/get") is None
        await Plugin.enable(record)
        try:
            provided = await ownership("/api/plugin/registry/get")
            schemas = (await client.get("/openapi.json")).json()["components"][
                "schemas"
            ]
            for scope, model in (
                ("Script", DemoRunnerConfig),
                ("User", user_type),
                ("Plan", Demo15Plugin.decl.plan_type),
            ):
                index = schemas[f"{scope}IndexItem"]["properties"]["type"]
                if model is None:
                    assert not index.get("enum")
                    continue
                assert index["enum"] == [model.__name__]
                output = [{"$ref": f"#/components/schemas/{model.__name__}"}]
                inputs = [{"$ref": f"#/components/schemas/{model.__name__}Input"}]
                created = schemas[f"{scope}CreateOut"]["properties"]["data"]
                listed = schemas[f"{scope}GetOut"]["properties"]["data"]
                updated = schemas[f"{scope}UpdateIn"]["properties"]["data"]
                assert (
                    created["anyOf"]
                    == listed["additionalProperties"]["anyOf"]
                    == output
                )
                assert updated["anyOf"] == inputs
                assert "$ref" not in created and "$ref" not in updated

            # 注册表从账号类型提供来源定义，不要求先创建真实账号。
            hints = provided.pop("userConfigHints")
            if with_plan:
                base = next(hint for hint in hints["info"] if hint["field"] == "mode")
                assert base["options"] == [{"value": "shared"}, {"value": "native"}]
            else:
                assert not {"id", "password"} & {
                    hint["field"] for hint in hints["info"]
                }
            assert provided == {
                "scriptKey": "Demo15",
                "activityGame": "arknights" if with_plan else None,
                "scriptConfigType": "DemoRunnerConfig",
                "userConfigType": "Demo15LoginConfig"
                if with_plan
                else "Demo15UserConfig",
                "planConfigType": "Demo15PlanConfig" if with_plan else None,
                "supportsDesktopSession": not with_plan,
                "hasAccountField": with_plan,
                "hasPasswordField": with_plan,
                "firstAccountMode": "direct",
                "blockSurfaces": [],
            }
            assert await ownership("/api/plugin_registry/get") == {
                **provided,
                "userConfigHints": hints,
            }
        finally:
            await Plugin.disable(record)
        assert await ownership("/api/plugin/registry/get") is None
        schemas = (await client.get("/openapi.json")).json()["components"]["schemas"]
        assert "DemoRunnerConfig" not in schemas


@pytest.mark.asyncio
async def test_registry_category_describes_own_class_not_impact(monkeypatch):
    class Provider(ExtensionPlugin):
        provides_services = {"demo-service": object}

    registry = PluginRegistryCollection.build()
    await registry.activate()
    cases = [
        ("game_adapter", GameAdapterPlugin, "disabled", [], True, []),
        ("tool", ToolPlugin, "enabled", [], False, ["tools"]),
        ("provider", Provider, "enabled", [], False, ["games"]),
        (
            "dependent_game",
            GameAdapterPlugin,
            "enabled",
            ["demo-service"],
            True,
            ["games"],
        ),
        ("unknown", None, "disabled", [], None, []),
    ]
    entries = []
    for name, cls, state, requires, expected, impact in cases:
        uid = registry.add(
            PluginRecord,
            payload={
                "info": {"plugin_name": name, "state": state, "requires": requires}
            },
        )
        entries.append((uid, cls, expected, impact))
    await registry.commit()
    for uid, cls, _, _ in entries:
        registry[uid]._plugin_cls = cls
    monkeypatch.setattr(Config, "plugin_registry", registry)

    app = FastAPI()
    app.include_router(router)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        for path in ("/api/plugin/registry/get", "/api/plugin_registry/get"):
            response = await client.post(path, json={})
            response.raise_for_status()
            body = response.json()
            assert body["code"] == 200, body
            for uid, _, expected, impact in entries:
                assert body["data"][str(uid)]["disableImpact"] == impact
                assert body["data"][str(uid)]["isAdapter"] is expected
