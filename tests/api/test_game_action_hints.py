"""游戏页动作提示：「记录配置守卫基准」跟着插件是否实现守卫走，不按模拟器类型。"""

import pytest

from app.api.games import GameGetIn, get_games
from app.config import ConfigCollection, config_manager
from app.core import Config
from app.core.game_manager import _GameManager
from app.plugin.base.emulator import EmulatorControl

control_module = pytest.importorskip("ldplayer_adapter.control")
from ldplayer_adapter.config import LDPlayerDevice, LDPlayerGame  # noqa: E402


class GuardedAvd(control_module.Control):
    """品牌为 ModAVD、仍带配置守卫的控制器（相当于 ModAVD 适配 0.1.1）。"""

    kind = "avd"


class UnguardedAvd(control_module.Control):
    """品牌为 ModAVD、已去掉配置守卫的控制器（相当于 ModAVD 适配 0.1.2）。"""

    kind = "avd"
    capture_baseline = EmulatorControl.capture_baseline


def fields(hints):
    return {hint["field"] for hint in hints["action"]}


@pytest.mark.asyncio
async def test_capture_hint_follows_plugin_guard_support(
    isolated_app_paths, tmp_path, monkeypatch
):
    games = ConfigCollection.build([LDPlayerGame])
    monkeypatch.setitem(config_manager._collections, "games", games)
    monkeypatch.setattr(Config, "GameConfig", games)
    executable = tmp_path / "ldconsole.exe"
    executable.touch()
    await games.activate()
    game_uid = games.add(
        LDPlayerGame,
        payload={"info": {"path": str(executable), "config_guard": True}},
    )
    await games.commit()
    game = games[game_uid]
    device = game.devices.add(LDPlayerDevice, payload={"info": {"index": "0"}})
    await game.devices.commit()
    game.info.baselines = {str(device): {"resolution_width": 1280}}
    await game.commit()
    # 守卫开着、已记录过基准：入口是否出现只看插件，不看这些数据
    assert game.info.config_guard is True
    assert game.info.baselines == {str(device): {"resolution_width": 1280}}

    for control_class, guarded in (
        (control_module.Control, True),
        (GuardedAvd, True),
        (UnguardedAvd, False),
    ):
        _GameManager.create_control(config=game, control_class=control_class)
        snapshot = (await get_games(GameGetIn(gameId=game_uid))).model_dump()["data"][
            str(game_uid)
        ]
        assert snapshot["ui"]["hints"] == game.ui.hints
        assert ("capture" in fields(snapshot["ui"]["hints"])) is guarded
        # 设备上依赖实例设置能力的入口不受影响
        assert "settings" in fields(
            snapshot["devices"]["data"][str(device)]["ui"]["hints"]
        )


@pytest.mark.asyncio
async def test_device_extension_uses_config_snapshot_and_readonly_hints(
    isolated_app_paths, tmp_path, monkeypatch
):
    """游戏快照包含插件扩展字段与只读提示，旧实例详情接口不再存在。"""
    from typing import Annotated

    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from pydantic import Field

    from app.api.games import router
    from app.config import ConfigGroup, DualKeyCollection, UiVisibility, collection, ui
    from app.config.fields.hints import UI_MASKED_VALUE

    class InformationDevice(LDPlayerDevice):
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

    class InformationGame(LDPlayerGame):
        devices: DualKeyCollection[InformationDevice] = collection(  # pyright: ignore[reportIncompatibleVariableOverride]
            InformationDevice, collection_type=DualKeyCollection
        )

    games = ConfigCollection.build([InformationGame])
    monkeypatch.setattr(Config, "GameConfig", games)
    await games.activate()
    executable = tmp_path / "ldconsole.exe"
    executable.touch()
    uid = games.add(InformationGame, payload={"info": {"path": str(executable)}})
    await games.commit()
    game = games[uid]
    device_uid = game.devices.add(InformationDevice)
    await game.devices.commit()
    _GameManager.create_control(config=game, control_class=control_module.Control)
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
        assert (
            body["data"][str(uid)]["ui"]["hints"]
            == game.model_dump(mode="json")["ui"]["hints"]
        )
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
        assert (
            await client.post("/api/games/device/options", json={})
        ).status_code == 404
