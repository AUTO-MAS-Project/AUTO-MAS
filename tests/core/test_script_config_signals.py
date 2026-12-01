"""托管集合信号与磁盘目录共享配置事务边界。"""

from functools import partial
from uuid import uuid4

import pytest

from app.config import ConfigCollection, config_manager
from app.core.config import script_data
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

    def leave_directory(directory):
        if directory == new_dir:
            new_file.unlink()
        else:
            real_remove(directory)

    real_remove = script_data.force_rmtree
    with monkeypatch.context() as patch:
        patch.setattr(script_data, "force_rmtree", leave_directory)
        scripts.remove(uid)
        with pytest.raises(Exception, match="无法清理托管数据目录"):
            await scripts.commit()
    assert uid in scripts
    assert new_file.read_text(encoding="utf-8") == "account data"

    scripts.remove(uid)
    await scripts.commit()
    assert uid not in scripts
    assert not new_dir.exists()
    assert list(tmp_path.iterdir()) == [tmp_path / str(source_uid)]
