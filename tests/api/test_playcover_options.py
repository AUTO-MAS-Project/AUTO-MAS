"""原生配置选项失败时，账号编辑页需要能读到插件返回的配置提示。"""

from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api import plugin
from app.core import Config, Plugin
from app.plugin.http import HttpRegistry, collect_route_decls
from tests.config_support import activate_config


@pytest.mark.asyncio
async def test_native_option_routes_return_actionable_configuration_errors(
    tmp_path, monkeypatch
):
    sources = Path(__file__).resolve().parents[2] / "examples/macos-plugins"
    for name in ("maa_mac_common", "maa_cli_adapter", "maa_playcover_adapter"):
        monkeypatch.syspath_prepend(sources / name / "src")
    from maa_cli_adapter import MaaCliConfig, MaaCliPlugin, MaaCliUserConfig
    from maa_playcover_adapter import (
        PlayCoverConfig,
        PlayCoverPlugin,
        PlayCoverUserConfig,
    )

    cli = MaaCliConfig(cli={"directory": tmp_path})
    play = PlayCoverConfig(project={"directory": tmp_path})
    registry = HttpRegistry()
    monkeypatch.setattr(Plugin, "http", registry)
    monkeypatch.setattr(Config, "ScriptConfig", {cli.uid: cli, play.uid: play})
    app = FastAPI()
    app.include_router(plugin.router)
    async with AsyncClient(
        transport=ASGITransport(app), base_url="http://test"
    ) as client:
        for name, adapter, script, user_type, route, expected in (
            (
                "maa_cli_adapter",
                MaaCliPlugin(),
                cli,
                MaaCliUserConfig,
                "profiles",
                "找不到 profiles 目录",
            ),
            (
                "maa_playcover_adapter",
                PlayCoverPlugin(),
                play,
                PlayCoverUserConfig,
                "tasks",
                "请在托管设置中选择",
            ),
        ):
            registry.mount(name, collect_route_decls(adapter))
            await activate_config(script)
            user = script.users.add(user_type)
            await script.users.commit()
            for query, hint in (
                ({}, "有效"),
                ({"configUid": "bad"}, "有效"),
                ({"configUid": str(uuid4())}, "不属于"),
                ({"configUid": str(user)}, expected),
            ):
                response = await client.get(
                    f"/api/plugin/{name}/options/{route}", params=query
                )
                assert response.status_code == 400
                assert hint in response.json()["detail"]
