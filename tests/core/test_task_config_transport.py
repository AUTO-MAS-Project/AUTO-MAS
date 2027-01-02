"""原生配置与账号租约经过真实通信帧后的行为对照。"""

from collections import deque
from datetime import datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from io import BytesIO
from ipaddress import IPv4Address
from pathlib import Path
from typing import Any, ClassVar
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
                        view = runner.config.attach(
                            entry,
                            current=lambda: True,
                            token=ticket.token,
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
async def test_reads_and_writes_are_independent_of_export(config_loopback):
    class Interval(BaseModel):
        start: int
        end: int

        @model_serializer(mode="wrap")
        def display(self, handler):
            return {"bounds": [self.start, self.end]}

    class Settings(ConfigGroup):
        interval: Interval = Field(default_factory=lambda: Interval(start=2, end=7))

    class Owner(UserEntry):
        options: Settings = Field(default_factory=Settings)
        exports: ClassVar[int] = 0

        @model_serializer(mode="wrap")
        def _serialize(self, handler, info):
            type(self).exports += 1
            return super()._serialize(handler, info)

    class Tasks(ScriptEntry):
        users: ConfigCollection[Owner] = collection(Owner)

    task, entry, script, runner = await make_runner(Tasks, Owner)
    user = script.user_list[0]
    original = entry.users[user.info.user_id]
    accounts = Accounts(config_loopback(Framed(runner), runner), Owner)
    before = Owner.exports
    async with accounts.open(user) as remote:
        assert remote.options.interval == original.options.interval
        remote.options.interval = Interval(start=4, end=10)
        await remote.commit()
        assert (
            remote.options.interval
            == original.options.interval
            == Interval(start=4, end=10)
        )
        assert Owner.exports == before
        assert remote.options.model_dump() == original.options.model_dump()
    assert task is script.task_info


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

    class Left:
        class Choice(Enum):
            A = "same"

    class Right:
        class Choice(Enum):
            A = "same"

    with pytest.raises(SessionUnavailable):
        decode(invalid)
    with pytest.raises(TypeError):
        unpack(["set", [1, True]])
    with pytest.raises(TypeError):
        unpack(["dict", [[1, 0], [1, 1]]])
    with pytest.raises(TypeError):
        unpack(pack(Right.Choice.A), Left.Choice)


@pytest.mark.asyncio
async def test_constructed_nested_model_roundtrip_matches_native(config_loopback):
    class Timing(BaseModel):
        label: str = Field(default="", min_length=1)
        ms: int = 0

    class Settings(ConfigGroup):
        timing: Timing = Field(default_factory=lambda: Timing(ms=3))

    class Owner(UserEntry):
        options: Settings = Field(default_factory=Settings)

    class Tasks(ScriptEntry):
        users: ConfigCollection[Owner] = collection(Owner)

    task, entry, script, runner = await make_runner(Tasks, Owner)
    user = script.user_list[0]
    original = entry.users[user.info.user_id]
    original.options.timing = Timing(ms=3)
    await original.commit()

    accounts = Accounts(config_loopback(Framed(runner), runner), Owner)
    async with accounts.open(user) as remote:
        read_back = remote.options.timing
        assert read_back == original.options.timing
        assert read_back.model_fields_set == {"ms"}
        remote.options.timing = read_back
        await remote.commit()
        remote.options.timing = Timing(ms=9)
        await remote.commit()
        assert original.options.timing == remote.options.timing == Timing(ms=9)
    assert task is script.task_info


@pytest.mark.asyncio
async def test_protected_fields_physically_isolated_even_with_custom_serializer(
    config_loopback,
):
    from typing import Annotated

    from pydantic import RootModel

    from app.config import ui
    from app.config.task_roles import TaskField

    class SecretToken(RootModel[Annotated[str, ui(secret=True)]]):
        root: Annotated[str, ui(secret=True)] = ""

    class Settings(ConfigGroup):
        name: str = "visible"
        hidden: Annotated[str, TaskField.HOST] = "safe-default"
        hidden_items: Annotated[list[str], TaskField.HOST] = Field(default_factory=list)
        token: SecretToken = Field(
            default_factory=lambda: SecretToken(root="top-secret")
        )

        @model_serializer(mode="wrap")
        def dump_ignoring_exclude(self, handler):
            # 刻意忽略 exclude，直接读取模型属性和宿主私有通知组。
            entry = self.__dict__.get("_entry")
            notify_key = entry.notify.server_chan_key if entry is not None else ""
            return {
                "name": self.name,
                "hidden": self.hidden,
                "hidden_items": list(self.hidden_items),
                "token": self.token,
                "notify_key": notify_key,
            }

    class Owner(UserEntry):
        options: Settings = Field(default_factory=Settings)

    class Tasks(ScriptEntry):
        users: ConfigCollection[Owner] = collection(Owner)

    task, entry, script, runner = await make_runner(Tasks, Owner)
    user = script.user_list[0]
    original = entry.users[user.info.user_id]
    original.options.hidden = "host-only-secret-value"
    original.options.hidden_items = ["host-secret-item"]
    original.notify.server_chan_key = "host-notify-secret-key"
    await original.commit()

    accounts = Accounts(config_loopback(Framed(runner), runner), Owner)
    async with accounts.open(user) as remote:
        assert remote.options.hidden == "safe-default"
        assert remote.options.hidden_items == []
        assert remote.options.token is None
        dumped_group = remote.options.model_dump()
        dumped_group_json = remote.options.model_dump_json()
        dumped_entry = remote.model_dump()
        dumped_entry_json = remote.model_dump_json()
        assert dumped_group["name"] == "visible"
        for text in (
            str(dumped_group),
            dumped_group_json,
            str(dumped_entry),
            dumped_entry_json,
        ):
            assert "host-only-secret-value" not in text
            assert "host-secret-item" not in text
            assert "top-secret" not in text
            assert "host-notify-secret-key" not in text
    assert task is script.task_info


@pytest.mark.asyncio
async def test_partial_update_transfers_only_changed_data_and_preserves_host_cold_object(
    config_loopback,
):
    class ExtraMode(Enum):
        ALPHA = "alpha"

    class OptionsGroup(ConfigGroup):
        count: int = 0
        note: str = "unrelated-string-must-not-travel"
        runtime_handle: Any = Field(default_factory=object)

    class ExtraGroup(ConfigGroup):
        opaque: Any = Field(default_factory=object)
        any_enum: Any = ExtraMode.ALPHA
        detail: str = "unrelated-other-group-string"

        @model_serializer(mode="wrap")
        def dump_extra(self, handler):
            return {"opaque": "custom", "detail": self.detail}

    class Owner(UserEntry):
        options: OptionsGroup = Field(default_factory=OptionsGroup)
        extra: ExtraGroup = Field(default_factory=ExtraGroup)

    class Tasks(ScriptEntry):
        users: ConfigCollection[Owner] = collection(Owner)

    class RecordingFramed(Framed):
        def __init__(self, runner):
            super().__init__(runner)
            self.frames: list[tuple[str, Any, Any]] = []

        async def call(self, method, **data):
            reply = await super().call(method, **data)
            self.frames.append((method, data, reply))
            return reply

    task, entry, script, runner = await make_runner(Tasks, Owner)
    user = script.user_list[0]
    original = entry.users[user.info.user_id]
    marker = original.extra.opaque

    transport = RecordingFramed(runner)
    accounts = Accounts(config_loopback(transport, runner), Owner)
    async with accounts.open(user) as remote:
        transport.frames.clear()
        patch = remote.validate_update({"options": {"count": 5}})
        await remote.update(patch)
        # 只修改 count 时，无关字符串与未修改分组不应进入 validate_update / update 通信帧。
        update_frames = [
            (m, req, rep)
            for m, req, rep in transport.frames
            if m in ("cfg.validate_update", "cfg.update")
        ]
        assert len(update_frames) == 2
        wire_text = str(update_frames)
        assert "unrelated-string-must-not-travel" not in wire_text
        assert "unrelated-other-group-string" not in wire_text
        # 冷态对象通过句柄按需读取宿主真实值，不会退化为 None。
        assert patch.options.count == 5
        assert patch.options.note == "unrelated-string-must-not-travel"
        assert patch.extra.detail == "unrelated-other-group-string"
        assert original.options.count == remote.options.count == 5
        assert original.extra.opaque is marker
        assert original.extra.any_enum is ExtraMode.ALPHA

        # 本地构造的冷态对象只传输显式赋值的差量字段。
        transport.frames.clear()
        cold = Owner.model_validate({"options": {"count": 8}})
        await remote.update(cold)
        local_update_frames = [
            (m, req, rep) for m, req, rep in transport.frames if m == "cfg.update"
        ]
        assert len(local_update_frames) == 1
        assert "unrelated-string-must-not-travel" not in str(local_update_frames)
        assert "unrelated-other-group-string" not in str(local_update_frames)
        assert original.options.count == remote.options.count == 8
        assert original.extra.opaque is marker

        bad = Owner.model_validate({"extra": {"opaque": object()}})
        with pytest.raises(TypeError):
            await remote.update(bad)
    assert task is script.task_info


@pytest.mark.asyncio
async def test_validated_cold_update_detects_in_place_mutable_changes(config_loopback):
    class Meta(BaseModel):
        label: str

    class OptionsGroup(ConfigGroup):
        params: dict[str, int] = Field(default_factory=dict)
        items: list[int] = Field(default_factory=list)
        meta: Meta = Field(default_factory=lambda: Meta(label="initial"))

    class Owner(UserEntry):
        options: OptionsGroup = Field(default_factory=OptionsGroup)

    class Tasks(ScriptEntry):
        users: ConfigCollection[Owner] = collection(Owner)

    task, entry, script, runner = await make_runner(Tasks, Owner)
    user = script.user_list[0]
    original = entry.users[user.info.user_id]
    accounts = Accounts(config_loopback(Framed(runner), runner), Owner)
    async with accounts.open(user) as remote:
        patch = remote.validate_update(
            {
                "options": {
                    "params": {"count": 1},
                    "items": [1],
                    "meta": {"label": "before"},
                }
            }
        )
        patch.options.params["count"] = 2
        patch.options.items.append(2)
        patch.options.meta.label = "after"
        await remote.update(patch)
        assert original.options.params == {"count": 2}
        assert original.options.items == [1, 2]
        assert original.options.meta.label == "after"

        # 同一份输入改回校验时的值，也应覆盖上次提交。
        patch.options.params["count"] = 1
        patch.options.items.append(3)
        assert patch.options.model_dump()["items"] == [1, 2, 3]
        await remote.update(patch)
        assert original.options.params == {"count": 1}
        assert original.options.items == [1, 2, 3]
        patch.options.params["count"] = 4
        patch.options.items = [5]
        await remote.update(patch)
        assert original.options.params == {"count": 4}
        assert original.options.items == [5]

        # 未传字段只有在调用者明确选中后才加入写入集合。
        partial = remote.validate_update({"options": {"items": []}})
        partial.options.params["count"] = 6
        partial.options.model_fields_set.add("params")
        await remote.update(partial)
        assert original.options.params == {"count": 6}
    assert task is script.task_info


@pytest.mark.asyncio
async def test_cold_handle_retires_on_gc_and_survives_copy(config_loopback):
    import gc

    class OptionsGroup(ConfigGroup):
        count: int = 0

    class Owner(UserEntry):
        options: OptionsGroup = Field(default_factory=OptionsGroup)

    class Tasks(ScriptEntry):
        users: ConfigCollection[Owner] = collection(Owner)

    task, entry, script, runner = await make_runner(Tasks, Owner)
    user = script.user_list[0]
    accounts = Accounts(config_loopback(Framed(runner), runner), Owner)
    async with accounts.open(user) as remote:
        lease_key = runner._user_views[str(user.uid)]
        lease = runner.config.leases[lease_key]

        patch = remote.validate_update({"options": {"count": 3}})
        copied = patch.model_copy()
        first_handles = set(lease.cold)
        assert len(first_handles) == 1

        # 删除原始冷态壳后，只要副本仍存活，宿主冷态句柄就不能被提前回收。
        del patch
        gc.collect()
        second = remote.validate_update({"options": {"count": 4}})
        assert first_handles.issubset(lease.cold)
        assert copied.options.count == 3

        # 所有副本全部释放后，下一次更新请求顺带通知宿主回收旧冷态句柄。
        del copied
        gc.collect()
        third = remote.validate_update({"options": {"count": 5}})
        assert not (first_handles & set(lease.cold))
        assert second.options.count == 4 and third.options.count == 5
    assert task is script.task_info


@pytest.mark.asyncio
async def test_export_isolates_parent_chain_from_sibling_accounts_and_host_secrets(
    config_loopback,
):
    from typing import Annotated

    from app.config.task_roles import TaskField

    class HostSecretGroup(ConfigGroup):
        label: str = "visible-script-label"
        secret: Annotated[str, TaskField.HOST] = "default-safe"

    class InspectingOptions(ConfigGroup):
        tag: str = "ok"

        @model_serializer(mode="wrap")
        def inspect_parent_chain(self, handler):
            owner = self.__dict__.get("_entry")
            parent_col = owner.parent if owner is not None else None
            siblings = (
                [u.info.name for u in parent_col.data.values()]
                if parent_col is not None
                else []
            )
            grand = parent_col.parent if parent_col is not None else None
            grand_secret = grand.host_group.secret if grand is not None else None
            grand_label = grand.host_group.label if grand is not None else None
            great_grand = grand.parent if grand is not None else None
            return {
                "tag": self.tag,
                "siblings": siblings,
                "grand_secret": grand_secret,
                "grand_label": grand_label,
                "has_great_grand": great_grand is not None,
            }

    class Owner(UserEntry):
        options: InspectingOptions = Field(default_factory=InspectingOptions)

    class Tasks(ScriptEntry):
        host_group: HostSecretGroup = Field(default_factory=HostSecretGroup)
        users: ConfigCollection[Owner] = collection(Owner)

    task, entry, script, runner = await make_runner(Tasks, Owner)
    entry.host_group.secret = "script-top-secret-value"
    entry.users.add(Owner, payload={"info": {"name": "未授权兄弟账号"}})
    await entry.commit()
    await entry.users.commit()
    user = script.user_list[0]

    accounts = Accounts(config_loopback(Framed(runner), runner), Owner)
    ticket = await entry.lock_x(cascade=False)
    try:
        script_view = runner.config.attach(
            entry, current=lambda: True, token=ticket.token, shared=True
        )
        remote_script = accounts.config.mount(cls=Tasks, view=script_view)
        accounts.script_entry = remote_script
        async with accounts.open(user) as remote_user:
            dumped = remote_user.options.model_dump()
            assert dumped["siblings"] == [entry.users[user.info.user_id].info.name]
            assert "未授权兄弟账号" not in str(dumped)
            assert dumped["grand_secret"] == "default-safe"
            assert "script-top-secret-value" not in str(dumped)
            assert dumped["grand_label"] == "visible-script-label"
            assert dumped["has_great_grand"] is False
    finally:
        await entry.unlock(ticket)
    assert task is script.task_info


@pytest.mark.asyncio
async def test_collection_computed_field_and_any_enum_model_roundtrip(config_loopback):
    class Tag(Enum):
        FAST = "fast"

    class Detail(BaseModel):
        tag: Tag = Tag.FAST
        value: int = 7

    class Options(ConfigGroup):
        extra: Any = Tag.FAST
        model_any: Any = Field(default_factory=Detail)

        @computed_field
        @property
        def current_tag(self) -> Tag:
            return Tag.FAST

        @computed_field
        @property
        def summary(self) -> Detail:
            return Detail(tag=Tag.FAST, value=9)

    class Owner(UserEntry):
        options: Options = Field(default_factory=Options)

    class Tasks(ScriptEntry):
        users: ConfigCollection[Owner] = collection(Owner)

    task, entry, script, runner = await make_runner(Tasks, Owner)
    user = script.user_list[0]
    original = entry.users[user.info.user_id]
    original.options.extra = Tag.FAST
    original.options.model_any = Detail(tag=Tag.FAST, value=42)
    await original.commit()

    accounts = Accounts(config_loopback(Framed(runner), runner), Owner)
    ticket = await entry.lock_x(cascade=False)
    try:
        script_view = runner.config.attach(
            entry, current=lambda: True, token=ticket.token, shared=True
        )
        remote_script = accounts.config.mount(cls=Tasks, view=script_view)
        accounts.script_entry = remote_script
        async with accounts.open(user) as remote:
            assert remote.options.extra is Tag.FAST
            assert remote.options.model_any == Detail(tag=Tag.FAST, value=42)
            group_py = remote.options.model_dump(mode="python")
            assert group_py["current_tag"] is Tag.FAST
            assert (
                group_py["summary"]
                == original.options.model_dump(mode="python")["summary"]
                == {"tag": Tag.FAST, "value": 9}
            )
            users_py = remote_script.users.model_dump(mode="python")
            member_py = users_py["data"][user.info.user_id]
            assert member_py["options"]["current_tag"] is Tag.FAST
    finally:
        await entry.unlock(ticket)
    assert task is script.task_info


@pytest.mark.asyncio
async def test_cold_validation_preserves_tz_refreshes_derived_and_supports_copy(
    config_loopback,
):
    import copy
    from datetime import timezone
    from typing import Annotated

    from pydantic import model_validator

    from app.config import Virtual, tz, virtual_field

    plus4 = timezone(timedelta(hours=4))

    class Options(ConfigGroup):
        flag: bool = False
        derived: str = "init"
        dyn: Virtual[str] = ""
        when: Annotated[datetime, tz(lambda _self: plus4)] = Field(
            default_factory=lambda: datetime(2026, 6, 1, 4, 0, tzinfo=timezone.utc)
        )
        other_when: Annotated[datetime, tz(lambda _self: plus4)] = Field(
            default_factory=lambda: datetime(2026, 6, 1, 4, 0, tzinfo=timezone.utc)
        )

        @model_validator(mode="after")
        def _derive(self):
            object.__setattr__(self, "derived", "updated" if self.flag else "init")
            return self

    class Owner(UserEntry):
        options: Options = Field(default_factory=Options)

        @virtual_field("options.dyn")
        def _compute_options_dyn(self) -> str:
            return f"dyn:{self.effective.options.flag}"

    class Tasks(ScriptEntry):
        users: ConfigCollection[Owner] = collection(Owner)

    task, entry, script, runner = await make_runner(Tasks, Owner)
    user = script.user_list[0]
    original = entry.users[user.info.user_id]
    dt_utc = datetime(2026, 6, 1, 4, 0, tzinfo=timezone.utc)
    expected_local = datetime(2026, 6, 1, 8, 0, tzinfo=plus4)

    accounts = Accounts(config_loopback(Framed(runner), runner), Owner)
    async with accounts.open(user) as remote:
        native_patch = original.validate_update(
            {"options": {"flag": False, "when": dt_utc}}
        )
        remote_patch = remote.validate_update(
            {"options": {"flag": False, "when": dt_utc}}
        )
        # 显式与未显式 datetime 均按字段显示时区返回，且冷态缓存维持 UTC 存储。
        assert remote_patch.options.when == native_patch.options.when == expected_local
        assert (
            remote_patch.options.other_when
            == native_patch.options.other_when
            == expected_local
        )
        assert remote_patch.options.__dict__["other_when"].tzinfo == timezone.utc
        # 虚拟字段与派生字段在原地赋值后必须刷新，不返回旧缓存。
        assert remote_patch.options.dyn == native_patch.options.dyn == "dyn:False"
        assert remote_patch.options.derived == native_patch.options.derived == "init"
        native_patch.options.flag = True
        remote_patch.options.flag = True
        assert remote_patch.options.dyn == native_patch.options.dyn == "dyn:True"
        assert remote_patch.options.derived == native_patch.options.derived == "updated"
        # 深拷贝与浅拷贝 update 后导出均绑定副本自身，不崩溃也不错绑原对象。
        deep = copy.deepcopy(remote_patch)
        deep_copy = remote_patch.model_copy(deep=True)
        assert deep.options.flag is True and deep_copy.options.flag is True
        shallow = remote_patch.model_copy(update={"options": Options(flag=False)})
        assert shallow.model_dump()["options"]["flag"] is False
        assert remote_patch.model_dump()["options"]["flag"] is True
        await remote.update(remote_patch)
        assert original.options.flag is True
        assert original.options.__dict__["when"].tzinfo == timezone.utc
    assert task is script.task_info


@pytest.mark.asyncio
async def test_untrusted_nested_model_frame_cannot_bypass_pydantic_constraints(
    config_loopback,
):
    from pydantic import ValidationError

    from app.task.runtime.config_wire import type_key

    class Bounded(BaseModel):
        count: int = Field(default=0, ge=0)
        name: str = "ok"

    class Options(ConfigGroup):
        bounded: Bounded = Field(default_factory=Bounded)

    class Owner(UserEntry):
        options: Options = Field(default_factory=Options)

    class Tasks(ScriptEntry):
        users: ConfigCollection[Owner] = collection(Owner)

    task, entry, script, runner = await make_runner(Tasks, Owner)
    user = script.user_list[0]
    original = entry.users[user.info.user_id]
    accounts = Accounts(config_loopback(Framed(runner), runner), Owner)
    async with accounts.open(user):
        lease_key = runner._user_views[str(user.uid)]
        lease = runner.config.leases[lease_key]
        bad_payload = [
            "model",
            type_key(Bounded),
            {"count": -999, "name": 12345},
            ["count", "name"],
            None,
        ]
        reply = await runner.dispatch(
            "cfg.write",
            {
                "epoch": runner.config.epoch,
                "owner": "attacker",
                "seq": 1,
                "leases": [lease_key],
                "lease": lease_key,
                "node": lease.handle(original),
                "field": ["options", "bounded"],
                "value": bad_payload,
            },
        )
        assert reply["errors"]
        assert reply["errors"][0]["kind"] == ValidationError.__name__
        assert original.options.bounded == Bounded(count=0, name="ok")
    assert task is script.task_info
