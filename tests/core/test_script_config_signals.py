"""托管集合信号与磁盘目录共享配置事务边界。"""

import asyncio
import json
from pathlib import Path
from typing import Annotated
from uuid import uuid4

import pytest
from pydantic import (
    Field,
    ValidationError,
    field_validator,
    model_serializer,
    model_validator,
)

from app.config import (
    ConfigCollection,
    ConfigGroup,
    ExportContext,
    UiVisibility,
    config_manager,
    ui,
    ui_visibility,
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
from app.models.config.game_binding import AccountGameBinding
from app.models.schema import ConfigUpdateOut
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


class ScheduledAccount(UserEntry):
    class Schedule(ConfigGroup):
        start: int = 8
        end: int = 12

        @model_validator(mode="after")
        def check_interval(self):
            if self.start >= self.end:
                raise ValueError("开始时间必须早于结束时间")
            return self

    schedule: Schedule = Field(default_factory=Schedule)


@pytest.mark.parametrize("reverse", [False, True])
async def test_editor_validates_complete_schedule_and_reopens_it(tmp_path, reverse):
    class Account(ScheduledAccount):
        pass

    observed = []

    @Account.connect(kind="set", group="schedule", field="start")
    def record_interval(sender, _event):
        observed.append((sender.schedule.start, sender.schedule.end))

    path = tmp_path / "account.yaml"
    account = Account.build(file=path)
    await account.activate()
    times = {"end": 18, "start": 14} if reverse else {"start": 14, "end": 18}
    await _update_config_entry(account, {"schedule": times})
    assert observed == [(14, 18)]
    await config_manager.flush()
    reopened = Account.build(payload=config_io.read_dict_file(path))
    await reopened.activate(fast_init=reverse)
    assert (reopened.schedule.start, reopened.schedule.end) == (14, 18)
    await _update_config_entry(reopened, {"schedule": {"start": 15}})
    assert (reopened.schedule.start, reopened.schedule.end) == (15, 18)
    with pytest.raises(ValidationError, match="开始时间"):
        await _update_config_entry(reopened, {"schedule": {"end": 13}})
    assert (reopened.schedule.start, reopened.schedule.end) == (15, 18)


class LimitedAccount(UserEntry):
    class Limits(ConfigGroup):
        minimum: int = 8
        maximum: int = 12

        @field_validator("maximum")
        @classmethod
        def enforce_minimum(cls, value, info):
            if value < info.data["minimum"]:
                raise ValueError("最大值不能小于最小值")
            return value

    limits: Limits = Field(default_factory=Limits)


@pytest.mark.parametrize("blocked", [UiVisibility.DISABLE, UiVisibility.HIDE])
async def test_batch_visibility_uses_only_permitted_changes(tmp_path, blocked):
    class Account(UserEntry):
        class Options(ConfigGroup):
            path: str = "old"
            enabled: bool = False
            restricted: bool = False

        options: Options = Field(default_factory=Options)

        @ui_visibility("options.path")
        def path_visibility(self):
            return UiVisibility.SHOW if self.options.enabled else blocked

        @ui_visibility("options.restricted")
        def restricted_visibility(self):
            return UiVisibility.SHOW if self.options.restricted else blocked

    account = Account.build(file=tmp_path / "account.yaml")
    await account.activate()
    # 声明顺序和补丁顺序中，依赖项都排在开关前面。
    await _update_config_entry(account, {"options": {"path": "new", "enabled": True}})
    assert account.options.path == "new"
    assert account.options.enabled

    with pytest.raises(ConfigAggregateError) as caught:
        await _update_config_entry(
            account, {"options": {"path": "lost", "restricted": True}}
        )
    result = ConfigUpdateOut.from_validation_error(caught.value, code=422)
    assert set(result.fieldErrors) == {"options.restricted"}
    assert not account.options.restricted
    assert account.options.path == "new"

    # 回传未变化的只读字段不应阻塞其它编辑。
    await _update_config_entry(
        account, {"options": {"path": "updated", "restricted": False}}
    )
    assert account.options.path == "updated"


async def test_direct_update_rejects_changes_to_hidden_account_binding():
    class Account(UserEntry):
        game: Annotated[AccountGameBinding, ui(visibility=UiVisibility.HIDE)] = Field(
            default_factory=AccountGameBinding
        )

    account = Account.build()
    await account.activate()
    original = account.info.name
    patch = Account.model_validate(
        {"info": {"name": "new"}, "game": {"game_id": str(uuid4())}}
    )
    with pytest.raises(ConfigAggregateError) as caught:
        await account.update(patch)
    result = ConfigUpdateOut.from_validation_error(caught.value, code=422)
    assert set(result.fieldErrors) == {"game.game_id"}
    assert account.info.name == original
    assert account.game.game_id == "-"


async def test_disabled_bound_cannot_validate_a_different_patch(tmp_path):
    class Account(LimitedAccount):
        @ui_visibility("limits.maximum")
        def lock_upper(self):
            return UiVisibility.DISABLE

    path = tmp_path / "account.yaml"
    account = Account.build(file=path)
    await account.activate()
    await _update_config_entry(account, {"limits": {"minimum": 7}})
    await config_manager.flush()
    before = path.read_bytes()
    with pytest.raises((ConfigAggregateError, ValidationError)):
        await _update_config_entry(account, {"limits": {"minimum": 14, "maximum": 18}})
    await config_manager.flush()
    assert (account.limits.minimum, account.limits.maximum) == (7, 12)
    assert path.read_bytes() == before


async def test_recheck_dependent_fields_in_groups_touched_by_signal():
    class Account(LimitedAccount):
        class Options(ConfigGroup):
            enabled: bool = False

        options: Options = Field(default_factory=Options)

    @Account.connect(kind="set", group="options", field="enabled")
    async def raise_minimum(sender, _event):
        sender.limits.minimum = 15
        await sender.commit()

    account = Account.build()
    await account.activate()
    with pytest.raises((ConfigAggregateError, ValidationError), match="最大值"):
        await _update_config_entry(account, {"options": {"enabled": True}})
    assert not account.options.enabled
    assert (account.limits.minimum, account.limits.maximum) == (8, 12)


async def test_omitted_group_keeps_current_bounds_without_submitting_them():
    account = LimitedAccount.build(limits={"minimum": 7})
    await account.activate()
    patch = account.validate_update({"info": {"name": "new"}})
    assert patch.limits.minimum == 7
    assert not patch.limits.model_fields_set
    assert account.limits.model_fields_set == {"minimum"}


async def test_recheck_latest_bounds_after_async_preparation():
    started, resume = asyncio.Event(), asyncio.Event()

    class Account(LimitedAccount):
        async def update(self, other, *, check_visibility=True):
            if "minimum" in other.limits.model_fields_set:
                started.set()
                await resume.wait()
            async with config_manager.transaction():
                await super().update(other, check_visibility=check_visibility)

    account = Account.build()
    await account.activate()
    pending = asyncio.create_task(
        _update_config_entry(account, {"limits": {"minimum": 10}})
    )
    try:
        await asyncio.wait_for(started.wait(), timeout=3)
        await _update_config_entry(account, {"limits": {"maximum": 9}})
    finally:
        resume.set()
    with pytest.raises((ConfigAggregateError, ValidationError), match="最大值"):
        await pending
    assert (account.limits.minimum, account.limits.maximum) == (8, 9)


async def test_partial_edit_revalidates_dependent_field_against_current_values():
    class Account(LimitedAccount):
        pass

    account = Account.build()
    await account.activate()
    await _update_config_entry(account, {"limits": {"minimum": 2, "maximum": 5}})
    await _update_config_entry(account, {"limits": {"maximum": 6}})
    with pytest.raises(ValidationError, match="最大值不能小于最小值"):
        await _update_config_entry(account, {"limits": {"minimum": 7}})
    assert (account.limits.minimum, account.limits.maximum) == (2, 6)


async def test_editor_validates_against_saved_values_across_groups():
    class Account(ScheduledAccount):
        class Limits(ConfigGroup):
            latest: int = 12

        limits: Limits = Field(default_factory=Limits)

        @model_validator(mode="after")
        def enforce_limit(self):
            if self.schedule.end > self.limits.latest:
                raise ValueError("时间超出上限")
            return self

    account = Account.build()
    await account.activate()
    await _update_config_entry(account, {"limits": {"latest": 20}})
    await _update_config_entry(account, {"schedule": {"start": 14, "end": 18}})
    with pytest.raises(ValidationError, match="时间超出上限"):
        await _update_config_entry(account, {"limits": {"latest": 16}})
    assert account.limits.latest == 20
    assert account.schedule.end == 18


async def test_overridden_update_prepares_only_patch_then_commits_together(tmp_path):
    prepared = []

    class Account(ScheduledAccount):
        async def update(self, other, *, check_visibility=True):
            assert not config_manager.in_transaction
            prepared.append(set(other.schedule.model_fields_set))
            async with config_manager.transaction():
                await super().update(other, check_visibility=check_visibility)

    @Account.connect(kind="set", group="schedule", field="end")
    def reject_end(sender, _event):
        if sender.schedule.end == 20:
            raise ValueError("拒绝第二个字段")

    path = tmp_path / "account.yaml"
    account = Account.build(file=path)
    await account.activate()
    await _update_config_entry(account, {"schedule": {"start": 14, "end": 18}})
    await _update_config_entry(account, {"schedule": {"start": 15}})
    assert prepared == [{"start", "end"}, {"start"}]
    await config_manager.flush()
    with pytest.raises(ConfigAggregateError, match="拒绝第二个字段"):
        await _update_config_entry(account, {"schedule": {"start": 19, "end": 20}})
    assert (account.schedule.start, account.schedule.end) == (15, 18)
    await config_manager.flush()
    assert config_io.read_dict_file(path)["schedule"] == {"start": 15, "end": 18}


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

    # 调用方捕获编辑错误后继续使用外层事务，也不能发布半笔修改。
    async with config_manager.transaction():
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


class LegacyPayloadScript(ScriptEntry):
    """模拟 MaaEnd 在磁盘上保留 UserData、运行时使用 users 的兼容约定。"""

    @model_serializer(mode="wrap")
    def _serialize(self, handler, info):
        document = super()._serialize(handler, info)
        if (
            info.mode == "json"
            and ExportContext.from_dump(info.context).audience == "persist"
        ):
            document["UserData"] = document.pop("users")
        return document

    async def _activate_from_payload(self, payload, *, regenerate_uuids=False):
        if "UserData" in payload:
            payload = payload.copy()
            payload["users"] = payload.pop("UserData")
        await super()._activate_from_payload(payload, regenerate_uuids=regenerate_uuids)


@pytest.mark.parametrize("directory", ["missing", "empty", "populated"])
async def test_copy_script_with_legacy_user_data(tmp_path, monkeypatch, directory):
    monkeypatch.setattr(Config, "data_path", tmp_path)
    scripts = ScriptConfigCollection.build(LegacyPayloadScript)
    await scripts.activate()
    source_uid = scripts.add(LegacyPayloadScript)
    await scripts.commit()
    source = scripts[source_uid]
    old_users = [source.users.add(UserEntry) for _ in range(2)]
    await source.users.commit()
    root = tmp_path / str(source_uid)
    if directory != "missing":
        root.mkdir()
    if directory == "populated":
        (root / "shared.txt").write_bytes(b"shared")
        for index, uid in enumerate(old_users):
            account = root / str(uid)
            account.mkdir()
            (account / "save.txt").write_bytes(bytes([index]))

    payload = source.model_dump(context={"audience": "persist"})
    assert "UserData" in payload and "users" not in payload
    copied_uid = scripts.add(
        LegacyPayloadScript,
        payload=payload,
        source_uid=source_uid,
        regenerate_uuids=True,
    )
    await scripts.commit()
    target = tmp_path / str(copied_uid)
    new_users = list(scripts[copied_uid].users.keys())
    assert len(new_users) == 2 and set(new_users).isdisjoint(old_users)
    if directory == "missing":
        assert not target.exists()
    elif directory == "empty":
        assert not list(target.iterdir())
    else:
        assert (target / "shared.txt").read_bytes() == b"shared"
        for index, uid in enumerate(new_users):
            assert (target / str(uid) / "save.txt").read_bytes() == bytes([index])
            assert not (target / str(old_users[index])).exists()


@pytest.mark.parametrize("ambiguous", [False, True])
async def test_copy_rejects_invalid_user_collection(tmp_path, monkeypatch, ambiguous):
    monkeypatch.setattr(Config, "data_path", tmp_path)
    scripts = ScriptConfigCollection.build(LegacyPayloadScript)
    await scripts.activate()
    source_uid = scripts.add(LegacyPayloadScript)
    await scripts.commit()
    root = tmp_path / str(source_uid)
    root.mkdir()
    payload = scripts[source_uid].model_dump(context={"audience": "persist"})
    if ambiguous:
        payload["users"] = payload["UserData"].copy()
    else:
        del payload["UserData"]["order"]
    uid = scripts.add(
        LegacyPayloadScript,
        payload=payload,
        source_uid=source_uid,
        regenerate_uuids=True,
    )
    with pytest.raises(
        ConfigAggregateError, match="同时包含" if ambiguous else "order"
    ):
        await scripts.commit()
    assert uid not in scripts
    assert list(tmp_path.iterdir()) == [root]


@pytest.mark.parametrize(
    "entry_type", [GeneralConfig, ScriptEntry, LegacyPayloadScript]
)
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


async def test_failed_restore_only_blocks_affected_script_until_restart(
    tmp_path, monkeypatch
):
    from app.api.scripts.backup import (
        ensure_config_backup_api,
        list_config_backups_api,
    )
    from app.api.scripts.users import UserConfigDirIn, get_user_config_dir
    from app.models.schema import ConfigBackupEnsureIn
    from app.task.general.tools.restore_service import RESTORE_POOLS

    blocked, healthy, account = uuid4(), uuid4(), uuid4()
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    data_path = app_dir / "data"
    native_config = tmp_path / "external.ini"
    native_config.write_text("original native config", encoding="utf-8")
    store = tmp_path / "scripts.yaml"
    store.write_text(
        json.dumps(
            {
                "order": [
                    {"uid": str(uid), "type": "GeneralConfig"}
                    for uid in (blocked, healthy)
                ],
                "data": {
                    str(blocked): {
                        "Script": {"ConfigPath": str(native_config)},
                        "UserData": {
                            "order": [
                                {"uid": str(account), "type": "GeneralUserConfig"}
                            ],
                            "data": {str(account): {}},
                        },
                    },
                    str(healthy): {},
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(app_dir)
    monkeypatch.setattr(Config, "data_path", data_path)
    monkeypatch.setattr(Config, "_restore_pool_resolver", lambda _: RESTORE_POOLS)
    monkeypatch.setattr(Config, "startup_notices", [])
    staging = data_path / ".script-removals"
    for uid in (blocked, healthy):
        directory = staging / str(uid)
        directory.mkdir(parents=True)
        (directory / "save.txt").write_text("saved", encoding="utf-8")

    rename = Path.rename

    def deny_one(directory, target):
        if directory == staging / str(blocked):
            raise PermissionError("占用中")
        return rename(directory, target)

    scripts = ScriptConfigCollection.build(GeneralConfig, file=store)
    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", deny_one)
        async with config_manager.transaction():
            await scripts.activate(fast_init=True)

    assert (data_path / str(healthy) / "save.txt").is_file()
    assert not scripts[healthy].is_locked
    assert scripts[blocked].is_locked
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    monkeypatch.setitem(Config._script_config_handlers, GeneralConfig, None)
    assert account in scripts[blocked].UserData
    request = UserConfigDirIn(scriptId=str(blocked), userId=str(account))
    result = await get_user_config_dir(request)
    assert result.status == "error"
    assert "尚未恢复" in result.message
    assert result.path == ""
    assert str(blocked) in Config.startup_notices[-1]["lines"]
    backup = ConfigBackupEnsureIn(
        scriptId=str(blocked), userId=str(account), target="native"
    )
    result_list = await list_config_backups_api(str(blocked), "native", str(account))
    assert result_list.status == "success"
    assert not result_list.data
    result_backup = await ensure_config_backup_api(backup)
    assert not (data_path / str(blocked)).exists()
    assert result_backup.status == "error"
    assert "尚未恢复" in result_backup.message
    assert not result_backup.created
    assert (staging / str(blocked) / "save.txt").is_file()

    await config_manager.flush()
    config_manager.unregister_root(scripts)
    restarted = ScriptConfigCollection.build(GeneralConfig, file=store)
    await restarted.activate()
    assert not restarted[blocked].is_locked
    monkeypatch.setattr(Config, "ScriptConfig", restarted)
    result = await get_user_config_dir(request)
    assert result.status == "success"
    assert Path(result.path) == data_path / str(blocked) / str(account)
    assert (data_path / str(blocked) / "save.txt").read_text(
        encoding="utf-8"
    ) == "saved"
    assert not staging.exists()
    result_backup = await ensure_config_backup_api(backup)
    assert result_backup.status == "success"
    assert result_backup.created
    assert any(
        path.read_text(encoding="utf-8") == "original native config"
        for path in (data_path / str(blocked) / "GeneralBackups").rglob("external.ini")
    )


@pytest.mark.parametrize("failure", ["flush", "cleanup", None])
async def test_delete_reports_pending_data_and_retries_from_persisted_state(
    isolated_app_paths, monkeypatch, failure
):
    from app.api.scripts.management import delete_script
    from app.models.config import QueueConfig
    from app.models.schema import ScriptDeleteIn

    store = Config.config_path / "scripts.yaml"
    scripts = ScriptConfigCollection.build(GeneralConfig, file=store)
    queues = ConfigCollection.build(QueueConfig)
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    monkeypatch.setattr(Config, "QueueConfig", queues)
    await scripts.activate()
    await queues.activate()
    uid = scripts.add(GeneralConfig)
    await scripts.commit()
    await config_manager.flush()
    directory = Config.data_path / str(uid)
    directory.mkdir()
    (directory / "save.txt").write_text("original", encoding="utf-8")
    staged = Config.data_path / ".script-removals" / str(uid)

    write_file = config_io.write_file

    def deny_save(path, payload):
        if path == store:
            raise PermissionError("无法保存")
        write_file(path, payload)

    with monkeypatch.context() as patch:
        if failure == "flush":
            patch.setattr(config_io, "write_file", deny_save)
        elif failure == "cleanup":
            patch.setattr(script_models, "force_rmtree", lambda path: None)
        result = await delete_script(ScriptDeleteIn(scriptId=str(uid)))
        if failure is None:
            assert result.status == "success"
            assert not staged.exists()
        else:
            assert result.status == "error"
            assert "删除尚未完成" in result.message
            assert (staged / "save.txt").is_file()
        config_manager.unregister_root(scripts)

    restarted = ScriptConfigCollection.build(GeneralConfig, file=store)
    await restarted.activate()
    if failure == "flush":
        assert uid in restarted
        assert (directory / "save.txt").read_text(encoding="utf-8") == "original"
    else:
        assert uid not in restarted
        assert not directory.exists()
    assert not staged.exists()
