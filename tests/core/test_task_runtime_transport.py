"""执行会话只承载帧，插件数据及配置所有权由任务层负责。"""

import asyncio
from io import BytesIO
from typing import Annotated

import pytest
from pydantic import Field, SecretStr

from app.config import ConfigGroup, JsonDictString
from app.config.task_projection import task_snapshot
from app.config.task_roles import TaskField
from app.config.task_values import runtime_paths
from app.execution_session.errors import SessionUnavailable, SessionUnsupported
from app.execution_session.protocol import decode, encode, read_frame
from app.execution_session.worker_entry import start
from app.models.config import UserEntry


def test_transport_preserves_private_values_even_if_tag_matches_protocol():
    payload = {
        "$mas.frame": "bytes",
        "data": "AA==",
        "opaque": [{1: b"\xff\x00", "1": b""}, False, 0, None],
        "document": '  { "原文" : [1, 2] }\n',
    }
    frame = {"type": "custom", "data": payload}
    received = read_frame(BytesIO(encode(frame)))
    assert received == frame
    values = received["data"]["opaque"]
    assert values[1] is False and type(values[2]) is int and values[3] is None
    assert "missing" not in received["data"]


def test_invalid_tagged_map_cannot_overwrite_another_key():
    with pytest.raises(SessionUnavailable):
        decode(b'{"type":"x","v":{"$mas.frame":"map","data":[[1,2],[1,3]]}}')


@pytest.mark.asyncio
@pytest.mark.parametrize("version", [1, 2])
async def test_worker_rejects_old_protocol_before_receiving_any_task(version):
    reader = asyncio.StreamReader()
    reader.feed_data(encode({"type": "hello", "version": version, "token": "old"}))
    reader.feed_eof()
    writer = BytesIO()
    with pytest.raises(SessionUnsupported):
        await start(reader, writer)
    assert writer.getvalue() == b""


@pytest.mark.asyncio
async def test_document_ownership_is_independent_of_editor_methods():
    class BaseOptions(ConfigGroup):
        hidden: SecretStr = SecretStr("private")

    class Options(BaseOptions):
        source: JsonDictString = "{}"
        result: Annotated[JsonDictString, TaskField.RESULT] = "{}"
        blobs: set[bytes] = Field(default_factory=lambda: {b"\xff"})
        hidden: str = "inherited-private"

    class Account(UserEntry):
        options: Options = Field(default_factory=Options)

    account = Account.build(payload={"options": {"source": ' { "插件": 0 } '}})
    await account.activate()
    for scope in ("service", "script"):
        snapshot = task_snapshot(account, scope)
        assert snapshot["options"] == {
            "source": ' { "插件": 0 } ',
            "result": "{}",
            "blobs": [b"\xff"],
        }
        writable = runtime_paths(account, snapshot)
        assert ("options", "source") not in writable
        assert ("options", "result") in writable


@pytest.mark.asyncio
async def test_declared_service_config_cannot_fall_back_to_defaults():
    from app.task.runtime.plugins import _enable_worker_plugin
    from app.task.runtime.services import WorkerPlugin

    class Provider:
        config_class = UserEntry

    with pytest.raises(SessionUnavailable, match="缺少服务插件"):
        await _enable_worker_plugin(
            name="synthetic",
            plugin_cls=Provider,
            config_payload=None,
            service_registry=object(),
            worker_plugin=WorkerPlugin(),
            max_operations=1,
        )


@pytest.mark.asyncio
async def test_dynamic_input_does_not_bypass_credentials_or_expand_result_rights():
    from typing import Any

    from app.config import ui

    class Options(ConfigGroup):
        config: dict[str, Any] = Field(default_factory=dict)
        hidden: Annotated[dict[str, Any], ui(secret=True)] = Field(default_factory=dict)
        opaque: Any = None

    class Entry(UserEntry):
        options: Options = Field(default_factory=Options)

    instance = Entry.build(
        payload={
            "options": {
                "config": {"n": [False, 0, None]},
                "hidden": {"token": "synthetic"},
                "opaque": {"a": 1},
            }
        }
    )
    await instance.activate()
    for scope in ("script", "service", "account"):
        snapshot = task_snapshot(instance, scope)
        assert snapshot["options"] == {"config": {"n": [False, 0, None]}}
        assert ("options", "config") not in runtime_paths(instance, snapshot)
    assert task_snapshot(instance, "global")["options"] == {}
    instance.options.config = {"nested": [SecretStr("synthetic")]}
    await instance.commit()
    with pytest.raises(ValueError, match="options|Options"):
        task_snapshot(instance, "script")


def test_scalar_tags_preserve_types_and_literal_user_tags():
    from datetime import UTC, date, datetime, time, timedelta
    from decimal import Decimal
    from uuid import uuid4

    scalars = [
        Decimal("-0.000"),
        Decimal("1.2300"),
        uuid4(),
        date(2026, 12, 29),
        datetime(2026, 12, 29, 13, 0, 1, 250, tzinfo=UTC, fold=1),
        time(8, 0, fold=1),
        timedelta(days=-1, microseconds=99),
    ]
    payload = {
        "type": "values",
        "items": scalars,
        "nested": {"$mas.frame": "decimal", "data": "1.2300"},
    }
    received = read_frame(BytesIO(encode(payload)))
    assert received["nested"] == payload["nested"]
    assert [repr(value) for value in received["items"]] == [
        repr(value) for value in scalars
    ]


@pytest.mark.parametrize("data", ["NaN", "Infinity", "not-a-number", " 0 "])
def test_invalid_decimal_tag_is_rejected(data):
    import json

    with pytest.raises(SessionUnavailable):
        decode(
            json.dumps(
                {"type": "x", "value": {"$mas.frame": "decimal", "data": data}}
            ).encode()
        )


def test_result_validation_cannot_mutate_wire_to_hide_extra_fields():
    from pydantic import BaseModel, model_validator

    from app.config.task_values import parse_runtime_value

    class Item(BaseModel):
        count: int

        @model_validator(mode="before")
        @classmethod
        def normalize(cls, value):
            value.pop("ignored", None)
            return value

    class Group(ConfigGroup):
        item: Item

    wire = {"count": 3, "ignored": 1}
    with pytest.raises(ValueError):
        parse_runtime_value(Group.model_fields["item"], wire)
    assert wire == {"count": 3, "ignored": 1}
