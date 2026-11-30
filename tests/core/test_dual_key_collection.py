"""双主键公共契约：身份、落盘、默认值、类型演进、回滚、取消及并发各守一类故障。"""

import asyncio
from uuid import uuid4

import pytest
import yaml
from pydantic import Field, ValidationError, field_validator

from app.config import (
    ConfigAggregateError,
    ConfigCollection,
    ConfigEntry,
    ConfigGroup,
    DeletedNodeError,
    DualKeyCollection,
    DualKeyEntry,
    collection,
    config_manager,
)
from app.utils import io


class Leaf(ConfigEntry):
    class Info(ConfigGroup):
        value: int = 0

    info: Info = Field(default_factory=Info)


def record_type(default="default", *, change_index=False):
    class Record(DualKeyEntry):
        class Info(DualKeyEntry.Info):
            name: str = default
            options: list[str] = Field(default_factory=lambda: [default])

            @field_validator("index")
            @classmethod
            def normalize_index(cls, value):
                return value + "-changed" if change_index else value

        info: Info = Field(default_factory=Info)  # pyright: ignore[reportIncompatibleVariableOverride]
        children: ConfigCollection = collection(Leaf)

    return Record


@pytest.mark.asyncio
async def test_identity_visibility_defaults_and_nested_declaration():
    record = record_type()

    class Root(ConfigEntry):
        records: DualKeyCollection = collection(
            record, collection_type=DualKeyCollection
        )

    root = Root.build()
    await root.activate()
    records = root.records
    first = records.add(
        record, payload={"info": {"index": "one", "name": "old", "options": ["old"]}}
    )
    second = records.add(record, payload={"info": {"index": "two"}})
    with pytest.raises(ValueError, match="唯一"):
        records.add(record, payload={"info": {"index": "one"}})
    await records.commit()
    with pytest.raises(AttributeError, match="初始化"):
        records[first].info.index = "changed"
    child_uid = records[first].children.add(Leaf, payload={"info": {"value": 42}})
    await records[first].children.commit()
    records.remove("one")
    await records.commit()
    assert list(records.keys()) == [second]
    assert len(records) == 1 and records.get(first) is None and "one" not in records
    with pytest.raises(DeletedNodeError):
        records[first]
    api = root.model_dump(mode="json", context={"audience": "api"})
    assert str(first) not in api["records"]["data"]
    tombstone = (await records.to_dict())["data"][str(first)]
    assert tombstone == {"info": {"index": "one", "tombstone": True}}
    third = records.add(record, payload={"info": {"index": "three"}})
    await records.commit()
    assert [item["uid"] for item in (await records.to_dict())["order"]] == [
        str(second),
        str(third),
        str(first),
    ]
    records.set_order([third, second])
    await records.commit()
    assert list(records.keys()) == [third, second]
    for invalid_order in ([third, third], [third], [third, second, first]):
        with pytest.raises(ValueError):
            records.set_order(invalid_order)
    revived = records.add(record, payload={"info": {"index": "one", "name": "new"}})
    assert revived == first
    await records.commit()
    assert records["one"].info.name == "new"
    assert records[first].info.options == ["default"]
    assert child_uid not in records[first].children
    assert len(records[first].children) == 0
    records.remove(first)
    records.add(record, payload={"info": {"index": "one"}})
    await records.commit()
    assert records[first].info.name == "default"


@pytest.mark.asyncio
@pytest.mark.parametrize("extension", ["yaml", "yml"])
async def test_persistence_restart_preserves_identity_and_discards_deleted_config(
    tmp_path, extension
):
    record = record_type()
    path = tmp_path / f"records.{extension}"
    records = DualKeyCollection.build([record], file=path)
    await records.activate()
    uid = records.add(
        record,
        payload={"info": {"index": "7", "name": "private", "options": ["private"]}},
    )
    await records.commit()
    records.remove(uid)
    await records.commit()
    await config_manager.flush()
    saved = io.read_dict_file(path)
    assert saved["data"][str(uid)] == {"info": {"index": "7", "tombstone": True}}
    assert "private" not in path.read_text(encoding="utf-8")
    config_manager.unregister_root(records)
    restored = DualKeyCollection.build([record], file=path)
    await restored.activate(fast_init=extension == "yml")
    assert len(restored) == 0
    restored.set_order([])
    await restored.commit()
    assert (await restored.to_dict())["data"] == saved["data"]
    assert restored.add(record, payload={"info": {"index": "7"}}) == uid
    await restored.commit()
    await config_manager.flush()
    assert restored[uid].info.name == "default"
    assert io.read_dict_file(path)["data"][str(uid)]["info"]["tombstone"] is False
    restored.remove(uid)
    await restored.commit()
    await config_manager.flush()
    config_manager.unregister_root(restored)
    again = DualKeyCollection.build([record], file=path)
    await again.activate(fast_init=True)
    assert again.add(record, payload={"info": {"index": "7"}}) == uid
    await again.commit()
    assert list(again.keys()) == [uid]


