"""游戏候选由配置字段定义和当前显隐提供，保存复用配置校验。"""

from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

from app.api import games_router, scripts_router
from app.config import ConfigCollection, config_manager
from app.core import Config, Plugin
from app.models.config import GeneralConfig, GeneralUserConfig
from app.models.config.game import GameDeviceEntry, GameEntry
from app.task.game import acquire_configured_device
from app.task.general.registration import build_config_handler


@pytest_asyncio.fixture
async def binding_host(isolated_app_paths, monkeypatch):
    games = ConfigCollection.build([GameEntry])
    scripts = ConfigCollection.build([GeneralConfig])
    monkeypatch.setitem(config_manager._collections, "games", games)
    monkeypatch.setattr(Config, "GameConfig", games)
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    monkeypatch.setattr(Config, "PlanConfig", ConfigCollection.build())
    monkeypatch.setattr(
        Config, "_script_config_handlers", {GeneralConfig: build_config_handler()}
    )
    monkeypatch.setattr(Plugin, "script_types", {})
    await games.activate()
    for kind in ("emulator", "client"):
        games.add(GameEntry, payload={"info": {"type": kind}})
    await games.commit()
    for game in games.values():
        game.devices.add(GameDeviceEntry)
        await game.devices.commit()
    await scripts.activate()
    script_uid = scripts.add(GeneralConfig, payload={"Game": {"Enabled": True}})
    await scripts.commit()
    script = scripts[script_uid]
    user_uid = script.UserData.add(GeneralUserConfig)
    await script.UserData.commit()
    app = FastAPI()
    app.include_router(games_router)
    app.include_router(scripts_router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client, script, script.UserData[user_uid], tuple(games.values())


async def binding_options(client, script, account=None):
    response = await client.post(
        "/api/games/binding/options",
        json={
            "scriptId": str(script.uid),
            "userId": str(account.uid) if account else None,
        },
    )
    body = response.json()
    assert body["code"] == 200, body
    return body


@pytest.mark.asyncio
async def test_binding_options_follow_current_config_visibility(binding_host):
    client, script, account, games = binding_host
    for owner in (None, account):
        options = await binding_options(client, script, owner)
        assert options["supported"]
        values = {item["value"] for item in options["data"]}
        assert {str(game.uid) for game in games}.issubset(values)
        assert ("@parent" in values) is (owner is not None)

    disabled = await client.post(
        "/api/scripts/update",
        json={
            "scriptId": str(script.uid),
            "data": {"Game": {"Enabled": False, "CloseOnFinish": False}},
        },
    )
    assert disabled.json()["code"] == 200, disabled.json()
    for owner in (None, account):
        options = await binding_options(client, script, owner)
        assert not options["supported"]
        assert options["data"] == []

    close_only = await client.post(
        "/api/scripts/update",
        json={
            "scriptId": str(script.uid),
            "data": {"Game": {"Enabled": False, "CloseOnFinish": True}},
        },
    )
    assert close_only.json()["code"] == 200, close_only.json()
    for owner in (None, account):
        options = await binding_options(client, script, owner)
        assert options["supported"]


@pytest.mark.asyncio
async def test_same_patch_enables_binding_and_missing_device_remains_unselected(
    binding_host,
):
    client, script, _, games = binding_host
    script.Game.Enabled = False
    await script.commit()
    response = await client.post(
        "/api/scripts/update",
        json={
            "scriptId": str(script.uid),
            "data": {"Game": {"Enabled": True}, "game": {"game_id": str(games[1].uid)}},
        },
    )
    assert response.json()["code"] == 200, response.json()
    assert script.game.game_id == games[1].uid
    assert script.game.device_id == "-"
    assert await acquire_configured_device(
        script, subscriber_id=uuid4(), usage="test"
    ) == (None, None)


@pytest.mark.asyncio
async def test_parent_option_and_save_share_inheritance_validation(binding_host):
    client, script, account, games = binding_host
    options = await binding_options(client, script, account)
    inherited = next(item for item in options["data"] if item["value"] == "@parent")
    assert inherited["disabledReason"] is None
    body = {"scriptId": str(script.uid), "userId": str(account.uid)}
    pending = await client.post(
        "/api/scripts/user/update",
        json={**body, "data": {"game": {"game_id": "@parent"}}},
    )
    assert pending.json()["code"] == 200
    assert account.game.game_id == "@parent"
    script.game.game_id = games[0].uid
    await script.commit()
    inherited = next(
        item
        for item in (await binding_options(client, script, account))["data"]
        if item["value"] == "@parent"
    )
    assert inherited["disabledReason"] is None
    saved = await client.post(
        "/api/scripts/user/update",
        json={**body, "data": {"game": {"game_id": "@parent"}}},
    )
    assert saved.json()["code"] == 200, saved.json()
    assert account.game.game_id == "@parent"


@pytest.mark.asyncio
async def test_save_rejects_missing_game_and_foreign_device(binding_host):
    client, script, _, games = binding_host
    for binding in (
        {"game_id": str(uuid4())},
        {
            "game_id": str(games[0].uid),
            "device_id": str(next(iter(games[1].devices.keys()))),
        },
    ):
        response = await client.post(
            "/api/scripts/update",
            json={"scriptId": str(script.uid), "data": {"game": binding}},
        )
        assert response.json()["code"] != 200
    assert script.game.game_id == "-"
    assert script.game.device_id == "-"


@pytest.mark.asyncio
async def test_account_options_keep_shared_and_serial_targets(
    binding_host, monkeypatch
):
    from app.core import GameManager

    client, script, account, (other, parent) = binding_host
    for game in (other, parent):
        game.info.concurrent_execution = False
        await game.commit()
    script.game.game_id = parent.uid
    script.game.device_id = next(iter(parent.devices.keys()))
    await script.commit()
    for owner in (None, account):
        options = await binding_options(client, script, owner)
        assert [o["value"] for o in options["data"]] == (
            (["@parent"] if owner is not None else [])
            + [str(other.uid), str(parent.uid)]
        )
    for game in (parent, other):
        device = next(iter(game.devices.keys()))
        response = await client.post(
            "/api/scripts/user/update",
            json={
                "scriptId": str(script.uid),
                "userId": str(account.uid),
                "data": {"game": {"game_id": str(game.uid), "device_id": str(device)}},
            },
        )
        assert response.json()["code"] == 200
        assert (account.game.game_id, account.game.device_id) == (game.uid, device)

    monkeypatch.setattr(
        GameManager, "game_type_key", lambda item: "avd" if item is other else "client"
    )
    for supported in (False, True):
        monkeypatch.setattr(Config, "script_supports_mod_avd", lambda _: supported)
        for owner in (None, account):
            options = await binding_options(client, script, owner)
            hint = next(
                h for h in (owner or script).ui.hints["game"] if h["field"] == "game_id"
            )
            assert (
                str(other.uid) in {o["value"] for o in options["data"]}
            ) is supported
            assert (
                str(other.uid) in {o["value"] for o in hint["options"]}
            ) is supported
