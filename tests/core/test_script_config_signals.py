"""托管集合信号与磁盘目录共享配置事务边界。"""

import json
from functools import partial
from pathlib import Path
from typing import Annotated
from uuid import uuid4

import pytest
from pydantic import Field

from app.config import (
    ConfigCollection,
    ConfigEntry,
    ConfigGroup,
    EncryptedValue,
    config_manager,
    encrypted,
)
from app.config.errors import ConfigAggregateError
from app.core import Config
from app.core.config import script_data
from app.core.config.manager import _update_config_entry
from app.models.config import (
    GeneralConfig,
    GeneralUserConfig,
    UserConfigMode,
    UserEntry,
)

pytestmark = pytest.mark.asyncio


async def test_account_mode_roundtrips_existing_values():
    for mode in UserConfigMode:
        info = UserEntry.Info.model_validate({"mode": mode.value})
        assert info.mode is mode
        assert info.model_dump(mode="json")["mode"] == mode.value


async def test_public_group_patch_exposes_only_explicit_typed_values():
    class Account(ConfigEntry):
        class Fields(ConfigGroup):
            alias: str | None = "default"
            token: Annotated[str, encrypted()] = ""
            count: int = 0

        options: Fields = Field(default_factory=Fields)

    token = EncryptedValue("DPAPI:test-ciphertext")
    patch = Account.parse_patch({"options": {"alias": None, "token": token}})
    explicit = patch.explicit_group_patch()
    assert explicit["options"]["alias"] is None
    assert "count" not in explicit["options"]
    assert explicit["options"]["token"] is token
    assert Account.parse_patch({}).explicit_group_patch() == {}


async def test_user_patch_rollback_is_owned_by_the_editing_entry_point():
    class Account(UserEntry):
        class Preferences(ConfigGroup):
            first: str = "old"
            second: str = "old"

        preferences: Preferences = Field(default_factory=Preferences)

    @Account.connect(kind="set", group="preferences", field="second")
    def reject_field(_sender, _event):
        raise ValueError("拒绝修改第二个字段")

    payload = {"preferences": {"first": "new", "second": "new"}}
    direct = Account.build()
    edited = Account.build()
    await direct.activate()
    await edited.activate()

    with pytest.raises(ConfigAggregateError):
        await direct.update(Account.parse_patch(payload))
    assert (direct.preferences.first, direct.preferences.second) == ("new", "old")

    with pytest.raises(ConfigAggregateError):
        await _update_config_entry(edited, payload)
    assert (edited.preferences.first, edited.preferences.second) == ("old", "old")


async def test_add_arguments_preserve_the_actual_input():
    scripts = ConfigCollection.build(GeneralConfig)
    await scripts.activate()
    seen = []

    @scripts.connect(kind="add")
    def receive(_sender, event):
        seen.append(event.add_arguments)

    source = uuid4()
    payload = {"Info": {"Name": "before"}}
    uid = scripts.add(
        "GeneralConfig", payload=payload, source_uid=source, regenerate_uuids=True
    )
    payload["Info"]["Name"] = "after"
    await scripts.commit()

    (args,) = seen
    assert args.uid is None
    assert args.source_uid == source
    assert args.regenerate_uuids
    assert args.payload == {"Info": {"Name": "before"}}
    assert scripts[uid].Info.Name == "before"