@pytest.mark.asyncio
async def test_sort_reload_replace_and_remove_type_include_tombstones():
    old_type = record_type("old")
    records = DualKeyCollection.build([old_type])
    await records.activate()
    active = records.add(
        old_type, payload={"info": {"index": "active", "name": "kept"}}
    )
    dead = records.add(
        old_type, payload={"info": {"index": "dead", "name": "discarded"}}
    )
    await records.commit()
    records.remove(dead)
    await records.commit()
    records.set_order([active])
    await records.commit()
    assert [item["uid"] for item in (await records.to_dict())["order"]] == [
        str(active),
        str(dead),
    ]
    new_type = record_type("new")
    initialized = []

    def observe(sender, event):
        initialized.append(event.value)

    new_type.connect(observe, phase="init", group="info", field="name")
    try:
        records.reload_type(new_type)
        await records.commit()
    finally:
        new_type.disconnect(observe, phase="init", group="info", field="name")
    assert initialized == ["kept", "new"]
    assert type(records[active]) is new_type
    assert records[active].info.name == "kept"
    assert (await records.to_dict())["data"][str(dead)] == {
        "info": {"index": "dead", "tombstone": True}
    }
    assert records.add(new_type, payload={"info": {"index": "dead"}}) == dead
    await records.commit()
    assert records[dead].info.name == "new"
    records.remove(dead)
    await records.commit()

    class Other(DualKeyEntry):
        pass

    records.add_type(Other)
    await records.commit()
    records.replace_type(
        dead, Other, payload={"info": {"index": "dead", "name": "ignored"}}
    )
    await records.commit()
    assert records.get(dead) is None
    records.remove_type(Other)
    await records.commit()
    assert str(dead) not in (await records.to_dict())["data"]


@pytest.mark.asyncio
async def test_rollback_and_rejected_revival_keep_previous_document():
    record = record_type()
    records = DualKeyCollection.build([record])
    await records.activate()
    uid = records.add(record, payload={"info": {"index": "x"}})
    await records.commit()
    original = await records.to_dict()
    with pytest.raises(RuntimeError, match="rollback"):
        async with config_manager.transaction():
            records.remove(uid)
            await records.commit()
            raise RuntimeError("rollback")
    assert await records.to_dict() == original
    records.remove(uid)
    await records.commit()
    tombstone = await records.to_dict()

    async def refuse(sender, event):
        if event.value == "reject":
            raise RuntimeError("reject")

    record.connect(refuse, phase="init", group="info", field="name")
    try:
        records.add(record, payload={"info": {"index": "x", "name": "reject"}})
        with pytest.raises(ConfigAggregateError):
            await records.commit()
    finally:
        record.disconnect(refuse, phase="init", group="info", field="name")
    assert await records.to_dict() == tombstone
    assert records.get(uid) is None


