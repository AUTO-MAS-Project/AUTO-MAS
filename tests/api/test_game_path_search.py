"""添加游戏时预览路径不改变配置，也不替换通用搜索的导入结果。"""

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

import app.api.games as games_api
from app.config import ConfigCollection
from app.core import Config, Plugin
from app.core.game_manager import _GameManager
from app.models.config.managed_emulator import (
    ManagedEmulatorDevice,
    ManagedEmulatorEntry,
)
from app.models.config.plugin import PluginRecord
from app.plugin.base.game import GameAdapterPlugin, GameTypeDecl
from app.plugin.calls import CallGate
from tests.support.emulator import ProbeControl


@pytest.mark.asyncio
async def test_path_search_is_scoped_and_keeps_bulk_import(
    isolated_app_paths, monkeypatch, tmp_path
):
    class MuMuGame(ManagedEmulatorEntry):
        pass

    class LDPlayerGame(ManagedEmulatorEntry):
        pass

    first = tmp_path / "MuMuManager.exe"
    second = tmp_path / "alternative" / "MuMuManager.exe"
    ld = tmp_path / "ldconsole.exe"
    second.parent.mkdir()
    for path in (first, second, ld):
        path.touch()

    scanned = []

    def mumu(path):
        return MuMuGame(info=MuMuGame.Info(path=path))

    mumu_paths = [first, second, second]

    async def search_mumu():
        scanned.append("mumu")
        return [mumu(path) for path in mumu_paths]

    async def search_ldplayer():
        scanned.append("ldplayer")
        return [LDPlayerGame(info=LDPlayerGame.Info(path=ld))]

    class MuMuAdapter(GameAdapterPlugin):
        game_type_key = "mumu"
        decl = GameTypeDecl(MuMuGame, ManagedEmulatorDevice, ProbeControl, search_mumu)

    class LDPlayerAdapter(GameAdapterPlugin):
        game_type_key = "ldplayer"
        decl = GameTypeDecl(
            LDPlayerGame, ManagedEmulatorDevice, ProbeControl, search_ldplayer
        )

    mumu_record = PluginRecord.build(
        info={"plugin_name": "mumu_adapter", "state": "enabled"}
    )
    ld_record = PluginRecord.build(
        info={"plugin_name": "ldplayer_adapter", "state": "enabled"}
    )
    mumu_record._plugin_cls = MuMuAdapter
    ld_record._plugin_cls = LDPlayerAdapter
    ldg = CallGate()
    monkeypatch.setattr(Plugin, "list_plugins", lambda: [mumu_record, ld_record])
    monkeypatch.setattr(
        Plugin,
        "game_types",
        {mumu_record.uid: MuMuAdapter.decl, ld_record.uid: LDPlayerAdapter.decl},
    )
    monkeypatch.setattr(
        Plugin, "_calls", {mumu_record.uid: CallGate(), ld_record.uid: ldg}
    )
    monkeypatch.setattr(
        Config,
        "plugin_registry",
        {mumu_record.uid: mumu_record, ld_record.uid: ld_record},
    )
    games = ConfigCollection.build([MuMuGame, LDPlayerGame])
    monkeypatch.setattr(Config, "GameConfig", games)
    await games.activate()
    uid = games.add(MuMuGame, payload={"info": {"path": str(first)}})
    await games.commit()
    manager = _GameManager()
    monkeypatch.setattr(games_api, "GameManager", manager)
    app = FastAPI()
    app.include_router(games_api.router)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        bulk = (await client.post("/api/games/search")).json()["data"]
        ld_uid = next(key for key, row in bulk.items() if row["path"] == str(ld))
        assert all(row["path"] != str(first) for row in bulk.values())

        scanned.clear()
        preview = await client.post("/api/games/search/paths", json={"type": "mumu"})
        assert preview.status_code == 200
        assert preview.json()["data"] == [str(second)]
        assert scanned == ["mumu"]
        assert [game_uid for game_uid, _ in games.items()] == [uid]

        mumu_paths[:] = [first]
        already_added = await client.post(
            "/api/games/search/paths", json={"type": "mumu"}
        )
        assert already_added.json()["data"] == []
        assert [game_uid for game_uid, _ in games.items()] == [uid]

        ldg.accepting = False
        empty = await client.post("/api/games/search/paths", json={"type": "ldplayer"})
        assert empty.json()["data"] == []
        assert scanned == ["mumu", "mumu"]
        invalid = await client.post("/api/games/search/paths", json={"type": "general"})
        assert invalid.status_code == 422

        imported = await client.post("/api/games/import", json={"gameId": ld_uid})
        assert imported.status_code == 200
        assert imported.json()["data"][ld_uid]["info"]["path"] == str(ld)
