"""历史会话按运行身份归属附件，OBS 服务只清理受管副本。"""

import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.background_tasks import BackgroundTaskRegistry
from app.models.task import LogRecord, TaskItem, TaskScriptItem, TaskUserItem
from app.services.common import obs_replay
from app.task import history_core


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("request_type", "code"),
    [
        ("GetReplayBufferStatus", 604),
        ("SaveReplayBuffer", 501),
        ("SaveReplayBuffer", None),
    ],
)
async def test_obs_request_failure_reports_operation_and_numeric_status(
    monkeypatch, request_type, code
):
    client = obs_replay._ObsClient(port=4455, password="")
    send = AsyncMock()
    monkeypatch.setattr(client, "_send_json", send)

    async def receive(_timeout):
        payload, _ = send.await_args.args
        return {
            "op": 7,
            "d": {
                "requestId": payload["d"]["requestId"],
                "requestStatus": {
                    "result": False,
                    "code": code,
                    "comment": "private OBS details",
                },
            },
        }

    monkeypatch.setattr(client, "_recv_json", receive)
    with pytest.raises(obs_replay.ObsReplayError) as error:
        await client.request(request_type)
    assert request_type in str(error.value)
    assert "private OBS details" not in str(error.value)
    if code is not None:
        assert str(code) in str(error.value)


@pytest.mark.asyncio
async def test_capture_session_owns_each_run_until_archive_or_cancelled_cleanup(
    tmp_path, monkeypatch
):
    root = TaskItem()
    await root.activate()
    script_id = root.scripts.add(
        TaskScriptItem, payload={"info": {"script_id": "script", "name": "Script"}}
    )
    await root.scripts.commit()
    script = root.scripts[script_id]
    user_id = script.users.add(
        TaskUserItem, payload={"info": {"user_id": "user", "name": "User"}}
    )
    await script.users.commit()
    user = script.users[user_id]
    await root.set_current_index(0)
    history = history_core.TaskHistorySession(root)
    registry = BackgroundTaskRegistry()
    monkeypatch.setattr(history_core, "BackgroundTaskManager", registry)
    monkeypatch.setattr(
        history_core,
        "Config",
        SimpleNamespace(
            setting=SimpleNamespace(Replay=SimpleNamespace(Enabled=True)),
            obs_replay_options=lambda: None,
        ),
    )
    service = obs_replay.ObsReplayService(tmp_path)
    service.directory.mkdir(parents=True)
    files = [
        service.directory / name for name in ("one.mkv", "two.mkv", "unclaimed.mkv")
    ]
    for path in files:
        path.write_bytes(b"isolated replay")
    entered, closed = asyncio.Event(), asyncio.Event()
    remaining = iter(files)

    async def capture(*args):
        path = next(remaining, None)
        if path is not None:
            return path
        try:
            entered.set()
            await asyncio.Event().wait()
        finally:
            closed.set()

    service.capture = AsyncMock(side_effect=capture)
    monkeypatch.setattr(obs_replay, "ObsReplay", service)

    async def duplicate_run():
        sid = root.scripts.add(
            TaskScriptItem, payload={"info": {"script_id": script.script_id}}
        )
        await root.scripts.commit()
        duplicate = root.scripts[sid]
        uid = duplicate.users.add(
            TaskUserItem, payload={"info": {"user_id": user.info.user_id}}
        )
        await duplicate.users.commit()
        return duplicate, duplicate.users[uid]

    duplicate, second = await duplicate_run()
    unclaimed_script, unclaimed = await duplicate_run()
    pending_script, pending = await duplicate_run()
    try:
        for current in (user, second, unclaimed, pending):
            await current.add_log_record(datetime.now().astimezone(), LogRecord())
            await current.set_state(status="异常")
        history.begin_user_history_capture(script, user, failed=True)
        history.begin_user_history_capture(script, user, failed=True)
        history.begin_user_history_capture(duplicate, second, failed=True)
        first = await history.collect_user_history_attachments(script, user)
        other = await history.collect_user_history_attachments(duplicate, second)
        assert [entry.path for entry in first + other] == files[:2]
        assert service.capture.await_count == 2
        assert await history.collect_user_history_attachments(script, user) == []
        await history.discard_user_history_capture(script, user)
        assert not files[0].exists() and files[1].exists()
        group = history._capture_group
        group.result_ttl = 0.01
        history.begin_user_history_capture(unclaimed_script, unclaimed, failed=True)
        capture = history._captures[(str(unclaimed_script.uid), str(unclaimed.uid))]
        async with asyncio.timeout(2):
            while group.query(capture) is not None:
                await asyncio.sleep(0.01)
        assert files[2].exists()
        assert (
            await history.collect_user_history_attachments(unclaimed_script, unclaimed)
            == []
        )
        assert service.capture.await_count == 3
        history.begin_user_history_capture(pending_script, pending, failed=True)
        await asyncio.wait_for(entered.wait(), 2)
        await history.close()
        assert closed.is_set()
        original = tmp_path / "obs-original.mkv"
        original.write_bytes(b"original")
        assert not await service.discard_temporary(original)
        assert original.read_bytes() == b"original"
        assert all(not path.exists() for path in files)
        assert service.capture.await_count == 4
    finally:
        await history.close()
        await registry.shutdown()
