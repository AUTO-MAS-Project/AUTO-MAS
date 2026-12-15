"""验收真实游戏专项对不支持操作的隐藏声明。"""

import importlib

import pytest

from app.api.games import GameGetIn, get_games
from app.config import ConfigCollection
from app.core import Config
from app.core.game_manager import _GameManager
from app.models.emulator import DeviceStatus


def fields(hints):
    return {hint["field"] for hint in hints["action"]}


@pytest.mark.asyncio
@pytest.mark.parametrize("package", ["general_emulator_adapter", "mod_avd_adapter"])
async def test_plugin_config_keeps_unsupported_actions_hidden(
    isolated_app_paths, monkeypatch, package
):
    adapter = importlib.import_module(package).PLUGIN()
    games = ConfigCollection.build([adapter.game_class])
    monkeypatch.setattr(Config, "GameConfig", games)
    await games.activate()
    uid = games.add(adapter.game_class)
    await games.commit()
    game = games[uid]
    device_uid = game.devices.add(adapter.device_class)
    await game.devices.commit()
    game.devices[device_uid].info.status = DeviceStatus.ONLINE
    await game.devices[device_uid].commit()
    _GameManager.create_control(config=game, control_class=adapter.control_class)
    snapshot = (await get_games(GameGetIn(gameId=uid))).model_dump()["data"][str(uid)]
    actions = fields(snapshot["devices"]["data"][str(device_uid)]["ui"]["hints"])
    if package == "general_emulator_adapter":
        assert "settings" not in actions
        assert "capture" not in fields(snapshot["ui"]["hints"])
    else:
        assert not actions.intersection({"minimize", "maximize", "open_store"})
        assert "settings" in actions