@pytest.mark.asyncio
async def test_cancelled_transaction_restores_member_and_order():
    record = record_type()
    records = DualKeyCollection.build([record])
    await records.activate()
    uid = records.add(record, payload={"info": {"index": "x"}})
    await records.commit()
    ready = asyncio.Event()

    async def remove():
        async with config_manager.transaction():
            records.remove(uid)
            await records.commit()
            ready.set()
            await asyncio.Future()

    task = asyncio.create_task(remove())
    await asyncio.wait_for(ready.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert list(records.keys()) == [uid]


@pytest.mark.asyncio
async def test_concurrent_add_cannot_claim_one_index_twice():
    record = record_type()
    records = DualKeyCollection.build([record])
    await records.activate()
    ready = asyncio.Event()
    staged = 0

    async def add():
        nonlocal staged
        uid = records.add(record, payload={"info": {"index": "same"}})
        staged += 1
        if staged == 2:
            ready.set()
        await asyncio.wait_for(ready.wait(), 5)
        await records.commit()
        return uid

    results = await asyncio.gather(add(), add(), return_exceptions=True)
    assert sum(isinstance(result, ConfigAggregateError) for result in results) == 1
    assert len(records) == 1


@pytest.mark.asyncio
async def test_invalid_identity_and_locks_fail_without_changing_document():
    record = record_type()
    records = DualKeyCollection.build([record])
    await records.activate()
    uid = records.add(record, payload={"info": {"index": "x"}})
    await records.commit()
    initial = await records.to_dict()
    ticket = await records[uid].lock_s()
    try:
        with pytest.raises(ValueError, match="锁定"):
            records.remove(uid)
    finally:
        await records[uid].unlock(ticket)

    async def reject_remove(sender, removed_uid, entry):
        raise ValueError("blocked")

    records.register_remove_guard(reject_remove)
    try:
        records.remove(uid)
        with pytest.raises(ConfigAggregateError, match="blocked"):
            await records.commit()
    finally:
        records.unregister_remove_guard(reject_remove)
    assert await records.to_dict() == initial
    records.remove(uid)
    await records.commit()
    with pytest.raises(ValueError, match="UUID"):
        records.add(record, uid=uuid4(), payload={"info": {"index": "x"}})
    with pytest.raises(ValueError, match="index"):
        records.add(record, uid=uid, payload={"info": {"index": "other"}})
    with pytest.raises(ValidationError):
        records.add(record, payload={"info": {"index": 123}})
    assert (await records.to_dict())["order"] == initial["order"]


@pytest.mark.asyncio
async def test_persisted_duplicate_index_is_rejected(tmp_path):
    record = record_type()
    first, second = uuid4(), uuid4()
    path = tmp_path / "invalid.yaml"
    payload = {
        "order": [{"uid": str(uid), "type": "Record"} for uid in (first, second)],
        "data": {
            str(uid): {"info": {"index": "same", "tombstone": True}}
            for uid in (first, second)
        },
    }
    path.write_text(yaml.safe_dump(payload), encoding="utf-8")
    before = path.read_bytes()
    records = DualKeyCollection.build([record], file=path)
    with pytest.raises(ConfigAggregateError):
        await records.activate()
    assert path.read_bytes() == before


@pytest.mark.asyncio
async def test_type_validator_cannot_move_existing_identity():
    record = record_type()
    records = DualKeyCollection.build([record])
    await records.activate()
    uid = records.add(record, payload={"info": {"index": "stable"}})
    await records.commit()
    initial = await records.to_dict()
    records.reload_type(record_type(change_index=True))
    with pytest.raises(ConfigAggregateError, match="类型变更"):
        await records.commit()
    assert await records.to_dict() == initial
    assert type(records[uid]) is record


@pytest.mark.asyncio
async def test_windows_device_uses_the_same_persistent_identity_contract():
    from win_process_adapter.control import WinProcessControl
    from win_process_adapter.schema import WinProcessGame

    games = ConfigCollection.build([WinProcessGame])
    await games.activate()
    game_uid = games.add(WinProcessGame)
    await games.commit()
    game = games[game_uid]
    control = WinProcessControl(config=game)
    await control.ensure_devices()
    uid = game.devices["client"].uid
    game.devices[uid].info.name = "old device"
    await game.devices[uid].commit()
    game.devices.remove(uid)
    await game.devices.commit()
    assert (await game.devices.to_dict())["data"][str(uid)] == {
        "info": {"index": "client", "tombstone": True}
    }
    await control.ensure_devices()
    assert game.devices["client"].uid == uid
    assert game.devices[uid].info.name == game.info.name


@pytest.mark.asyncio
async def test_manual_emulator_creation_accepts_opaque_existing_indices():
    from general_emulator_adapter.config import GeneralDevice, GeneralGame
    from general_emulator_adapter.control import Control

    games = ConfigCollection.build([GeneralGame])
    await games.activate()
    game_uid = games.add(GeneralGame)
    await games.commit()
    game = games[game_uid]
    game.devices.add(GeneralDevice, payload={"info": {"index": "serial-alpha"}})
    await game.devices.commit()
    control = Control(config=game)
    uid = await control.create_instance("created")
    assert game.devices[uid].info.index == "0"
    game.devices.remove(uid)
    await game.devices.commit()
    assert await control.create_instance("replacement") == uid
    assert game.devices[uid].info.name == "replacement"
