"""原生配置与账号租约经过真实通信帧后的行为对照。"""

from collections import deque
from datetime import datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from io import BytesIO
from ipaddress import IPv4Address
from pathlib import Path
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    computed_field,
    field_serializer,
    field_validator,
    model_serializer,
)

from app.config import ConfigCollection, ConfigGroup, collection
from app.execution_session.protocol import encode, read_frame
from app.models.config import ScriptEntry, UserEntry
from app.task.runtime.clients import Accounts
from app.task.runtime.config_wire import pack, unpack
from tests.core.test_execution_session_account_resources import Loopback, make_runner


def transfer(value):
    return read_frame(BytesIO(encode({"type": "rpc", "value": value})))["value"]


class Framed(Loopback):
    async def call(self, method, **data):
        return transfer(await super().call(method, **transfer(data)))


class Unit(Enum):
    SECOND = "s"


class Measure(BaseModel):
    model_config = ConfigDict(serialize_by_alias=True)
    size: int = Field(serialization_alias="bytes")
    unit: Unit = Unit.SECOND

    @computed_field
    @property
    def label(self) -> str:
        return f"{self.size}B"

    @field_serializer("size")
    def dump_size(self, size):
        return f"{size}B"

    @field_validator("size", mode="before")
    @classmethod
    def parse_size(cls, value):
        return int(value.removesuffix("B")) if isinstance(value, str) else value


class Options(ConfigGroup):
    model_config = ConfigDict(serialize_by_alias=True)
    code: int = Field(default=0, serialization_alias="public_code")
    retries: int = Field(default=0, ge=0)
    params: dict[str, Any] = Field(default_factory=dict)
    weights: dict[bool, str] = Field(default_factory=dict)
    matrix: dict[UUID, dict[int, Decimal | str]] = Field(default_factory=dict)
    nested: list[Measure] = Field(default_factory=list)
    when: list[datetime] = Field(default_factory=list)
    wall_time: time | None = None
    source: IPv4Address | None = None
    history: deque[int] = Field(default_factory=deque)
    measures: dict[Unit, Any] = Field(default_factory=dict)
    sizes: list[int] = Field(default_factory=list)

    @field_serializer("sizes")
    def to_csv(self, value):
        return ",".join(map(str, value))

    @field_validator("sizes", mode="before")
    @classmethod
    def from_csv(cls, value):
        return (
            [int(i) for i in value.split(",") if i] if isinstance(value, str) else value
        )

    @computed_field
    @property
    def total(self) -> int:
        return sum(self.history)


class Account(UserEntry):
    options: Options = Field(default_factory=Options)


class Script(ScriptEntry):
    users: ConfigCollection[Account] = collection(Account)


def new_york():
    return datetime(2026, 3, 7, 12, tzinfo=ZoneInfo("America/New_York"))


@pytest.mark.parametrize("through", ["frame", "proxy"])
def test_time_arithmetic(through):
    before = new_york()
    after = transfer(before) if through == "frame" else unpack(transfer(pack(before)))
    assert (after + timedelta(days=1)).utcoffset() == timedelta(hours=-4)
    assert after.tzinfo.key == before.tzinfo.key


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field, initial",
    [
        ("code", 42),
        (
            "params",
            {
                "$mas.frame": "map",
                "path": Path("business"),
                "data": [False, 0, None, "", {}, []],
                **dict.fromkeys(
                    "users plan password token secret credentials device config account".split(),
                    "business",
                ),
            },
        ),
        ("weights", {True: "A", False: "B"}),
        ("matrix", {UUID(int=1): {1: Decimal("1.20"), 2: "1.20"}}),
        ("nested", [Measure(size="23B")]),
        ("when", [new_york()]),
        ("source", IPv4Address("192.0.2.1")),
        ("history", deque([0, 1], maxlen=3)),
        ("measures", {Unit.SECOND: [False, 0, None]}),
        ("sizes", [42, 0]),
        ("wall_time", time(12, 30, tzinfo=new_york().tzinfo)),
    ],
)
async def test_account_reads_and_commits_native_values(field, initial, config_loopback):
    task, entry, script, runner = await make_runner(Script, Account)
    user = script.user_list[0]
    original = entry.users[user.info.user_id]
    setattr(original.options, field, initial)
    await original.commit()
    accounts = Accounts(config_loopback(Framed(runner), runner), Account)
    for turn in range(3):
        async with accounts.open(user) as remote:
            value = getattr(remote.options, field)
            assert value == getattr(original.options, field)
            assert type(value) is type(initial)
            if field == "params":
                assert value == (initial if turn == 0 else {**initial, "turn": turn})
                assert value["data"][0] is False and type(value["data"][1]) is int
                remote.options.params = {**value, "turn": turn + 1}
                await remote.commit()
                assert (
                    original.options.params
                    == remote.options.params
                    == {**initial, "turn": turn + 1}
                )
            elif field == "weights":
                assert all(type(key) is bool for key in value)
            elif field == "matrix":
                assert type(value[UUID(int=1)][1]) is Decimal
            elif field == "when":
                assert (value[0] + timedelta(days=1)).utcoffset() == timedelta(hours=-4)
            elif field == "nested":
                assert value[0].unit is Unit.SECOND and value[0].model_fields_set == {
                    "size"
                }
            elif field == "sizes":
                remote.options.sizes = [10, turn]
                await remote.commit()
                assert original.options.sizes == remote.options.sizes == [10, turn]
            elif field == "history":
                assert value.maxlen == original.options.history.maxlen
            elif field == "wall_time":
                assert value.tzinfo.key == initial.tzinfo.key
            elif field == "code":
                remote.options.code = value + 1
                await remote.commit()
                assert original.options.code == 43 + turn
            assert remote.options.model_dump() == original.options.model_dump()
        assert not original.is_locked
    assert script.task_info is task