async def test_script_copy_and_remove_restore_data_on_rollback(tmp_path, monkeypatch):
    scripts = ConfigCollection.build(GeneralConfig)
    copy_data = partial(script_data.copy_script_data, data_path=tmp_path)
    remove_data = partial(script_data.remove_script_data, data_path=tmp_path)
    scripts.connect(copy_data, kind="add")
    scripts.connect(remove_data, kind="remove")
    await scripts.activate()
    source_uid = scripts.add(GeneralConfig)
    await scripts.commit()
    source = scripts[source_uid]
    old_uid = source.UserData.add(GeneralUserConfig)
    await source.UserData.commit()
    file = tmp_path / str(source_uid) / str(old_uid) / "save.txt"
    file.parent.mkdir(parents=True)
    file.write_text("account data", encoding="utf-8")

    def add_copy():
        return scripts.add(
            GeneralConfig,
            payload=source.model_dump(context={"audience": "persist"}),
            source_uid=source_uid,
            regenerate_uuids=True,
        )

    with pytest.raises(RuntimeError, match="abort"):
        async with config_manager.transaction():
            aborted = add_copy()
            await scripts.commit()
            assert (tmp_path / str(aborted)).is_dir()
            raise RuntimeError("abort")
    assert aborted not in scripts
    assert not (tmp_path / str(aborted)).exists()

    uid = add_copy()
    await scripts.commit()
    (new_user,) = scripts[uid].UserData.keys()
    new_dir = tmp_path / str(uid)
    new_file = new_dir / str(new_user) / "save.txt"
    assert new_user != old_uid
    assert not (new_dir / str(old_uid)).exists()
    assert new_file.read_text(encoding="utf-8") == "account data"

    with pytest.raises(RuntimeError, match="abort"):
        async with config_manager.transaction():
            scripts.remove(uid)
            await scripts.commit()
            assert not new_dir.exists()
            raise RuntimeError("abort")
    assert uid in scripts
    assert new_file.read_text(encoding="utf-8") == "account data"

    rename = Path.rename

    def deny_rename(directory, target):
        if directory == new_dir:
            raise PermissionError("托管文件正被占用")
        return rename(directory, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", deny_rename)
        scripts.remove(uid)
        with pytest.raises(Exception, match="无法清理托管数据目录"):
            await scripts.commit()
    assert uid in scripts
    assert new_file.read_text(encoding="utf-8") == "account data"

    def insufficient_space(*args, **kwargs):
        raise OSError("没有空间完整复制目录")

    with monkeypatch.context() as patch:
        patch.setattr(script_data.shutil, "copytree", insufficient_space)
        scripts.remove(uid)
        await scripts.commit()
    assert uid not in scripts
    assert not new_dir.exists()
    assert list(tmp_path.iterdir()) == [tmp_path / str(source_uid)]


async def test_account_data_removed_only_after_configuration_persists(
    tmp_path, monkeypatch
):
    store = tmp_path / "scripts.yaml"
    scripts = ConfigCollection.build(GeneralConfig, file=store)
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    monkeypatch.setattr(Config, "data_path", tmp_path / "data")
    await scripts.activate()
    try:
        sid = scripts.add(GeneralConfig)
        await scripts.commit()
        users = scripts[sid].UserData
        uid = users.add(GeneralUserConfig)
        await users.commit()
        await Config.flush()
        account_dir = Config.data_path / str(sid) / str(uid)
        account_dir.mkdir(parents=True)
        marker = account_dir / "save.txt"
        marker.write_text("account data", encoding="utf-8")
        assert str(uid) in store.read_text(encoding="utf-8")

        with pytest.raises(RuntimeError, match="abort"):
            async with config_manager.transaction():
                await Config.del_user(str(sid), str(uid))
                assert marker.is_file()
                assert uid not in users
                raise RuntimeError("abort")
        assert uid in users
        assert marker.is_file()

        remove = script_data.force_rmtree

        def remove_after_persist(directory):
            assert str(uid) not in store.read_text(encoding="utf-8")
            remove(directory)

        monkeypatch.setattr(
            "app.core.config.manager._utils_io.force_rmtree", remove_after_persist
        )
        await Config.del_user(str(sid), str(uid))
        assert not account_dir.exists()
    finally:
        config_manager.unregister_root(scripts)


async def test_restart_recovers_only_staged_data_still_referenced_by_config(tmp_path):
    retained, deleted = uuid4(), uuid4()
    scripts_file = tmp_path / "scripts.yaml"
    scripts_file.write_text(
        json.dumps(
            {
                "order": [{"uid": str(retained), "type": "GeneralConfig"}],
                "data": {str(retained): {}},
            }
        ),
        encoding="utf-8",
    )
    staging = tmp_path / ".script-removals"
    for uid in (retained, deleted):
        directory = staging / str(uid)
        directory.mkdir(parents=True)
        (directory / "data.txt").write_text("saved", encoding="utf-8")

    script_data.recover_script_removals(tmp_path, scripts_file)

    assert (tmp_path / str(retained) / "data.txt").read_text(
        encoding="utf-8"
    ) == "saved"
    assert not (tmp_path / str(deleted)).exists()
    assert not staging.exists()


@pytest.mark.parametrize(
    "invalid",
    ["missing_order", "missing_data", "extra_data", "duplicate", "missing_member"],
)
async def test_restart_preserves_staged_files_when_script_index_is_incomplete(
    tmp_path, invalid
):
    uid = str(uuid4())
    member = {"uid": uid, "type": "GeneralConfig"}
    document = {
        "missing_order": {"data": {uid: {}}},
        "missing_data": {"order": [member]},
        "extra_data": {"order": [], "data": {uid: {}}},
        "duplicate": {"order": [member, member], "data": {uid: {}}},
        "missing_member": {"order": [member], "data": {}},
    }[invalid]
    scripts_file = tmp_path / "scripts.yaml"
    scripts_file.write_text(json.dumps(document), encoding="utf-8")
    staged = tmp_path / ".script-removals" / uid / "save.txt"
    staged.parent.mkdir(parents=True)
    staged.write_text("only copy", encoding="utf-8")

    script_data.recover_script_removals(tmp_path, scripts_file)

    assert staged.read_text(encoding="utf-8") == "only copy"
    assert not (tmp_path / uid).exists()
    scripts = ConfigCollection.build(GeneralConfig, file=scripts_file)
    with pytest.raises(ConfigAggregateError):
        async with config_manager.transaction():
            await scripts.activate(fast_init=True)
    await config_manager.flush()
    assert json.loads(scripts_file.read_text(encoding="utf-8")) == document
