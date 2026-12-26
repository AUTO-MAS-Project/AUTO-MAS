import uuid
from datetime import datetime
from unittest.mock import AsyncMock

import pytest

from app.models.config.script import GeneralConfig, GeneralUserConfig
from app.models.task import LogRecord
from app.task.general.AutoProxy import AutoProxyTask
from tests.config_support import activate_config
from tests.support.scheduler import create_runtime_tree


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "success,verdict", [("", "Success!"), ("[", "脚本在完成任务前退出")]
)
async def test_process_exit_only_completes_without_a_configured_success_sign(
    tmp_path, monkeypatch, success, verdict
):
    uid = uuid.uuid4()
    _root, script, user = await create_runtime_tree(user_id=str(uid))
    path = tmp_path / "test.log"
    path.touch()
    config = await activate_config(
        GeneralConfig(
            Script={
                "ScriptPath": path,
                "LogPath": path,
                "ConfigPath": path,
                "SuccessLogMode": "Regex",
                "SuccessLog": success,
            }
        )
    )
    account = await activate_config(GeneralUserConfig())
    proxy = AutoProxyTask(script, config, {uid: account}, None)
    await proxy.prepare()
    now = datetime.now().astimezone()
    proxy.cur_user_log = await user.add_log_record(now, LogRecord())
    monkeypatch.setattr(
        proxy.general_process_manager,
        "is_running",
        AsyncMock(side_effect=[True, False]),
    )
    await proxy.check_log(["working"], now)
    assert not proxy.wait_event.is_set()
    await proxy.check_log(["working"], now)
    assert proxy.wait_event.is_set()
    assert proxy.cur_user_log.status == verdict


@pytest.mark.asyncio
async def test_decided_timeout_verdict_is_preserved_across_late_callbacks_and_stop(
    tmp_path, monkeypatch
):
    """通用脚本一旦判定超时并置位 wait_event，后续补交回调或 monitor.stop() 不得将其改回正常运行中。"""
    import asyncio
    import time
    from datetime import timedelta

    uid = uuid.uuid4()
    _root, script, user = await create_runtime_tree(user_id=str(uid))
    path = tmp_path / "general_multiline.log"
    base = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
    t1 = base + timedelta(seconds=1)
    t2 = base + timedelta(seconds=120)
    s1 = t1.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    s2 = t2.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    path.write_bytes(f"{s1} Worker\nA\nB\n\n{s2} Worker\nA\n".encode("utf-8"))

    config = await activate_config(
        GeneralConfig(
            Script={
                "ScriptPath": path,
                "LogPath": path,
                "ConfigPath": path,
                "LogTimeStart": 1,
                "LogTimeEnd": 23,
                "LogTimeFormat": "%Y-%m-%d %H:%M:%S.%f",
            },
            Run={"RunTimeLimit": 1},
        )
    )
    account = await activate_config(GeneralUserConfig())
    proxy = AutoProxyTask(script, config, {uid: account}, None)
    await proxy.prepare()
    proxy.cur_user_log = await user.add_log_record(
        datetime.now().astimezone(), LogRecord()
    )
    monkeypatch.setattr(
        proxy.general_process_manager, "is_running", AsyncMock(return_value=True)
    )
    # 预置停滞起点已超过 1 分钟，使末条未结算短正文首轮轮询即触发超时终态
    proxy._log_progress["default"] = (t1, time.monotonic() - 120.0)

    assert proxy.general_log_monitor is not None
    await proxy.general_log_monitor.start_monitor_file(lambda: path, base)
    try:
        await asyncio.wait_for(proxy.wait_event.wait(), timeout=5)
        assert proxy.cur_user_log.status == "脚本进程超时"
    finally:
        await proxy.general_log_monitor.stop()

    # stop() 收尾后，额外迟到回调与监控器结算均不得覆盖已决超时终态
    await proxy.check_log(proxy.general_log_monitor.log_contents, t2)
    assert proxy.wait_event.is_set()
    assert proxy.cur_user_log.status == "脚本进程超时"
    assert proxy.general_log_monitor.latest_time == t2
