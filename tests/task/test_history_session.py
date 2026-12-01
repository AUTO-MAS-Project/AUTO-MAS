"""历史会话按运行身份归属附件，OBS 服务只清理受管副本。"""

import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from app.core.background_tasks import BackgroundTaskRegistry
from app.models.task import LogRecord, TaskItem, TaskScriptItem, TaskUserItem
from app.services.common import obs_replay
from app.task import history_core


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
        history._capture_group.result_ttl = 0.01
        history.begin_user_history_capture(unclaimed_script, unclaimed, failed=True)
        assert await history._capture_group.drain(2)
        await asyncio.sleep(0.03)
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


@pytest_asyncio.fixture
async def unreadable_replay_password(monkeypatch):
    from app.core import Config
    from app.models.config import GlobalConfig
    from app.utils.common.secret_format import MACOS_SECRET_PREFIX

    # 外来密文格式有效，但隔离环境没有对应的钥匙串条目。
    cipher = MACOS_SECRET_PREFIX + "0" * 64 + ":" + "AAAA" * 10
    monkeypatch.setattr(
        Config,
        "setting",
        GlobalConfig.build(payload={"Replay": {"Enabled": True, "Password": cipher}}),
    )
    await Config.setting.activate()
    capture = AsyncMock()
    monkeypatch.setattr(obs_replay.ObsReplay, "capture", capture)
    return capture


@pytest.mark.asyncio
async def test_unreadable_obs_password_allows_failed_user_cleanup_and_history(
    tmp_path, monkeypatch, unreadable_replay_password
):
    from uuid import uuid4

    from app.models.config import GeneralConfig, GeneralUserConfig
    from app.task.general import AutoProxy
    from tests.config_support import activate_config
    from tests.support.scheduler import create_runtime_tree

    uid = uuid4()
    root, script, user = await create_runtime_tree(user_id=str(uid))
    path = tmp_path / "script.log"
    path.touch()
    config = await activate_config(
        GeneralConfig(Script={"ScriptPath": path, "LogPath": path, "ConfigPath": path})
    )
    account = await activate_config(GeneralUserConfig())
    worker = AutoProxy.AutoProxyTask(script, config, {uid: account}, None)
    worker.history = history_core.TaskHistorySession(root)
    registry = BackgroundTaskRegistry()
    monkeypatch.setattr(history_core, "BackgroundTaskManager", registry)
    record = AsyncMock()
    monkeypatch.setattr(history_core.History, "record", record)
    monkeypatch.setattr(AutoProxy, "Notify", AsyncMock())
    monkeypatch.setattr(history_core.Publisher, "send", AsyncMock())
    await worker.prepare()
    worker.cur_user_log = await user.add_log_record(
        datetime.now().astimezone(), LogRecord()
    )
    await worker.cur_user_log.set_state(status="原始任务错误", content=["错误日志"])
    worker.check_result = "Pass"
    worker.run_complete = False
    kill = AsyncMock()
    monkeypatch.setattr(worker.general_process_manager, "kill", kill)
    monkeypatch.setattr(AutoProxy.process, "kill_process", AsyncMock())
    try:
        await worker.final_task()
        kill.assert_awaited_once()
        record.assert_awaited_once()
        saved = record.await_args.args[0]
        assert (saved.status, saved.message, saved.logs, saved.attachments) == (
            "error",
            "原始任务错误",
            "错误日志",
            [],
        )
        assert user.status == "异常"
        unreadable_replay_password.assert_not_awaited()
    finally:
        await worker.history.close()
        await registry.shutdown()
