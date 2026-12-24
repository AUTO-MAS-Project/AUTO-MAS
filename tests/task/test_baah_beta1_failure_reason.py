"""BAAH beta.1 log failure reason and retry regression on the real worker."""

import asyncio
import sqlite3
import uuid
from datetime import datetime
from unittest.mock import AsyncMock

import pytest

from app.core import Config, Notify
from app.models.config import BAAHConfig, BAAHUserConfig, GlobalConfig
from app.task import history_core
from app.task.BAAH.AutoProxy import AutoProxyTask
from app.task.history_core import TaskHistorySession
from tests.config_support import activate_config
from tests.support.history import store as store
from tests.support.scheduler import create_runtime_tree

UPDATE = "检测到新版本，未开启游戏包体更新，请手动更新"
MANUAL = f"BAAH 运行出错：{UPDATE}"
GENERIC = "BAAH 运行出错"
PRIVATE = "fixture_only_dont_forward"
UPDATE_LOG = [
    f"2.5.16 - 03:00 - ERROR : 运行出错: {UPDATE}\n",
    f"2.5.16 - 03:00 - WARN  : 错误提示: {UPDATE}\n",
]
TRANSIENT_LOG = [f"2.5.16 - 03:00 - ERROR : 运行出错: 临时识别失败 {PRIVATE}\n"]
QUOTED_LOG = [f"2.5.16 - 03:00 - INFO : 上一次运行出错: {UPDATE}\n", *TRANSIENT_LOG]
SUCCESS_LOG = ["2.5.16 - 03:03 - INFO : 所有任务结束\n"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "samples,limit,expected,manual_update",
    [
        ([UPDATE_LOG], 2, [("error", MANUAL)], True),
        (
            [TRANSIENT_LOG, SUCCESS_LOG],
            2,
            [("error", GENERIC), ("success", "Success!")],
            False,
        ),
        ([TRANSIENT_LOG], 2, [("error", GENERIC), ("error", GENERIC)], False),
        (
            [QUOTED_LOG, SUCCESS_LOG],
            2,
            [("error", GENERIC), ("success", "Success!")],
            False,
        ),
        ([TRANSIENT_LOG, UPDATE_LOG], 3, [("error", GENERIC), ("error", MANUAL)], True),
    ],
    ids=[
        "manual-update",
        "transient-recovers",
        "transient-exhausted",
        "quoted-recovers",
        "manual-after-transient",
    ],
)
async def test_baah_beta1_failure_reason_and_retry(
    tmp_path, monkeypatch, store, samples, limit, expected, manual_update
):
    assert store.database.resolve().is_relative_to(tmp_path)
    setting = await activate_config(GlobalConfig())
    setting.Replay.Enabled = False
    await setting.commit()
    monkeypatch.setattr(Config, "setting", setting)
    monkeypatch.setattr(history_core, "History", store)

    uid = uuid.uuid4()
    root, script, user = await create_runtime_tree(user_id=str(uid))
    exe = tmp_path / "BAAH.exe"
    exe.touch()
    config = BAAHConfig(Script={"BAAHPath": exe}, Run={"RunTimesLimit": limit})
    account = BAAHUserConfig()
    worker = AutoProxyTask(
        script,
        await activate_config(config),
        {uid: await activate_config(account)},
        None,
    )
    worker.history = TaskHistorySession(root)
    worker.check = AsyncMock(return_value="Pass")
    worker.prepare = AsyncMock()
    worker.wait_event = asyncio.Event()
    worker.kill_managed_process = AsyncMock()
    worker.run_user_scripts_after = AsyncMock()
    notification = AsyncMock()
    monkeypatch.setattr(Notify, "push_statistics_report", notification)

    attempts = []

    async def fake_process_log():
        rows = samples[min(len(attempts), len(samples) - 1)]
        attempts.append(rows)
        await worker.check_log(rows, datetime.now().astimezone())

    worker.run_once = fake_process_log
    await worker.main_task()
    await worker.final_task()

    with sqlite3.connect(store.database) as db:
        records = db.execute(
            "SELECT status,message FROM records ORDER BY rowid"
        ).fetchall()
    payload = str(notification.await_args.kwargs["payload"])
    assert notification.await_count == 1
    worker.kill_managed_process.assert_awaited_once()
    assert PRIVATE not in str(records) and PRIVATE not in payload
    print(
        "BAAH_RESULT",
        repr((len(attempts), records, worker.run_complete, UPDATE in payload)),
    )
    assert records == expected
    assert len(attempts) == len(expected)
    assert worker.run_complete == (expected[-1][0] == "success")
    assert (UPDATE in payload) == manual_update
    found_logs = list(store.root.rglob("*.log"))
    assert found_logs
    if any(PRIVATE in "".join(lines) for lines in attempts):
        assert any(PRIVATE in path.read_text(encoding="utf-8") for path in found_logs)
    if any(UPDATE in "".join(lines) for lines in attempts):
        assert any(UPDATE in path.read_text(encoding="utf-8") for path in found_logs)
