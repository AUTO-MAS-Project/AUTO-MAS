from uuid import uuid4

import pytest
import pytest_asyncio

from app.config import ConfigCollection, config_manager
from app.core.config.manager import SCRIPT_DELETION_PREFIX
from app.models.config import GeneralConfig, QueueConfig, QueueItem, ScriptConfigType
from app.utils import io as config_io
from app.utils.common import update_files
from tests.config_support import activate_config


@pytest_asyncio.fixture
async def script_with_data(isolated_app_paths, monkeypatch):
    config = isolated_app_paths
    scripts = await activate_config(
        ConfigCollection[ScriptConfigType].build([GeneralConfig]),
        config.config_path / "scripts.yaml",
    )
    queues = await activate_config(
        ConfigCollection[QueueConfig].build([QueueConfig]),
        config.config_path / "queues.yaml",
    )
    monkeypatch.setattr(config, "ScriptConfig", scripts)
    monkeypatch.setattr(config, "QueueConfig", queues)
    monkeypatch.setattr(config, "_get_script_config_handler", lambda _: None)
    monkeypatch.setitem(config_manager._collections, "ScriptConfig", scripts)
    uid = scripts.add(GeneralConfig, payload={"Info": {"Name": "script"}})
    await scripts.commit()
    queue_uid = queues.add(QueueConfig)
    await queues.commit()
    items = queues[queue_uid].QueueItem
    items.add(QueueItem, payload={"Info": {"ScriptId": str(uid)}})
    await items.commit()
    directory = config.data_path / str(uid)
    account_data = directory / str(uuid4()) / "ConfigFile"
    account_data.mkdir(parents=True)
    (account_data / "held.json").write_text("held", encoding="utf-8")
    (account_data / "other.json").write_text("other", encoding="utf-8")
    return config, uid, items, directory, account_data


@pytest.mark.asyncio
async def test_locked_directory_leaves_script_queue_and_account_files(
    script_with_data, monkeypatch
):
    config, uid, items, directory, account_data = script_with_data
    replace = update_files.replace_path

    def deny_directory_move(source, destination):
        if source == directory:
            raise PermissionError("account config file is open")
        replace(source, destination)

    def delete_only_unlocked_file(_):
        (account_data / "other.json").unlink()

    monkeypatch.setattr(update_files, "replace_path", deny_directory_move)
    monkeypatch.setattr(config_io, "force_rmtree", delete_only_unlocked_file)

    with pytest.raises(OSError):
        await config.del_script(str(uid))

    assert uid in config.ScriptConfig
    assert [item.Info.ScriptId for item in items.values()] == [uid]
    assert (account_data / "held.json").read_text(encoding="utf-8") == "held"
    assert (account_data / "other.json").read_text(encoding="utf-8") == "other"


@pytest.mark.asyncio
async def test_script_deletion_rolls_back_account_files_with_configuration(
    script_with_data,
):
    config, uid, items, _, account_data = script_with_data

    with pytest.raises(RuntimeError, match="abort deletion"):
        async with config_manager.transaction():
            await config.del_script(str(uid))
            raise RuntimeError("abort deletion")

    assert uid in config.ScriptConfig
    assert [item.Info.ScriptId for item in items.values()] == [uid]
    assert (account_data / "other.json").read_text(encoding="utf-8") == "other"


def test_startup_restores_staged_data_when_script_is_still_configured(script_with_data):
    config, uid, _, directory, account_data = script_with_data
    staged = directory.with_name(f"{SCRIPT_DELETION_PREFIX}{uid}")
    update_files.replace_path(directory, staged)

    config._restore_interrupted_script_deletions()

    assert (account_data / "held.json").read_text(encoding="utf-8") == "held"
    assert (account_data / "other.json").read_text(encoding="utf-8") == "other"
    assert not staged.exists()


@pytest.mark.asyncio
async def test_script_deletion_removes_account_files_after_persisting_configuration(
    script_with_data, monkeypatch
):
    config, uid, items, directory, _ = script_with_data
    remove_tree = config_io.force_rmtree

    def cleanup_after_save(path):
        persisted = config_io.read_dict_file(config.config_path / "scripts.yaml")
        assert str(uid) not in persisted["data"]
        remove_tree(path)

    monkeypatch.setattr(config_io, "force_rmtree", cleanup_after_save)

    await config.del_script(str(uid))

    assert uid not in config.ScriptConfig
    assert not items
    assert not directory.exists()
    assert not list(config.data_path.iterdir())
