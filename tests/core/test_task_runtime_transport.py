"""执行会话只承载帧，插件数据及配置所有权由任务层负责。"""

import asyncio
from io import BytesIO
from typing import Annotated

import pytest
from pydantic import Field, SecretStr

from app.config import ConfigGroup, JsonDictString
from app.config.task_roles import TaskField
from app.execution_session.errors import SessionUnavailable, SessionUnsupported
from app.execution_session.protocol import VERSION, decode, encode, read_frame
from app.execution_session.worker_entry import start
from app.models.config import UserEntry
from app.task.runtime.config_view import Lease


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
@pytest.mark.parametrize("version", range(1, VERSION))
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
    lease = Lease(account, current=lambda: True)
    assert set(lease.fields(account)["options"]) == {"source", "result", "blobs"}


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
            service_registry=object(),
            worker_plugin=WorkerPlugin(),
            max_operations=1,
        )


@pytest.mark.parametrize(
    "source, name",
    [({}, "setting_view"), ({"setting_view": {"tree": {}}}, "setting_view")],
)
def test_worker_requires_host_issued_configuration_views(source, name):
    from app.task.runtime.worker import _required_view

    with pytest.raises(SessionUnsupported, match="宿主未提供配置租约"):
        _required_view(source, name)

    view = {"lease": "host-lease", "tree": {}}
    assert _required_view({name: view}, name) is view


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
