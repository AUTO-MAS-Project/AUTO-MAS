"""通过插件注册表 HTTP 接口查询已启用专项的类型归属。"""

from typing import Literal

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import Field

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
from app.plugin.base.script import ScriptAdapterPlugin, ScriptTypeDecl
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
            creation_group="general" if with_plan else None,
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
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:

        async def ownership(path):
            response = await client.post(path, json={"recordId": str(uid)})
            response.raise_for_status()
            body = response.json()
            assert body["code"] == 200, body
            return body["data"][str(uid)]["providedScript"]

        await Plugin.enable(record)
        try:
            provided = await ownership("/api/plugin/registry/get")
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
                "planRequiresScript": False,
                "creationGroup": "general" if with_plan else None,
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
