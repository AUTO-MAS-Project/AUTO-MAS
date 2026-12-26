"""显式继承校验、托管联动和一次性旧配置转换。"""

from uuid import uuid4

import pytest
import pytest_asyncio
from pydantic import ValidationError

from app.config import ConfigCollection, config_manager
from app.config.errors import ConfigAggregateError
from app.core.config.upgrade import (
    migrate_duplicate_parent_bindings,
    migrate_game_parent_bindings,
)
from app.models.config import ScriptEntry, UserEntry
from app.models.config.game import GameDeviceEntry, GameEntry
from app.utils import io


@pytest_asyncio.fixture
async def bindings(monkeypatch):
    games = ConfigCollection.build(GameEntry)
    scripts = ConfigCollection.build(ScriptEntry)
    monkeypatch.setitem(config_manager._collections, "games", games)
    await games.activate()
    for _ in range(2):
        games.add(GameEntry)
    await games.commit()
    for game in games.values():
        game.devices.add(GameDeviceEntry)
        await game.devices.commit()
    await scripts.activate()
    first, second = tuple(games.values())
    first_device = next(iter(first.devices.keys()))
    script_uid = scripts.add(
        ScriptEntry,
        payload={"game": {"game_id": str(first.uid), "device_id": str(first_device)}},
    )
    await scripts.commit()
    return games, scripts, scripts[script_uid], first, second


@pytest.mark.asyncio
async def test_account_can_inherit_only_from_selected_script(bindings):
    _, scripts, selected, _, _ = bindings
    selected.users.add(UserEntry, payload={"game": {"game_id": "@parent"}})
    await selected.users.commit()
    empty_uid = scripts.add(ScriptEntry)
    await scripts.commit()
    empty = scripts[empty_uid]
    empty.users.add(UserEntry, payload={"game": {"game_id": "@parent"}})
    with pytest.raises(ConfigAggregateError, match="托管未选择游戏"):
        await empty.users.commit()
    assert not empty.users
    with pytest.raises(ValidationError):
        ScriptEntry.model_validate({"game": {"game_id": "@parent"}})


@pytest.mark.asyncio
async def test_clearing_script_resets_only_inherited_accounts_without_restoring(
    bindings,
):
    _, _, script, first, second = bindings
    own_device = next(iter(second.devices.keys()))
    inherited_uid = script.users.add(
        UserEntry, payload={"game": {"game_id": "@parent"}}
    )
    independent_uid = script.users.add(
        UserEntry,
        payload={"game": {"game_id": str(second.uid), "device_id": str(own_device)}},
    )
    none_uid = script.users.add(UserEntry)
    await script.users.commit()
    script.game.game_id = "-"
    script.game.device_id = "-"
    await script.commit()
    assert script.users[inherited_uid].game.game_id == "-"
    assert script.users[inherited_uid].game.device_id == "-"
    assert script.users[independent_uid].game.game_id == second.uid
    assert script.users[independent_uid].game.device_id == own_device
    assert script.users[none_uid].game.game_id == "-"
    script.game.game_id = first.uid
    await script.commit()
    assert script.users[inherited_uid].game.game_id == "-"


@pytest.mark.asyncio
async def test_inherited_account_lock_rolls_back_entire_parent_clear(bindings):
    _, _, script, first, _ = bindings
    user_uid = script.users.add(UserEntry, payload={"game": {"game_id": "@parent"}})
    await script.users.commit()
    user = script.users[user_uid]
    ticket = await user.lock_s()
    try:
        script.game.game_id = "-"
        with pytest.raises(ConfigAggregateError):
            await script.commit()
        assert script.game.game_id == first.uid
        assert user.game.game_id == "@parent"
    finally:
        await user.unlock(ticket)


@pytest.mark.asyncio
async def test_expect_is_readonly_virtual_and_not_persisted(bindings):
    _, _, script, _, _ = bindings
    assert script.game.expect is None
    assert "expect" not in script.model_dump(context={"audience": "persist"})["game"]
    with pytest.raises((AttributeError, ValueError)):
        script.game.expect = {"width": 1280}


