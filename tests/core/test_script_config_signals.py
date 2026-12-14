"""托管集合信号与磁盘目录共享配置事务边界。"""

import json
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import Field

from app.config import (
    ConfigCollection,
    ConfigGroup,
    config_manager,
)
from app.config.errors import ConfigAggregateError
from app.core import Config
from app.core.config.manager import _update_config_entry
from app.models.config import (
    GeneralConfig,
    GeneralUserConfig,
    ScriptConfigCollection,
    ScriptEntry,
    UserConfigMode,
    UserEntry,
)
from app.models.config import script as script_models
from app.utils import io as config_io

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize(
    "script_type,user_type",
    [(ScriptEntry, UserEntry), (GeneralConfig, GeneralUserConfig)],
)
async def test_account_webhooks_roundtrip_current_and_legacy_collections(
    monkeypatch, tmp_path, script_type, user_type
):
    from app.models.script_access import script_users

    path = tmp_path / "scripts.yaml"
    scripts = ConfigCollection.build([script_type], file=path)
    await scripts.activate()
    script_uid = scripts.add(script_type)
    await scripts.commit()
    users = script_users(scripts[script_uid])
    user_uid = users.add(user_type)
    await users.commit()
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    ids = (str(script_uid), str(user_uid))
    hook_uid, _ = await Config.add_webhook(*ids)
    await Config.update_webhook(*ids, str(hook_uid), {"Info": {"Name": "账号通知"}})
    index, values = await Config.get_webhook(*ids, str(hook_uid))
    assert index[0]["uid"] == str(hook_uid)
    assert values[str(hook_uid)]["Info"]["Name"] == "账号通知"
    await config_manager.flush()
    saved = config_io.read_dict_file(path)["data"][str(script_uid)]
    user_data = saved["users" if script_type is ScriptEntry else "UserData"]["data"][
        str(user_uid)
    ]
    collection_name = (
        "custom_webhooks" if user_type is UserEntry else "Notify_CustomWebhooks"
    )
    assert (
        user_data[collection_name]["data"][str(hook_uid)]["Info"]["Name"] == "账号通知"
    )
    await Config.del_webhook(*ids, str(hook_uid))
    assert await Config.get_webhook(*ids, None) == ([], {})


async def test_account_mode_roundtrips_existing_values():
    for mode in UserConfigMode:
        info = UserEntry.Info.model_validate({"mode": mode.value})
        assert info.mode is mode
        assert info.model_dump(mode="json")["mode"] == mode.value
    for legacy_value, mode in (
        ("脚本", "shared"),
        ("用户", "independent"),
        ("直控", "native"),
    ):
        assert (
            UserEntry.Info.model_validate({"mode": legacy_value}).model_dump(
                mode="json"
            )["mode"]
            == mode
        )


async def test_user_update_rollback_is_owned_by_the_editing_entry_point():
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
        await direct.update(Account.model_validate(payload))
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


@pytest.mark.parametrize("entry_type", [GeneralConfig, ScriptEntry])
async def test_script_copy_and_remove_restore_data_on_rollback(
    tmp_path, monkeypatch, entry_type
):
    monkeypatch.setattr(Config, "data_path", tmp_path)
    scripts = ScriptConfigCollection.build(entry_type)
    await scripts.activate()
    source_uid = scripts.add(entry_type)
    await scripts.commit()
    source = scripts[source_uid]
    users = source.users if isinstance(source, ScriptEntry) else source.UserData
    old_uid = users.add(
        UserEntry if isinstance(source, ScriptEntry) else GeneralUserConfig
    )
    await users.commit()
    file = tmp_path / str(source_uid) / str(old_uid) / "save.txt"
    file.parent.mkdir(parents=True)
    file.write_text("account data", encoding="utf-8")

    def add_copy():
        return scripts.add(
            entry_type,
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
    copied = scripts[uid]
    (new_user,) = (
        copied.users if isinstance(copied, ScriptEntry) else copied.UserData
    ).keys()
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
        patch.setattr(script_models.shutil, "copytree", insufficient_space)
        scripts.remove(uid)
        await scripts.commit()
    assert uid not in scripts
    assert not new_dir.exists()
    assert list(tmp_path.iterdir()) == [tmp_path / str(source_uid)]


@pytest.mark.parametrize("entry_type", [GeneralConfig, ScriptEntry])
async def test_account_data_removed_only_after_configuration_persists(
    tmp_path, monkeypatch, entry_type
):
    store = tmp_path / "scripts.yaml"
    scripts = ScriptConfigCollection.build(entry_type, file=store)
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    monkeypatch.setattr(Config, "data_path", tmp_path / "data")
    await scripts.activate()
    try:
        sid = scripts.add(entry_type)
        await scripts.commit()
        script = scripts[sid]
        users = script.users if isinstance(script, ScriptEntry) else script.UserData
        uid = users.add(
            UserEntry if isinstance(script, ScriptEntry) else GeneralUserConfig
        )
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

        remove = script_models.force_rmtree

        def remove_after_persist(directory):
            assert str(uid) not in store.read_text(encoding="utf-8")
            remove(directory)

        monkeypatch.setattr(script_models, "force_rmtree", remove_after_persist)
        users.remove(uid)
        await users.commit()
        assert not account_dir.exists()
    finally:
        config_manager.unregister_root(scripts)


async def test_restart_recovers_only_staged_data_still_referenced_by_config(
    tmp_path, monkeypatch
):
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

    monkeypatch.setattr(Config, "data_path", tmp_path)
    scripts = ScriptConfigCollection.build(GeneralConfig, file=scripts_file)
    await scripts.activate()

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
    tmp_path, monkeypatch, invalid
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

    monkeypatch.setattr(Config, "data_path", tmp_path)
    scripts = ScriptConfigCollection.build(GeneralConfig, file=scripts_file)
    with pytest.raises(ConfigAggregateError):
        async with config_manager.transaction():
            await scripts.activate(fast_init=True)
    await config_manager.flush()
    assert staged.read_text(encoding="utf-8") == "only copy"
    assert not (tmp_path / uid).exists()
    assert json.loads(scripts_file.read_text(encoding="utf-8")) == document
