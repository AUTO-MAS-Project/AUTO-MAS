"""受控操作由配置定义提供显隐，普通模拟器不显示受控设置。"""

from typing import Annotated

import pytest
from pydantic import Field

from app.api.games import GameGetIn, get_games
from app.config import ConfigCollection, UiVisibility, config_manager, ui
from app.core import Config
from app.core.game_manager import _GameManager
from app.models.config.managed_emulator import (
    ManagedEmulatorDevice,
    ManagedEmulatorEntry,
)
from tests.support.emulator import ProbeControl


class HiddenGuardGame(ManagedEmulatorEntry):
    class Info(ManagedEmulatorEntry.Info):
        config_guard: Annotated[bool, ui(visibility=UiVisibility.HIDE)] = Field(
            default=False, description="此配置不提供自动守卫"
        )

    info: Info = Field(default_factory=Info)  # pyright: ignore[reportIncompatibleVariableOverride]


def fields(hints):
    return {hint["field"] for hint in hints["action"]}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "game_class, guarded", [(ManagedEmulatorEntry, True), (HiddenGuardGame, False)]
)
async def test_capture_hint_follows_config_visibility(
    isolated_app_paths, tmp_path, monkeypatch, game_class, guarded
):
    games = ConfigCollection.build([game_class])
    monkeypatch.setitem(config_manager._collections, "games", games)
    monkeypatch.setattr(Config, "GameConfig", games)
    executable = tmp_path / "probe.exe"
    executable.touch()
    await games.activate()
    game_uid = games.add(
        game_class,
        payload={"info": {"path": str(executable), "config_guard": True}},
    )
    await games.commit()
    game = games[game_uid]
    device = game.devices.add(ManagedEmulatorDevice, payload={"info": {"index": "0"}})
    await game.devices.commit()
    game.info.baselines = {str(device): {"resolution_width": 1280}}
    await game.commit()
    _GameManager.create_control(config=game, control_class=ProbeControl)
    snapshot = (await get_games(GameGetIn(gameId=game_uid))).model_dump()["data"][
        str(game_uid)
    ]
    assert ("capture" in fields(snapshot["ui"]["hints"])) is guarded
    assert "settings" in fields(snapshot["devices"]["data"][str(device)]["ui"]["hints"])


@pytest.mark.asyncio
async def test_device_extension_uses_config_snapshot_and_readonly_hints(
    isolated_app_paths, tmp_path, monkeypatch
):
    """游戏快照包含插件扩展字段与只读提示。"""
    from typing import Annotated

    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from pydantic import Field

    from app.api.games import router
    from app.config import ConfigGroup, DualKeyCollection, UiVisibility, collection, ui
    from app.config.fields.hints import UI_MASKED_VALUE

    class InformationDevice(ManagedEmulatorDevice):
        class Details(ConfigGroup):
            renderer: str = Field(default="vulkan", description="渲染器")
            secret: Annotated[str, ui(visibility=UiVisibility.MASKED)] = Field(
                default="private-value", description="掩码信息"
            )
            hidden: Annotated[str, ui(visibility=UiVisibility.HIDE)] = Field(
                default="hidden-value", description="隐藏信息"
            )

        details: Annotated[Details, ui(visibility=UiVisibility.DISABLE)] = Field(
            default_factory=Details
        )

    class InformationGame(ManagedEmulatorEntry):
        devices: DualKeyCollection[InformationDevice] = collection(  # pyright: ignore[reportIncompatibleVariableOverride]
            InformationDevice, collection_type=DualKeyCollection
        )

    games = ConfigCollection.build([InformationGame])
    monkeypatch.setattr(Config, "GameConfig", games)
    await games.activate()
    executable = tmp_path / "probe.exe"
    executable.touch()
    uid = games.add(InformationGame, payload={"info": {"path": str(executable)}})
    await games.commit()
    game = games[uid]
    device_uid = game.devices.add(InformationDevice)
    await game.devices.commit()
    _GameManager.create_control(config=game, control_class=ProbeControl)
    app = FastAPI()
    app.include_router(router)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post("/api/games/get", json={"gameId": str(uid)})
        assert response.status_code == 200
        body = response.json()
        assert body["data"][str(uid)]["devices"]["data"][str(device_uid)][
            "details"
        ] == {"renderer": "vulkan", "secret": UI_MASKED_VALUE}
        assert "runtime" not in body
        hint = body["data"][str(uid)]["devices"]["data"][str(device_uid)]["ui"][
            "hints"
        ]["details"][0]
        assert hint["field"] == "renderer" and hint["editable"] is False
        saved = game.model_dump(mode="json", context={"audience": "persist"})
        assert "ui" not in saved
        assert "ui" not in saved["devices"]["data"][str(device_uid)]
        ticket = await game.lock_s(cascade=False)
        try:
            locked = (
                await client.post("/api/games/get", json={"gameId": str(uid)})
            ).json()
            ui = locked["data"][str(uid)]["ui"]
            assert ui["in_use"] is True
            assert (
                next(item for item in ui["hints"]["action"] if item["field"] == "save")[
                    "editable"
                ]
                is False
            )
        finally:
            await game.unlock(ticket)
        rejected = await client.post(
            "/api/games/update",
            json={"gameId": str(uid), "data": {"ui": {"in_use": True}}},
        )
        assert rejected.json()["code"] == 409
