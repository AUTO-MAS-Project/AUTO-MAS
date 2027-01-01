"""宿主新建账号时的原生来源与游戏绑定默认值。"""

from typing import Annotated

import pytest
import pytest_asyncio
from pydantic import Field

from app.config import (
    ConfigCollection,
    UiVisibility,
    collection,
    config_manager,
    ui,
)
from app.core import Config, Plugin
from app.models.config import ScriptEntry, UserEntry
from app.models.config.game import GameDeviceEntry, GameEntry
from app.models.config.game_binding import AccountGameBinding
from app.utils import BASE_NATIVE, BASE_SHARED
from tests.support.script_adapter import SampleConfig


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("script_key", "expected"),
    [
        ("MAA", (BASE_NATIVE, False)),
        ("Whimbox", (BASE_NATIVE, False)),
        ("SRC", (BASE_NATIVE, False)),
        ("BetterGI", (BASE_NATIVE, False)),
        ("MaaEnd", (BASE_NATIVE, False)),
        ("OkNte", (BASE_NATIVE, False)),
        ("Other", (BASE_SHARED, True)),
    ],
)
async def test_native_defaults_for_plugins_without_declared_defaults(
    monkeypatch, script_key, expected
):
    scripts = ConfigCollection.build([ScriptEntry])
    await scripts.activate()
    script_id = scripts.add(ScriptEntry)
    await scripts.commit()
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    monkeypatch.setattr(Plugin, "script_classes", lambda: {script_key: ScriptEntry})
    monkeypatch.setattr(Plugin, "script_types", {})

    _, user = await Config.add_user(str(script_id), native_defaults=True)
    assert (user.info.mode, user.info.if_quick_config) == expected


class HiddenGameUser(UserEntry):
    game: Annotated[AccountGameBinding, ui(visibility=UiVisibility.HIDE)] = Field(
        default_factory=AccountGameBinding
    )


class HiddenGameScript(ScriptEntry):
    users: ConfigCollection[HiddenGameUser] = collection(HiddenGameUser)


@pytest_asyncio.fixture
async def game_host(monkeypatch):
    games = ConfigCollection.build(GameEntry)
    monkeypatch.setitem(config_manager._collections, "games", games)
    await games.activate()
    first = games.add(GameEntry)
    second = games.add(GameEntry)
    await games.commit()
    scripts = ConfigCollection.build([ScriptEntry, HiddenGameScript, SampleConfig])
    await scripts.activate()
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    monkeypatch.setattr(Plugin, "script_classes", lambda: {"OkNte": ScriptEntry})
    monkeypatch.setattr(Plugin, "script_types", {})
    return scripts, games[first], second


@pytest.mark.asyncio
@pytest.mark.parametrize("native_defaults", [False, True])
async def test_add_user_inherits_game_without_device(game_host, native_defaults):
    scripts, game, _ = game_host
    device_id = game.devices.add(GameDeviceEntry)
    await game.devices.commit()
    uid = scripts.add(
        ScriptEntry,
        payload={"game": {"game_id": str(game.uid), "device_id": str(device_id)}},
    )
    await scripts.commit()

    _, user = await Config.add_user(str(uid), native_defaults=native_defaults)
    assert (user.game.game_id, user.game.device_id) == ("@parent", "-")


@pytest.mark.asyncio
@pytest.mark.parametrize("script_type", [ScriptEntry, HiddenGameScript, SampleConfig])
async def test_add_user_skips_missing_or_hidden_game(game_host, script_type):
    scripts, game, _ = game_host
    uid = scripts.add(script_type)
    await scripts.commit()
    script = scripts[uid]
    if script_type is not ScriptEntry:
        script.game.game_id = game.uid
        await script.commit()
        assert script.game.game_id == game.uid

    _, user = await Config.add_user(str(uid))
    assert user.game.game_id == "-"


@pytest.mark.asyncio
async def test_add_user_preserves_explicit_game_and_existing_account(game_host):
    scripts, first, second = game_host
    uid = scripts.add(ScriptEntry, payload={"game": {"game_id": str(first.uid)}})
    await scripts.commit()

    user_id, user = await Config.add_user(str(uid), payload={"game": {"game_id": "-"}})
    assert user.game.game_id == "-"
    existing_id, existing = await Config.add_user(str(uid), first_only=True)
    assert existing_id == user_id
    assert existing.game.game_id == "-"

    _, independent = await Config.add_user(
        str(uid), payload={"game": {"game_id": str(second)}}
    )
    assert independent.game.game_id == second