@pytest.mark.asyncio
async def test_old_inheritance_migrates_once_and_keeps_new_unselected(
    bindings, tmp_path
):
    games, scripts, script, _, second = bindings
    inherited = script.users.add(UserEntry)
    independent = script.users.add(
        UserEntry, payload={"game": {"game_id": str(second.uid)}}
    )
    await script.users.commit()
    empty_uid = scripts.add(ScriptEntry)
    await scripts.commit()
    empty = scripts[empty_uid]
    empty_user = empty.users.add(UserEntry)
    await empty.users.commit()
    io.write_file(
        tmp_path / "games.yaml",
        games.model_dump(mode="json", context={"audience": "persist"}),
    )
    io.write_file(
        tmp_path / "scripts.yaml",
        scripts.model_dump(mode="json", context={"audience": "persist"}),
    )
    original = (tmp_path / "scripts.yaml").read_bytes()
    migrate_game_parent_bindings(tmp_path)
    document = io.read_dict_file(tmp_path / "scripts.yaml")
    users = document["data"][str(script.uid)]["users"]["data"]
    assert users[str(inherited)]["game"]["game_id"] == "@parent"
    assert users[str(independent)]["game"]["game_id"] == str(second.uid)
    assert (
        document["data"][str(empty_uid)]["users"]["data"][str(empty_user)]["game"][
            "game_id"
        ]
        == "-"
    )
    assert (
        tmp_path / "legacy-json/game-parent-binding/scripts.yaml"
    ).read_bytes() == original
    users[str(inherited)]["game"]["game_id"] = "-"
    io.write_file(tmp_path / "scripts.yaml", document)
    migrate_game_parent_bindings(tmp_path)
    assert io.read_dict_file(tmp_path / "scripts.yaml") == document


def test_duplicate_parent_binding_only_repairs_exact_available_targets(tmp_path):
    game, other, device = (str(uuid4()) for _ in range(3))
    parent = {"game_id": game, "device_id": device}
    bindings = [
        parent,
        {**parent, "device_id": str(uuid4())},
        {**parent, "game_id": other},
        {"game_id": "-", "device_id": "-"},
        {**parent, "unavailable_reason": "不可用"},
    ]
    users = {
        "order": [{"uid": str(i), "type": "UserEntry"} for i in range(len(bindings))],
        "data": {str(i): {"game": b} for i, b in enumerate(bindings)},
    }
    scripts = {
        "order": [{"uid": "s", "type": "ScriptEntry"}],
        "data": {"s": {"game": parent, "users": users}},
    }
    path = tmp_path / "scripts.yaml"
    io.write_file(path, scripts)
    io.write_file(
        tmp_path / "games.yaml",
        {
            "order": [{"uid": uid, "type": "GameEntry"} for uid in (game, other)],
            "data": {game: {}, other: {}},
        },
    )
    io.write_file(
        tmp_path / ".config-migration-v2.json",
        {"version": 2, "steps": {"game_parent_binding": {"state": "complete"}}},
    )
    migrate_duplicate_parent_bindings(tmp_path)
    backup = tmp_path / "legacy-json/game-duplicate-parent-binding/scripts.yaml"
    assert io.read_dict_file(backup) == scripts
    users["data"]["0"]["game"] = {"game_id": "@parent", "device_id": "-"}
    assert io.read_dict_file(path) == scripts
    users["data"]["0"]["game"] = parent
    io.write_file(path, scripts)
    migrate_duplicate_parent_bindings(tmp_path)
    assert io.read_dict_file(path) == scripts


@pytest.mark.parametrize(
    "migrate,step",
    [
        (migrate_game_parent_bindings, "game_parent_binding"),
        (migrate_duplicate_parent_bindings, "game_duplicate_parent_binding"),
    ],
)
@pytest.mark.parametrize("interruption", ["before_replace", "after_replace"])
def test_inheritance_migration_resumes_prepared_checkpoint(
    tmp_path, monkeypatch, interruption, migrate, step
):
    from pathlib import Path

    game, script, user = map(str, (uuid4(), uuid4(), uuid4()))
    parent = {"game_id": game, "device_id": str(uuid4())}
    binding = {"game_id": "-"} if migrate is migrate_game_parent_bindings else parent
    io.write_file(
        tmp_path / "games.yaml",
        {"order": [{"uid": game, "type": "GameEntry"}], "data": {game: {}}},
    )
    io.write_file(
        tmp_path / "scripts.yaml",
        {
            "order": [{"uid": script, "type": "ScriptEntry"}],
            "data": {
                script: {
                    "game": parent,
                    "users": {
                        "order": [{"uid": user, "type": "UserEntry"}],
                        "data": {user: {"game": binding}},
                    },
                }
            },
        },
    )
    replace = Path.replace

    def interrupted_replace(source, target):
        if not source.name.endswith(".game-parent.tmp"):
            return replace(source, target)
        if interruption == "after_replace":
            replace(source, target)
        raise OSError("interrupted migration")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", interrupted_replace)
        with pytest.raises(OSError, match="interrupted migration"):
            migrate(tmp_path)
    migrate(tmp_path)
    document = io.read_dict_file(tmp_path / "scripts.yaml")
    assert (
        document["data"][script]["users"]["data"][user]["game"]["game_id"] == "@parent"
    )
    marker = io.read_dict_file(tmp_path / ".config-migration-v2.json")
    assert marker["steps"][step]["state"] == "complete"
