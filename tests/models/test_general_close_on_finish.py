"""通用脚本关闭游戏开关的默认值、旧配置迁移和游戏绑定可见性。"""

import pytest
import pytest_asyncio

from app.config import ConfigCollection, UiVisibility, config_manager
from app.models.config import GeneralConfig, GeneralUserConfig
from app.models.config.game import GameEntry


@pytest_asyncio.fixture
async def scripts(monkeypatch):
    games = ConfigCollection.build([GameEntry])
    monkeypatch.setitem(config_manager._collections, "games", games)
    await games.activate()
    collection = ConfigCollection.build([GeneralConfig])
    await collection.activate()
    return collection


def test_default_close_on_finish_is_off(scripts):
    script = GeneralConfig()
    assert script.Game.CloseOnFinish is False
    assert script._game_visibility() == UiVisibility.HIDE


def test_legacy_config_keeps_close_behavior_following_enabled(scripts):
    enabled = GeneralConfig.model_validate(
        GeneralConfig.normalize_payload({"Game": {"Enabled": True}})
    )
    assert enabled.Game.CloseOnFinish is True
    assert enabled._game_visibility() == UiVisibility.SHOW

    disabled = GeneralConfig.model_validate(
        GeneralConfig.normalize_payload({"Game": {"Enabled": False}})
    )
    assert disabled.Game.CloseOnFinish is False
    assert disabled._game_visibility() == UiVisibility.HIDE


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("true", True), ("false", False), ("0", False), (True, True), (False, False)],
)
def test_legacy_enabled_value_is_parsed_before_migration(scripts, raw, expected):
    script = GeneralConfig.model_validate(
        GeneralConfig.normalize_payload({"Game": {"Enabled": raw}})
    )
    assert script.Game.Enabled is expected
    assert script.Game.CloseOnFinish is expected
    assert script._game_visibility() == (
        UiVisibility.SHOW if expected else UiVisibility.HIDE
    )


def test_explicit_close_on_finish_is_not_overwritten(scripts):
    payload = GeneralConfig.normalize_payload(
        {"Game": {"Enabled": False, "CloseOnFinish": True}}
    )
    script = GeneralConfig.model_validate(payload)
    assert script.Game.CloseOnFinish is True
    assert script._game_visibility() == UiVisibility.SHOW

    kept = GeneralConfig.model_validate(
        GeneralConfig.normalize_payload(
            {"Game": {"Enabled": True, "CloseOnFinish": False}}
        )
    )
    assert kept.Game.CloseOnFinish is False
    assert kept._game_visibility() == UiVisibility.SHOW


@pytest.mark.asyncio
async def test_user_game_binding_follows_close_only_script(scripts):
    script_uid = scripts.add(
        GeneralConfig, payload={"Game": {"Enabled": False, "CloseOnFinish": True}}
    )
    await scripts.commit()
    script = scripts[script_uid]
    user_uid = script.UserData.add(GeneralUserConfig)
    await script.UserData.commit()
    assert script.UserData[user_uid]._game_visibility() == UiVisibility.SHOW

    script.Game.CloseOnFinish = False
    await script.commit()
    assert script.UserData[user_uid]._game_visibility() == UiVisibility.HIDE
