"""显式继承校验、托管联动和一次性旧配置转换。"""

from typing import ClassVar
from uuid import uuid4

import pytest
import pytest_asyncio
from pydantic import Field, ValidationError

from app.config import ConfigCollection, ConfigGroup, config_manager
from app.core.config.upgrade import migrate_game_parent_bindings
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
async def test_stored_game_choice_is_task_input_only():
    from app.config.task_projection import _export_task_input
    from app.execution_session.projection import runtime_paths

    class Choice(ConfigGroup):
        game_id: str = "-"
        device_id: str = "-"
        unavailable_reason: str = ""

    class ProjectedScript(ScriptEntry):
        game_binding_groups: ClassVar[tuple[str, ...]] = ("game", "selection")
        selection: Choice = Field(default_factory=Choice)

    script = ProjectedScript.build(payload={"selection": {"game_id": str(uuid4())}})
    await script.activate()
    snapshot = _export_task_input(script)
    assert snapshot["selection"]["game_id"] == script.selection.game_id
    assert all(
        group not in ("game", "selection")
        for group, _ in runtime_paths(script, snapshot)
    )


@pytest.mark.asyncio
async def test_inheritance_can_remain_pending_without_selected_script_game(bindings):
    _, scripts, selected, _, _ = bindings
    selected.users.add(UserEntry, payload={"game": {"game_id": "@parent"}})
    await selected.users.commit()
    empty_uid = scripts.add(ScriptEntry)
    await scripts.commit()
    empty = scripts[empty_uid]
    empty.users.add(UserEntry, payload={"game": {"game_id": "@parent"}})
    await empty.users.commit()
    assert next(iter(empty.users.values())).game.game_id == "@parent"
    with pytest.raises(ValidationError):
        ScriptEntry.model_validate({"game": {"game_id": "@parent"}})


@pytest.mark.asyncio
async def test_clearing_script_keeps_account_choices(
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
    assert script.users[inherited_uid].game.game_id == "@parent"
    assert script.users[inherited_uid].game.device_id == "-"
    assert script.users[independent_uid].game.game_id == second.uid
    assert script.users[independent_uid].game.device_id == own_device
    assert script.users[none_uid].game.game_id == "-"
    script.game.game_id = first.uid
    await script.commit()
    assert script.users[inherited_uid].game.game_id == "@parent"


@pytest.mark.asyncio
async def test_parent_clear_does_not_write_locked_inherited_account(bindings):
    _, _, script, first, _ = bindings
    user_uid = script.users.add(UserEntry, payload={"game": {"game_id": "@parent"}})
    await script.users.commit()
    user = script.users[user_uid]
    ticket = await user.lock_s()
    try:
        script.game.game_id = "-"
        script.game.device_id = "-"
        await script.commit()
        assert script.game.game_id == "-"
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


@pytest.mark.asyncio
async def test_explicit_same_target_binding_survives_migration_and_parent_changes(
    bindings, tmp_path
):
    games, scripts, script, first, second = bindings
    first_device = script.game.device_id
    second_device = next(iter(second.devices.keys()))
    explicit_same = script.users.add(
        UserEntry,
        payload={"game": {"game_id": str(first.uid), "device_id": str(first_device)}},
    )
    inherited = script.users.add(UserEntry)
    await script.users.commit()
    io.write_file(
        tmp_path / "games.yaml",
        games.model_dump(mode="json", context={"audience": "persist"}),
    )
    io.write_file(
        tmp_path / "scripts.yaml",
        scripts.model_dump(mode="json", context={"audience": "persist"}),
    )
    migrate_game_parent_bindings(tmp_path)
    document = io.read_dict_file(tmp_path / "scripts.yaml")
    migrated = document["data"][str(script.uid)]["users"]["data"]
    assert migrated[str(explicit_same)]["game"]["game_id"] == str(first.uid)
    assert migrated[str(explicit_same)]["game"]["device_id"] == str(first_device)
    assert migrated[str(inherited)]["game"]["game_id"] == "@parent"

    script.users[inherited].game.game_id = migrated[str(inherited)]["game"]["game_id"]
    await script.users[inherited].commit()
    script.game.game_id = second.uid
    script.game.device_id = second_device
    await script.commit()
    assert script.users[explicit_same].game.game_id == first.uid
    assert script.users[explicit_same].game.device_id == first_device
    assert script.users[inherited].game.game_id == "@parent"

    script.game.game_id = "-"
    script.game.device_id = "-"
    await script.commit()
    assert script.users[explicit_same].game.game_id == first.uid
    assert script.users[explicit_same].game.device_id == first_device
    assert script.users[inherited].game.game_id == "@parent"
    assert script.users[inherited].game.device_id == "-"


@pytest.mark.parametrize("interruption", ["before_replace", "after_replace"])
def test_inheritance_migration_resumes_prepared_checkpoint(
    tmp_path, monkeypatch, interruption
):
    from pathlib import Path

    game, script, user = map(str, (uuid4(), uuid4(), uuid4()))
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
                    "game": {"game_id": game},
                    "users": {
                        "order": [{"uid": user, "type": "UserEntry"}],
                        "data": {user: {"game": {"game_id": "-"}}},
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
            migrate_game_parent_bindings(tmp_path)
    migrate_game_parent_bindings(tmp_path)
    document = io.read_dict_file(tmp_path / "scripts.yaml")
    assert (
        document["data"][script]["users"]["data"][user]["game"]["game_id"] == "@parent"
    )
    marker = io.read_dict_file(tmp_path / ".config-migration-v2.json")
    assert marker["steps"]["game_parent_binding"]["state"] == "complete"
