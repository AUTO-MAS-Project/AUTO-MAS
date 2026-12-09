"""通过插件注册表 HTTP 接口查询已启用专项的类型归属。"""

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import Field

from app.api import scripts_router
from app.api.plugin import router
from app.config import ConfigCollection, ConfigGroup, collection, config_manager
from app.core import Config, Plugin
from app.models.config import (
    PlanEntry,
    PluginRecord,
    PluginRegistryCollection,
    ScriptEntry,
    UserEntry,
)
from app.models.config.game import GameEntry
from app.models.task import TaskMode
from app.plugin.base.script import ScriptAdapterPlugin, ScriptTypeDecl
from app.task.user_expander import UserExpander


class Demo15UserConfig(UserEntry):
    pass


class Demo15LoginConfig(Demo15UserConfig):
    class Credentials(ConfigGroup):
        Id: str = ""
        Password: str = ""

    Info: Credentials = Field(default_factory=Credentials)


class Demo15PlanConfig(PlanEntry):
    pass


class Demo15Expander(UserExpander):
    pass


@pytest.mark.asyncio
@pytest.mark.parametrize("with_plan", [True, False], ids=["with-plan", "without-plan"])
@pytest.mark.parametrize("auto_proxy", [True, False], ids=["auto-proxy", "config-only"])
async def test_registry_provided_script(monkeypatch, with_plan, auto_proxy):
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
            supported_modes=(TaskMode.AUTO_PROXY, TaskMode.SCRIPT_CONFIG)
            if auto_proxy
            else (TaskMode.SCRIPT_CONFIG,),
            supports_game_binding=None if with_plan else False,
            desktop_session_check=None
            if with_plan
            else lambda config, elevated: "admin_required",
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
    scripts = ConfigCollection[ScriptEntry].build()
    plans = ConfigCollection[PlanEntry].build()
    games = ConfigCollection[GameEntry].build([GameEntry])
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    monkeypatch.setattr(Config, "GameConfig", games)
    monkeypatch.setitem(config_manager._collections, "games", games)
    await scripts.activate()
    await plans.activate()
    await games.activate()
    monkeypatch.setattr(Config, "PlanConfig", plans)

    app = FastAPI()
    app.include_router(router)
    app.include_router(scripts_router)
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
            assert provided == {
                "scriptKey": "Demo15",
                "scriptConfigType": "DemoRunnerConfig",
                "userConfigType": "Demo15LoginConfig"
                if with_plan
                else "Demo15UserConfig",
                "planConfigType": "Demo15PlanConfig" if with_plan else None,
                "supportsGameBinding": with_plan,
                "supportsDesktopSession": with_plan and auto_proxy,
                "hasAccountField": with_plan,
                "hasPasswordField": with_plan,
                "firstAccountMode": "direct",
                "blockSurfaces": [],
            }
            assert await ownership("/api/plugin_registry/get") == provided
            # 无旧分身回调的类型可声明分身；同一个插件的托管详情按实际游戏实例判断。
            gid = games.add(
                GameEntry, payload={"info": {"concurrent_execution": False}}
            )
            await games.commit()
            sid = scripts.add(DemoRunnerConfig, payload={"game": {"game_id": str(gid)}})
            await scripts.commit()

            async def desktop_support():
                response = await client.post(
                    "/api/scripts/get", json={"scriptId": str(sid)}
                )
                response.raise_for_status()
                body = response.json()
                assert body["code"] == 200, body
                return body["index"][0]["desktopSessionSupported"]

            assert await desktop_support() is (with_plan and auto_proxy)
            games[gid].info.concurrent_execution = True
            await games[gid].commit()
            assert await desktop_support() is False
        finally:
            await Plugin.disable(record)
        assert await ownership("/api/plugin/registry/get") is None