@pytest.mark.asyncio
async def test_native_and_framed_account_transactions_match(config_loopback, tmp_path):
    from app.config import ConfigAggregateError, config_manager
    from app.config.core.remote import transaction_bridge
    from app.config.task_fields import _task_writes
    from app.utils.common.io import read_dict_file

    async def exercise(account):
        log = []
        async with config_manager.transaction():
            account.options.params = {"users": {"$mas.frame": False}, "n": 0}
            await account.commit()
            log.append(account.options.params)
        with pytest.raises(RuntimeError, match="rollback"):
            async with config_manager.transaction():
                account.options.params = {"n": None}
                await account.commit()
                log.append(account.options.params)
                raise RuntimeError("rollback")
        log.append(account.options.params)
        with pytest.raises(ConfigAggregateError) as failed:
            account.options.retries = -1
            await account.commit()
        log.append((failed.value.field_path, [type(e) for e in failed.value.errors]))
        assert account.options.retries == 0
        written = set()
        await config_manager.flush(written=written)
        return log, written

    results = []
    for remote in (False, True):
        task, entry, script, runner = await make_runner(Script, Account)
        user = script.user_list[0]
        original = entry.users[user.info.user_id]
        path = tmp_path / f"result-{remote}.yaml"
        config_manager.register_root(entry, path)
        try:
            with _task_writes(entry):
                ticket = await entry.lock_x(cascade=False)
                try:
                    if remote:
                        accounts = Accounts(
                            config_loopback(Framed(runner), runner), Account
                        )
                        # 和实际执行器一样先挂载托管，flush 只报告可见根的落盘结果。
                        from app.config.task_projection import task_snapshot

                        view = runner.config.attach(
                            entry,
                            current=lambda: True,
                            token=ticket.token,
                            projection=task_snapshot(entry, "script"),
                            shared=True,
                        )
                        root = accounts.config.mount(cls=Script, view=view)
                        accounts.script_entry = root
                        async with accounts.open(user) as account:
                            token = transaction_bridge.set(accounts.config)
                            try:
                                log, written = await exercise(account)
                            finally:
                                transaction_bridge.reset(token)
                    else:
                        lock = await original.lock_x(cascade=True)
                        try:
                            log, written = await exercise(original)
                        finally:
                            await original.unlock(lock)
                finally:
                    await entry.unlock(ticket)
            assert path in written and not entry.is_locked and not original.is_locked
            assert log[:3] == [
                {"users": {"$mas.frame": False}, "n": 0},
                {"n": None},
                {"users": {"$mas.frame": False}, "n": 0},
            ]
            results.append(
                (
                    log,
                    read_dict_file(path)["users"]["data"][str(original.uid)]["options"],
                )
            )
            assert task is script.task_info
        finally:
            config_manager.unregister_root(entry)
    assert results[0] == results[1]


