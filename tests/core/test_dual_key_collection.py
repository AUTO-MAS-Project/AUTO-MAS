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
async def test_persistence_restart_preserves_identity_and_discards_deleted_config(
    tmp_path,
):
    record = record_type()
    path = tmp_path / "records.yml"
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
    await restored.activate()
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
async def test_rejected_task_remove_preserves_member_while_parent_commits():
    from app.config.task_fields import _task_writes

    record = record_type()

    class Owner(ConfigEntry):
        records: DualKeyCollection = collection(
            record, collection_type=DualKeyCollection
        )

    owner = Owner.build()
    await owner.activate()
    rows = owner.records
    first = rows.add(record, payload={"info": {"index": "1", "name": "original"}})
    second = rows.add(record, payload={"info": {"index": "2"}})
    await rows.commit()

    @rows.connect(kind="remove")
    def reject(sender, event):
        raise ValueError("keep member")

    with _task_writes(owner):
        async with config_manager.transaction():
            rows.remove(first)
            with pytest.raises(ConfigAggregateError, match="keep member"):
                await rows.commit()
            rows[second].info.name = "accepted"
            await rows[second].commit()

    assert list(rows.keys()) == [first, second]
    assert rows["1"].info.name == "original"
    assert rows["2"].info.name == "accepted"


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
    with pytest.raises(ConfigAggregateError, match="info.index"):
        async with config_manager.transaction():
            await records[uid].update(
                record.model_validate({"info": {"index": "other"}}),
                check_visibility=False,
            )
    assert await records.to_dict() == initial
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
