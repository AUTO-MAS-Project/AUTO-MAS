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
        "opaque": [{1: b"\\xff\\x00", "1": b""}, False, 0, None],
        "document": '  { "原文" : [1, 2] }\\n',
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
async def test_worker_rejects_v1_before_receiving_any_task():
    reader = asyncio.StreamReader()
    reader.feed_data(encode({"type": "hello", "version": 1, "token": "old"}))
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