@pytest.mark.asyncio
async def test_partial_native_exports_are_read_only(config_loopback):
    from app.execution_session.errors import SessionUnavailable

    class Row(BaseModel):
        name: str = "visible"
        internal: str = "hidden-value"

        @model_serializer(mode="wrap")
        def serialize(self, handler):
            data = handler(self)
            data.pop("internal", None)
            return data

    class Data(ConfigGroup):
        rows: dict[int, Row] = Field(default_factory=lambda: {1: Row()})
        typed: dict[str, str] = Field(
            default_factory=lambda: {"a": "visible", "b": "hidden-value"}
        )
        scalar: str = "hidden-value"

    class Owner(UserEntry):
        options: Data = Field(default_factory=Data)

        @model_serializer(mode="wrap")
        def _serialize(self, handler, info):
            data = super()._serialize(handler, info)
            data["options"]["typed"].pop("b", None)
            data["options"]["scalar"] = "redacted"
            return data

    class Tasks(ScriptEntry):
        users: ConfigCollection[Owner] = collection(Owner)

    task, entry, script, runner = await make_runner(Tasks, Owner)
    user = script.user_list[0]
    original = entry.users[user.info.user_id]
    accounts = Accounts(config_loopback(Framed(runner), runner), Owner)
    async with accounts.open(user) as account:
        assert account.options.typed == {"a": "visible"}
        assert account.options.rows == {1: {"name": "visible"}}
        assert account.options.scalar != "hidden-value"
        assert "hidden-value" not in account.options.model_dump_json()
        for name in ("typed", "rows", "scalar"):
            with pytest.raises(SessionUnavailable):
                setattr(account.options, name, {} if name != "scalar" else "changed")
    assert (
        original.options.typed["b"]
        == original.options.rows[1].internal
        == original.options.scalar
        == "hidden-value"
    )
    assert script.task_info is task


def test_fixed_offset_and_fold_match_pydantic_time_values():
    from pydantic import TypeAdapter

    for native in (
        TypeAdapter(time).validate_python("12:23:00Z"),
        datetime(2026, 11, 1, 1, 30, tzinfo=ZoneInfo("America/New_York"), fold=1),
    ):
        for actual in (transfer(native), unpack(transfer(pack(native)))):
            assert type(actual.tzinfo) is type(native.tzinfo)
            assert actual.fold == native.fold
            assert actual.isoformat() == native.isoformat()


@pytest.mark.asyncio
async def test_authorization_can_shrink_during_one_lease(config_loopback):
    from app.execution_session.errors import SessionUnavailable

    class Data(ConfigGroup):
        first: bool = True
        labels: dict[str, Any] = Field(default_factory=lambda: {"a": 1, "b": 2})
        endpoint: str | None = None
        visible: str = "visible"

    class Owner(UserEntry):
        options: Data = Field(default_factory=Data)

        @model_serializer(mode="wrap")
        def _serialize(self, handler, info):
            data = super()._serialize(handler, info)
            row = data["options"]
            row["labels"].pop("b" if row["first"] else "a", None)
            row["endpoint"] = "masked"
            if not row["first"]:
                row.pop("visible", None)
            return data

    class Tasks(ScriptEntry):
        users: ConfigCollection[Owner] = collection(Owner)

    task, entry, script, runner = await make_runner(Tasks, Owner)
    user = script.user_list[0]
    accounts = Accounts(config_loopback(Framed(runner), runner), Owner)
    async with accounts.open(user) as remote:
        assert (
            remote.options.labels == remote.options.model_dump()["labels"] == {"a": 1}
        )
        assert remote.model_dump(mode="python")["options"]["labels"] == {"a": 1}
        with pytest.raises(SessionUnavailable):
            remote.options.endpoint = "new"
        remote.options.first = False
        await remote.commit()
        assert remote.options.labels == remote.options.model_dump()["labels"] == {}
        assert remote.options.visible is None
        with pytest.raises(SessionUnavailable):
            remote.options.visible = "changed"
    async with accounts.open(user) as remote:
        assert remote.options.labels == {"b": 2}
    assert entry.users[user.info.user_id].options.labels == {"a": 1, "b": 2}
    assert script.task_info is task


@pytest.mark.parametrize(
    "invalid",
    [
        b'{"type":"rpc","v":1,"v":2}',
        b'{"type":"rpc","v":1e10000}',
        b'{"type":"rpc","v":NaN}',
    ],
)
def test_ambiguous_frame_is_rejected(invalid):
    from app.execution_session.errors import SessionUnavailable
    from app.execution_session.protocol import decode

    with pytest.raises(SessionUnavailable):
        decode(invalid)
    with pytest.raises(TypeError):
        unpack(["set", [1, True]])
