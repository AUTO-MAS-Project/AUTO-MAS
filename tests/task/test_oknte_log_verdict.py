import asyncio
import json
import uuid
from asyncio import sleep
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio

from app.core import Notify
from app.models.config.script import OkNteConfig, OkNteUserConfig
from app.models.task import LogRecord
from app.task.history_core import TaskHistorySession
from app.task.OkNte import AutoProxy as proxy_module
from app.task.OkNte.AutoProxy import AutoProxyTask
from app.task.OkNte.push_log import OKNTE_PUSH_RULES, oknte_resolve
from app.utils import log_box
from tests.config_support import activate_config
from tests.support.scheduler import create_runtime_tree


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("detail", "status"),
    [
        ("Resolution Error; ERROR:42", "OK-NTE 游戏分辨率不符合要求"),
        ("ERROR:42", "OK-NTE：ERROR:42"),
        ("DailyRoutineTask:info_set success []", "OK-NTE 日常任务未完成日常领取"),
        ("DailyRoutineTask:info_set success ['Daily Claim']", "Success!"),
    ],
)
async def test_daily_result_checks_fatal_and_claim_after_configured_sign(
    tmp_path, detail, status
):
    uid = uuid.uuid4()
    _root, script, user = await create_runtime_tree(user_id=str(uid))
    path = tmp_path / "test.log"
    path.touch()
    exe_path = tmp_path / "ok-nte.exe"
    exe_path.touch()
    config = await activate_config(
        OkNteConfig(
            Info={"RootPath": tmp_path},
            Game={"Enabled": False},
            Script={
                "ScriptPath": exe_path,
                "LogPath": path,
                "ConfigPath": tmp_path,
                "SuccessLog": "END:42",
                "ErrorLogMode": "Regex",
                "ErrorLog": r"ERROR:\d+",
            },
        )
    )
    account = await activate_config(
        OkNteUserConfig(Task={"TaskIndex": "2"}, Notify={"PushLogMode": "关闭"})
    )
    proxy = AutoProxyTask(script, config, {uid: account}, None)
    assert await proxy.check() == "Pass"
    await proxy.prepare()
    now = datetime.now().astimezone()
    proxy.cur_user_log = await user.add_log_record(now, LogRecord())
    await proxy.check_log(["END:42\n", detail], now)
    assert proxy.cur_user_log.status == status


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("run_limit", "stopped", "attempts"),
    [
        pytest.param(1, True, 1, id="crash"),
        pytest.param(3, True, 3, id="startup-retry"),
        pytest.param(3, False, 1, id="cleanup-unconfirmed"),
    ],
)
async def test_startup_error_is_kept_in_history_without_runtime_logs(
    tmp_path, monkeypatch, run_limit, stopped, attempts
):
    uid = uuid.uuid4()
    _root, script, user = await create_runtime_tree(user_id=str(uid))
    log_path = tmp_path / "app.log"
    log_path.touch()
    program = tmp_path / "ok-nte.exe"
    program.touch()
    config = await activate_config(
        OkNteConfig(
            Info={"RootPath": tmp_path},
            Run={"RunTimesLimit": run_limit},
            Script={
                "ScriptPath": program,
                "LogPath": log_path,
                "ConfigPath": tmp_path,
            },
        )
    )
    account = await activate_config(
        OkNteUserConfig(Task={"TaskIndex": "2"}, Notify={"PushLogMode": "关闭"})
    )
    proxy = AutoProxyTask(script, config, {uid: account}, None)
    assert await proxy.check() == "Pass"
    reason = "OK-NTE 启动器更新至 v1.5.10 失败：下载依赖时读取超时"
    startup = AsyncMock(side_effect=RuntimeError(reason))
    if run_limit == 1:
        await proxy.prepare()
        now = datetime.now().astimezone()
        proxy.cur_user_log = await user.add_log_record(now, LogRecord())
        monkeypatch.setattr(proxy, "main_task", startup)
    else:
        monkeypatch.setattr(proxy_module.OkNteProcessManager, "open_oknte", startup)
        configure = AsyncMock()
        monkeypatch.setattr(proxy, "set_oknte", configure)
        monkeypatch.setattr(proxy, "run_user_scripts_before", AsyncMock())
        real_sleep = asyncio.sleep

        async def skip_retry_wait(delay, *args, **kwargs):
            if delay != 10:
                return await real_sleep(delay, *args, **kwargs)

        monkeypatch.setattr(asyncio, "sleep", skip_retry_wait)

    worker = tmp_path / "data/apps/ok-nte/working/ok-nte.exe"

    async def stop_process(exe, *, all_sessions=False):
        return stopped or exe != worker

    monkeypatch.setattr(proxy_module.OkNteProcessManager, "kill", AsyncMock())
    monkeypatch.setattr(
        proxy_module.process, "kill_process", AsyncMock(side_effect=stop_process)
    )
    monkeypatch.setattr(
        proxy_module.process, "is_process_stopped", AsyncMock(side_effect=stop_process)
    )
    monkeypatch.setattr(proxy, "run_user_scripts_after", AsyncMock())
    monkeypatch.setattr(Notify, "send_notice", AsyncMock())
    monkeypatch.setattr(Notify, "push_statistics_report", AsyncMock())
    proxy.history = TaskHistorySession(proxy.task_info)
    save_history = AsyncMock()
    monkeypatch.setattr(proxy.history, "save_user_history", save_history)

    await proxy.execution.run()

    records = save_history.await_args.args[0]
    assert len(records) == attempts
    assert startup.await_count == attempts
    if run_limit > 1:
        assert configure.await_count == attempts
    if not stopped:
        assert "无法确认旧 OK-NTE 进程已退出" in records[0].logs
        assert user.status == "异常"
    for record in records:
        assert record.status == "error"
        assert reason in record.message
        assert reason in record.logs
    assert reason in user.result


@pytest.fixture
def log_clock(monkeypatch):
    clock = Mock(return_value=100.0)
    monkeypatch.setattr(proxy_module, "_monotonic", clock)
    return clock


@pytest_asyncio.fixture
async def stall_proxy(tmp_path, monkeypatch, log_clock):
    _root, script, user = await create_runtime_tree(user_id=str(uuid.uuid4()))
    log_path = tmp_path / "ok-script.log"
    log_path.touch()
    exe_path = tmp_path / "ok-nte.exe"
    exe_path.touch()
    config = await activate_config(
        OkNteConfig(
            Info={"RootPath": tmp_path},
            Game={"Enabled": False},
            Run={"RunTimeLimit": 1, "RunTimesLimit": 2},
            Script={
                "ScriptPath": exe_path,
                "LogPath": log_path,
                "ConfigPath": tmp_path,
                "SuccessLog": "END:42",
            },
        )
    )
    account = await activate_config(
        OkNteUserConfig(Task={"TaskIndex": "1"}, Notify={"PushLogMode": "关闭"})
    )
    proxy = AutoProxyTask(script, config, {uuid.UUID(user.user_id): account}, None)
    assert await proxy.check() == "Pass"
    await proxy.prepare()
    monkeypatch.setattr(
        proxy.oknte_process_manager, "is_running", AsyncMock(return_value=True)
    )
    return proxy


@pytest.fixture
def attempt_proxy(stall_proxy, monkeypatch):
    proxy = stall_proxy
    monkeypatch.setattr(
        proxy_module,
        "OkNteProcessManager",
        Mock(return_value=proxy.oknte_process_manager),
    )
    monkeypatch.setattr(proxy.oknte_process_manager, "open_oknte", AsyncMock())
    monkeypatch.setattr(proxy, "_kill_oknte_process", AsyncMock())
    monkeypatch.setattr(proxy, "kill_managed_process", AsyncMock())
    monkeypatch.setattr(proxy, "set_oknte", AsyncMock())
    monkeypatch.setattr(
        proxy_module, "detect_game_maintenance_text", Mock(return_value=None)
    )
    monkeypatch.setattr(proxy, "watch_game_maintenance", AsyncMock())
    monkeypatch.setattr(Notify, "send_notice", AsyncMock())
    monkeypatch.setattr(proxy_module.asyncio, "sleep", AsyncMock())
    return proxy


@pytest.mark.asyncio
async def test_log_stalls_only_after_timeout_boundary(stall_proxy, log_clock):
    proxy = stall_proxy
    user = proxy.cur_user_item
    latest_time = datetime.now().astimezone()
    proxy.cur_user_log = await user.add_log_record(latest_time, LogRecord())
    lines = ["普通日志\n"]
    limit = proxy.script_config.Run.RunTimeLimit * 60

    for elapsed in (0, limit - 1, limit):
        log_clock.return_value = 100.0 + elapsed
        await proxy.check_log(lines, latest_time)
        assert proxy.cur_user_log.status == "OK-NTE 正常运行中"
        assert not proxy.wait_event.is_set()

    log_clock.return_value += 1
    await proxy.check_log(lines, latest_time)
    assert proxy.cur_user_log.status == "OK-NTE 运行超时"
    assert proxy._log_result_key == "log_timeout"
    assert user.status == "异常"
    assert proxy.wait_event.is_set()


@pytest.mark.asyncio
async def test_log_progress_restarts_stall_timer(stall_proxy, log_clock):
    proxy = stall_proxy
    latest_time = datetime.now().astimezone()
    proxy.cur_user_log = await proxy.cur_user_item.add_log_record(
        latest_time, LogRecord()
    )
    limit = proxy.script_config.Run.RunTimeLimit * 60

    await proxy.check_log(["普通日志\n"], latest_time)
    log_clock.return_value += limit - 1
    latest_time += timedelta(seconds=1)
    await proxy.check_log(["更新后的日志\n"], latest_time)
    log_clock.return_value += limit - 1
    await proxy.check_log(["更新后的日志\n"], latest_time)

    assert proxy.cur_user_log.status == "OK-NTE 正常运行中"
    assert not proxy.wait_event.is_set()


@pytest.mark.asyncio
async def test_process_exit_takes_priority_over_log_stall(stall_proxy, log_clock):
    proxy = stall_proxy
    user = proxy.cur_user_item
    latest_time = datetime.now().astimezone()
    proxy.cur_user_log = await user.add_log_record(latest_time, LogRecord())
    lines = ["普通日志\n"]
    await proxy.check_log(lines, latest_time)

    log_clock.return_value += proxy.script_config.Run.RunTimeLimit * 60 + 1
    proxy.oknte_process_manager.is_running.return_value = False
    await proxy.check_log(lines, latest_time)

    assert proxy.cur_user_log.status == "OK-NTE 在完成任务前退出"
    assert proxy._log_result_key == "process_exit"
    assert user.status == "异常"
    assert proxy.wait_event.is_set()


@pytest.mark.asyncio
async def test_retry_resets_log_stall_and_keeps_terminal_signal(
    attempt_proxy, log_clock, monkeypatch
):
    proxy = attempt_proxy
    latest_time = datetime.now().astimezone()
    lines = ["普通日志\n"]
    limit = proxy.script_config.Run.RunTimeLimit * 60
    second_started = asyncio.Event()

    async def first_attempt(*args, **kwargs):
        await proxy.check_log(lines, latest_time)
        log_clock.return_value += limit + 1
        await proxy.check_log(lines, latest_time)
        assert proxy._log_result_key == "log_timeout"
        assert proxy.wait_event.is_set()

    async def second_attempt(*args, **kwargs):
        first_monitor.stop.assert_awaited_once()
        assert proxy.log_monitor is second_monitor
        assert not proxy.wait_event.is_set()
        second_started.set()

    first_monitor = Mock(start_monitor_file=first_attempt, stop=AsyncMock())
    second_monitor = Mock(start_monitor_file=second_attempt, stop=AsyncMock())
    monitor_factory = Mock(side_effect=[first_monitor, second_monitor])
    monkeypatch.setattr(proxy_module, "LogMonitor", monitor_factory)

    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        tasks.create_task(proxy.main_task())
        await second_started.wait()
        await proxy.check_log(lines, latest_time)
        assert proxy.cur_user_log.status == "OK-NTE 正常运行中"
        assert not proxy.wait_event.is_set()
        await proxy.check_log(["END:42\n"], latest_time)

    assert monitor_factory.call_count == 2
    second_monitor.stop.assert_awaited_once()
    assert proxy.run_complete
    assert proxy.cur_user_item.status == "完成"
    assert proxy.cur_user_log.status == "Success!"


@pytest.mark.parametrize(
    ("first_offset", "receive_progress"),
    [
        pytest.param(0, False, id="first-empty-at-limit"),
        pytest.param(1, False, id="first-empty-after-limit"),
        pytest.param(-1, True, id="progress-after-empty"),
    ],
)
@pytest.mark.asyncio
async def test_first_empty_callback_uses_monitor_start_time(
    attempt_proxy, log_clock, monkeypatch, first_offset, receive_progress
):
    proxy = attempt_proxy
    proxy.script_config.Run.RunTimesLimit = 1
    await proxy.script_config.commit()
    limit = proxy.script_config.Run.RunTimeLimit * 60
    started = asyncio.Event()

    async def start_monitor(*args, **kwargs):
        started.set()

    monitor = Mock(start_monitor_file=start_monitor, stop=AsyncMock())
    monkeypatch.setattr(proxy_module, "LogMonitor", Mock(return_value=monitor))

    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        tasks.create_task(proxy.main_task())
        await started.wait()
        latest_time = proxy.log_start_time
        log_clock.return_value = 100.0 + limit + first_offset
        await proxy.check_log([], latest_time)
        assert proxy.wait_event.is_set() == (first_offset > 0)

        if receive_progress:
            lines = ["普通日志\n"]
            await proxy.check_log(lines, latest_time)
            log_clock.return_value += limit
            await proxy.check_log(lines, latest_time)
            assert not proxy.wait_event.is_set()
            log_clock.return_value += 1
            await proxy.check_log(lines, latest_time)
        elif first_offset == 0:
            log_clock.return_value += 1
            await proxy.check_log([], latest_time)

        assert proxy._log_result_key == "log_timeout"
        assert proxy.wait_event.is_set()

    monitor.stop.assert_awaited_once()
    if not receive_progress:
        proxy.history = Mock(save_user_history=AsyncMock())
        monkeypatch.setattr(Notify, "push_statistics_report", AsyncMock())
        await proxy.final_task()
        records = proxy.history.save_user_history.await_args.args[0]
        assert [record.message for record in records] == ["OK-NTE 运行超时"]


@pytest.mark.asyncio
async def test_monitor_stops_when_start_raises(attempt_proxy, monkeypatch):
    monitor = Mock(
        start_monitor_file=AsyncMock(side_effect=RuntimeError("monitor start failed")),
        stop=AsyncMock(),
    )
    monkeypatch.setattr(proxy_module, "LogMonitor", Mock(return_value=monitor))

    with pytest.raises(RuntimeError, match="monitor start failed"):
        await attempt_proxy.main_task()

    monitor.stop.assert_awaited_once()


@pytest.mark.parametrize(
    ("terminal_line", "expected_error"),
    [
        pytest.param("END:42\n", asyncio.CancelledError, id="manual-cancel"),
        pytest.param("Resolution Error\n", TimeoutError, id="hard-timeout"),
    ],
)
@pytest.mark.asyncio
async def test_outer_cancellation_propagates_during_monitor_stop(
    attempt_proxy, monkeypatch, terminal_line, expected_error
):
    proxy = attempt_proxy
    deadline = asyncio.timeout(None)
    stop_swallowed_cancel = asyncio.Event()

    async def start_monitor(*args, **kwargs):
        await proxy.check_log([terminal_line], proxy.log_start_time)

    async def stop_monitor():
        if expected_error is TimeoutError:
            deadline.reschedule(asyncio.get_running_loop().time())
        else:
            asyncio.current_task().cancel()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stop_swallowed_cancel.set()

    monitor = Mock(
        start_monitor_file=start_monitor, stop=AsyncMock(side_effect=stop_monitor)
    )
    monitor_factory = Mock(side_effect=[monitor])
    monkeypatch.setattr(proxy_module, "LogMonitor", monitor_factory)

    async def run_attempts():
        async with deadline:
            await proxy.main_task()

    async with asyncio.timeout(5):
        with pytest.raises(expected_error):
            await asyncio.create_task(run_attempts())

    assert stop_swallowed_cancel.is_set()
    monitor_factory.assert_called_once()
    monitor.stop.assert_awaited_once()
    proxy.oknte_process_manager.open_oknte.assert_awaited_once()
    proxy._kill_oknte_process.assert_not_awaited()
    proxy.kill_managed_process.assert_not_awaited()
    assert not proxy.run_complete


def _failed_task(name: str, *details: str) -> str:
    return "\n".join(
        [
            f"DailyRoutineTask:开始任务: {name}",
            *details,
            f"DailyRoutineTask:任务失败: {name}\n",
        ]
    )


def _daily_round(
    details: str = "",
    *,
    failed: list[str] | None = None,
    success: list[str] | None = None,
    end: bool = True,
) -> str:
    return (
        "DailyRoutineTask:开始执行日常任务\n"
        + details
        + f"DailyRoutineTask:info_set success {['日常领取'] if success is None else success!r}\n"
        + f"DailyRoutineTask:info_set failed {failed or []!r}\n"
        + "DailyRoutineTask:info_set skipped []\n"
        + ("DailyRoutineTask:结束执行日常任务\n" if end else "")
    )


_NO_CINEMA_TARGET = "CinemaDateTask:未找到任何可选目标"
_NO_CLAIM_REWARD = "无法找到活跃度奖励领取框"
_ACTIVITY_CLAIMED = "DailyClaimTask:活跃度奖励已领取"
_CLAIM_START = "DailyRoutineTask:开始任务: 日常领取\n"
_CLAIM_DONE = "DailyRoutineTask:任务完成: 日常领取\n"
_FAILURE_PREFIX = "OK-NTE 日常任务失败: "


@pytest.mark.asyncio
async def test_daily_monitor_ignores_previous_round_after_clock_rollback(
    attempt_proxy, monkeypatch
):
    proxy = attempt_proxy
    proxy.cur_user_config.Task.TaskIndex = "2"
    proxy.cur_user_config.Task.ExitOnFinish = False
    await proxy.cur_user_config.commit()
    assert await proxy.check() == "Pass"
    log_path = proxy.script_log_path
    old_round = _daily_round(
        _failed_task("影院约会", _NO_CINEMA_TARGET), failed=["影院约会"]
    )
    old_time = datetime.now() + timedelta(hours=1)
    log_path.write_text(
        "".join(
            f"{old_time:%Y-%m-%d %H:%M:%S},000 {line}\n"
            for line in old_round.splitlines()
        ),
        encoding="utf-8",
    )

    first_poll = asyncio.Event()

    async def observe_poll(delay):
        monitor = proxy.log_monitor
        if monitor is not None and asyncio.current_task() is monitor.task:
            first_poll.set()
            await sleep(delay)
        else:
            await sleep(0)

    monkeypatch.setattr(asyncio, "sleep", observe_poll)
    monkeypatch.setattr(proxy, "update_config", AsyncMock())

    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        tasks.create_task(proxy.main_task())
        await first_poll.wait()
        assert not proxy.wait_event.is_set()
        assert not proxy._stop_daily_retry

        new_time = proxy.log_start_time + timedelta(seconds=1)
        with log_path.open("a", encoding="utf-8") as log_file:
            for line in (_daily_round() + "END:42\n").splitlines():
                log_file.write(f"{new_time:%Y-%m-%d %H:%M:%S},000 {line}\n")

    assert proxy.cur_user_log.status == "Success!"


@pytest.mark.asyncio
async def test_daily_monitor_resets_offset_when_rotated_before_first_read(
    attempt_proxy, monkeypatch
):
    proxy = attempt_proxy
    proxy.cur_user_config.Task.TaskIndex = "2"
    proxy.cur_user_config.Task.ExitOnFinish = False
    await proxy.cur_user_config.commit()
    assert await proxy.check() == "Pass"
    log_path = proxy.script_log_path
    old_time = datetime.now() - timedelta(minutes=5)
    log_path.write_text(
        f"{old_time:%Y-%m-%d %H:%M:%S},000 old-session-header-line\n",
        encoding="utf-8",
    )
    old_size = log_path.stat().st_size
    new_round = _daily_round(
        _failed_task("影院约会", _NO_CINEMA_TARGET), failed=["影院约会"]
    )

    async def rotate_and_write_longer_log(*args, **kwargs):
        rotated = log_path.with_name("ok-script.prev.log")
        log_path.rename(rotated)
        new_time = proxy.log_start_time + timedelta(seconds=1)
        payload = "".join(
            f"{new_time:%Y-%m-%d %H:%M:%S},000 {line}\n"
            for line in new_round.splitlines()
        )
        assert len(payload.encode("utf-8")) > old_size
        log_path.write_text(payload, encoding="utf-8")

    monkeypatch.setattr(
        proxy.oknte_process_manager, "open_oknte", rotate_and_write_longer_log
    )
    monkeypatch.setattr(asyncio, "sleep", lambda _delay: sleep(0))
    monkeypatch.setattr(proxy, "update_config", AsyncMock())

    async with asyncio.timeout(5):
        await proxy.main_task()

    history = proxy.cur_user_item.iter_history_logs()
    assert [record.status for _, record in history] == [
        "仅影院约会失败，已停止整轮重试（未识别到可选约会角色）"
    ]
    assert proxy.cur_user_item.status == "异常"


@pytest.mark.asyncio
async def test_daily_monitor_recovers_rotated_tail_before_first_read(
    attempt_proxy, monkeypatch
):
    proxy = attempt_proxy
    proxy.cur_user_config.Task.TaskIndex = "2"
    proxy.cur_user_config.Task.ExitOnFinish = False
    await proxy.cur_user_config.commit()
    assert await proxy.check() == "Pass"
    log_path = proxy.script_log_path
    old_time = datetime.now() - timedelta(minutes=5)
    log_path.write_text(
        f"{old_time:%Y-%m-%d %H:%M:%S},000 old-session-header-line\n",
        encoding="utf-8",
    )
    old_size = log_path.stat().st_size
    first_half = (
        "DailyRoutineTask:开始执行日常任务\nDailyRoutineTask:开始任务: 影院约会\n"
    )
    second_half = (
        f"{_NO_CINEMA_TARGET}\n"
        "DailyRoutineTask:任务失败: 影院约会\n"
        "DailyRoutineTask:info_set success ['日常领取']\n"
        "DailyRoutineTask:info_set failed ['影院约会']\n"
        "DailyRoutineTask:info_set skipped []\n"
        "DailyRoutineTask:结束执行日常任务\n"
    )

    async def write_head_rotate_then_write_tail(*args, **kwargs):
        new_time = proxy.log_start_time + timedelta(seconds=1)
        with log_path.open("a", encoding="utf-8") as old_file:
            for line in first_half.splitlines():
                old_file.write(f"{new_time:%Y-%m-%d %H:%M:%S},000 {line}\n")
        log_path.rename(log_path.with_name("ok-script.midnight.log"))
        tail_payload = "".join(
            f"{new_time:%Y-%m-%d %H:%M:%S},000 {line}\n"
            for line in second_half.splitlines()
        )
        assert len(tail_payload.encode("utf-8")) > old_size
        log_path.write_text(tail_payload, encoding="utf-8")

    monkeypatch.setattr(
        proxy.oknte_process_manager, "open_oknte", write_head_rotate_then_write_tail
    )
    monkeypatch.setattr(asyncio, "sleep", lambda _delay: sleep(0))
    monkeypatch.setattr(proxy, "update_config", AsyncMock())

    async with asyncio.timeout(5):
        await proxy.main_task()

    history = proxy.cur_user_item.iter_history_logs()
    assert [record.status for _, record in history] == [
        "仅影院约会失败，已停止整轮重试（未识别到可选约会角色）"
    ]
    assert proxy.cur_user_item.status == "异常"


@pytest.mark.parametrize("cinema_first", [True, False])
def test_daily_failures_keep_detail_order_and_append_summary_items(cinema_first):
    cinema = _failed_task("Cinema Date", _NO_CINEMA_TARGET)
    others = _failed_task("异象家具") + _failed_task("委托") + _failed_task("异象家具")
    log = _daily_round(
        cinema + others if cinema_first else others + cinema,
        failed=["每日签到", "影院约会", "委托", "Daily Claim", "日常领取", "每日签到"],
    )
    result = proxy_module._analyze_oknte_daily_log(log, daily_activity_required=True)
    assert (
        result.error == _FAILURE_PREFIX + "异象家具、委托、每日签到、日常领取、影院约会"
    )
    assert not result.stop_retry


@pytest.mark.parametrize(
    ("name", "readings", "exit_hint", "same_segment", "exempt"),
    [
        ("异象追猎", [60, 59], True, True, True),
        ("异象追猎", [59, 60], True, True, False),
        ("异象界域", [39], True, True, True),
        ("异象界域", [40], True, True, False),
        ("异象追猎", [0], True, True, False),
        ("异象界域", [], True, True, False),
        ("异象追猎", [59], False, True, False),
        ("异象追猎", [59], True, False, False),
    ],
)
def test_daily_stamina_exemption(name, readings, exit_hint, same_segment, exempt):
    hints = [f"info_set 当前体力 {reading}" for reading in readings]
    if exit_hint:
        hints.append("体力不足，退出")
    details = (
        _failed_task(name, *hints)
        if same_segment
        else "DailyRoutineTask:开始任务: 其他任务\n"
        + "\n".join(hints)
        + "\n"
        + _failed_task(name)
    )
    result = proxy_module._analyze_oknte_daily_log(
        _daily_round(details, failed=[name]), daily_activity_required=True
    )
    assert result.error == (None if exempt else _FAILURE_PREFIX + name)
    assert not result.stop_retry


@pytest.mark.parametrize(
    ("details", "failed", "expected"),
    [
        (
            _failed_task("Daily Claim", _NO_CLAIM_REWARD),
            [],
            _FAILURE_PREFIX + "日常领取",
        ),
        (
            "DailyRoutineTask:开始任务: 委托\n"
            + _NO_CLAIM_REWARD
            + "\nDailyRoutineTask:任务失败: 日常领取\n",
            ["日常领取"],
            _FAILURE_PREFIX + "日常领取",
        ),
        (
            "DailyRoutineTask:开始任务: 委托\n" + _NO_CLAIM_REWARD + "\n",
            [],
            "OK-NTE 日常任务未完成日常领取",
        ),
        (_NO_CLAIM_REWARD + "\n", [], "OK-NTE 日常任务未完成日常领取"),
        (_CLAIM_START + _ACTIVITY_CLAIMED + "\n" + _CLAIM_DONE, [], None),
        (_failed_task("日常领取", _ACTIVITY_CLAIMED), [], _FAILURE_PREFIX + "日常领取"),
    ],
)
def test_daily_claim_verdict_uses_upstream_result(details, failed, expected):
    log = _daily_round(details, failed=failed, success=[])
    result = proxy_module._analyze_oknte_daily_log(log, daily_activity_required=True)
    assert result.error == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("items", "expected"),
    [
        ([{"id": "daily_claim", "enabled": False}], "Success!"),
        ([{"id": "daily_claim", "enabled": True}], "OK-NTE 日常任务未完成日常领取"),
        ([], "OK-NTE 日常任务未完成日常领取"),
    ],
)
async def test_daily_claim_verdict_uses_effective_config(
    stall_proxy, tmp_path, monkeypatch, items, expected
):
    proxy = stall_proxy
    proxy.native_base = True
    proxy.script_config_path = tmp_path
    routine = tmp_path / "DailyRoutineTask.json"
    routine.write_text(json.dumps({"Routine Items": items}), encoding="utf-8")
    monkeypatch.setattr(proxy_module.process, "kill_process", AsyncMock())
    await proxy.set_oknte()

    proxy.task_index = 2
    now = datetime.now().astimezone()
    proxy.cur_user_log = await proxy.cur_user_item.add_log_record(now, LogRecord())
    await proxy.check_log([_daily_round(success=[]), "END:42\n"], now)
    assert proxy.cur_user_log.status == expected


@pytest.mark.parametrize(
    ("log", "expected"),
    [
        (
            _CLAIM_START + _ACTIVITY_CLAIMED + "\n" + _CLAIM_DONE,
            "✅ 成功: 日常领取（当日已领取）",
        ),
        (_failed_task("日常领取", _NO_CLAIM_REWARD), "❌ 失败: 日常领取"),
        (_failed_task("日常领取", _ACTIVITY_CLAIMED), "❌ 失败: 日常领取"),
        (
            _CLAIM_START + _ACTIVITY_CLAIMED + "\n" + _daily_round(_CLAIM_DONE),
            "✅ 成功: 日常领取",
        ),
    ],
)
def test_daily_claim_report_uses_marker_only_in_successful_task_segment(log, expected):
    pipeline = log_box.LogPipeline()
    for rule in OKNTE_PUSH_RULES:
        pipeline.add_rule(*rule)
    pipeline.postprocessors.append(oknte_resolve)
    for line in log.splitlines():
        pipeline.feed(line)
    assert [entry.text for entry in pipeline.finish()] == [expected]


@pytest.mark.parametrize(
    ("name", "details"),
    [
        ("异象追猎", ("info_set 当前体力 59", "体力不足，退出")),
        ("异象界域", ("info_set 当前体力 39", "体力不足，退出")),
    ],
)
@pytest.mark.parametrize(
    ("cinema_reason", "detail", "stop"),
    [
        (_NO_CINEMA_TARGET, "未识别到可选约会角色", True),
        ("CinemaDateTask:找到目标 娜娜莉 但不可用", "指定的约会角色当前不可选", True),
        ("未知日志", "OK-NTE 未提供具体的失败原因", False),
        (
            "CinemaDateTask:影院约会准备失败, 重试已用尽",
            "约会准备失败，OK-NTE 已用尽内部重试",
            False,
        ),
        (
            "CinemaDateTask:left_click fallback_target",
            "已尝试备用角色，约会结果未确认",
            False,
        ),
    ],
)
def test_cinema_retry_when_other_task_is_exempt(
    name, details, cinema_reason, detail, stop
):
    cinema = _failed_task("影院约会", cinema_reason)
    exempt = _failed_task(name, *details)
    result = proxy_module._analyze_oknte_daily_log(
        _daily_round(cinema + exempt, failed=["Cinema Date", name], success=[]),
        daily_activity_required=True,
    )
    prefix = "仅影院约会失败，已停止整轮重试" if stop else _FAILURE_PREFIX + "影院约会"
    assert result.error == f"{prefix}（{detail}）"
    assert result.cinema_only
    assert result.stop_retry is stop

    result = proxy_module._analyze_oknte_daily_log(
        _daily_round(cinema + exempt + _failed_task(name), failed=["影院约会", name]),
        daily_activity_required=True,
    )
    assert result.error == _FAILURE_PREFIX + f"{name}、影院约会"
    assert not result.stop_retry


def test_cinema_stop_retry_splits_confirmed_claim_from_missing_reward_box():
    cinema = _failed_task("影院约会", _NO_CINEMA_TARGET)
    confirmed_claim = (
        "DailyRoutineTask:开始任务: 日常领取\n"
        "DailyClaimTask:活跃度奖励已领取\n"
        "DailyRoutineTask:任务完成: 日常领取\n"
    )
    confirmed = proxy_module._analyze_oknte_daily_log(
        _daily_round(
            cinema + confirmed_claim, failed=["影院约会"], success=["日常领取"]
        ),
        daily_activity_required=True,
    )
    assert confirmed.error == "仅影院约会失败，已停止整轮重试（未识别到可选约会角色）"
    assert confirmed.cinema_only
    assert confirmed.stop_retry

    missing_box = _failed_task("日常领取", _NO_CLAIM_REWARD)
    unconfirmed = proxy_module._analyze_oknte_daily_log(
        _daily_round(cinema + missing_box, failed=["影院约会", "日常领取"], success=[]),
        daily_activity_required=True,
    )
    assert unconfirmed.error == _FAILURE_PREFIX + "日常领取、影院约会"
    assert not unconfirmed.cinema_only
    assert not unconfirmed.stop_retry


@pytest.mark.parametrize(
    "other_claim_error",
    [
        "DailyClaimTask:领取失败: 邮件",
        "DailyClaimTask:领取失败：邮件奖励",
        "DailyClaimTask:无法找到环期任务面板",
        "2026-12-10 15:00:00,000 ERROR TaskExecutor DailyClaimTask:无法找到邮件面板",
    ],
)
def test_claim_mixed_error_is_not_exempt_and_blocks_cinema_stop_retry(
    other_claim_error,
):
    cinema = _failed_task("影院约会", _NO_CINEMA_TARGET)
    claim_before = _failed_task("日常领取", other_claim_error, _NO_CLAIM_REWARD)
    claim_after = _failed_task("日常领取", _NO_CLAIM_REWARD, other_claim_error)
    for claim in (claim_before, claim_after):
        result = proxy_module._analyze_oknte_daily_log(
            _daily_round(cinema + claim, failed=["影院约会", "日常领取"], success=[]),
            daily_activity_required=True,
        )
        assert result.error == _FAILURE_PREFIX + "日常领取、影院约会"
        assert not result.cinema_only
        assert not result.stop_retry


def test_localized_summary_unifies_task_identity_with_chinese_details():
    exempt_hunter = _failed_task("异象追猎", "info_set 当前体力 59", "体力不足，退出")
    exempt_only = proxy_module._analyze_oknte_daily_log(
        _daily_round(exempt_hunter, failed=["Anomaly Hunts"], success=["Daily Claim"]),
        daily_activity_required=True,
    )
    assert exempt_only.error is None
    assert not exempt_only.stop_retry

    real_failure = proxy_module._analyze_oknte_daily_log(
        _daily_round(
            _failed_task("异象家具"),
            failed=["Anomaly Furniture"],
            success=["Daily Claim"],
        ),
        daily_activity_required=True,
    )
    assert real_failure.error == _FAILURE_PREFIX + "异象家具"
    assert not real_failure.stop_retry

    cinema = _failed_task("影院约会", _NO_CINEMA_TARGET)
    cinema_with_exempt = proxy_module._analyze_oknte_daily_log(
        _daily_round(
            cinema + exempt_hunter,
            failed=["Cinema Date", "Anomaly Hunts"],
            success=["Daily Claim"],
        ),
        daily_activity_required=True,
    )
    assert (
        cinema_with_exempt.error
        == "仅影院约会失败，已停止整轮重试（未识别到可选约会角色）"
    )
    assert cinema_with_exempt.cinema_only
    assert cinema_with_exempt.stop_retry


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("info_set failed ['影院约会']", "info_set failed []"),
        ("info_set failed ['影院约会']", "info_set failed ['影院约会', 42]"),
        ("info_set failed ['影院约会']", "info_set failed [影院约会]"),
        (
            "info_set failed ['影院约会']",
            "info_set failed ['影院约会']\nDailyRoutineTask:info_set failed 未完成",
        ),
        ("info_set success ['日常领取']", "info_set success [1]"),
        ("info_set skipped []", "info_set skipped ('日常领取',)"),
        (
            "info_set skipped []",
            "info_set skipped []\nDailyRoutineTask:info_set skipped []",
        ),
        (
            "info_set failed ['影院约会']\nDailyRoutineTask:info_set skipped []",
            "info_set skipped []\nDailyRoutineTask:info_set failed ['影院约会']",
        ),
        (
            "任务失败: 影院约会",
            "任务失败: 影院约会\nDailyRoutineTask:任务失败: Cinema Date",
        ),
        ("开始任务: 影院约会", "开始任务: 委托"),
        ("DailyRoutineTask:结束执行日常任务\n", ""),
    ],
)
def test_incomplete_cinema_evidence_keeps_generic_failure(old, new):
    log = _daily_round(_failed_task("影院约会", _NO_CINEMA_TARGET), failed=["影院约会"])
    result = proxy_module._analyze_oknte_daily_log(
        log.replace(old, new), daily_activity_required=True
    )
    assert result.error == _FAILURE_PREFIX + "影院约会"
    assert not result.cinema_only
    assert not result.stop_retry


@pytest.mark.parametrize(
    ("first", "last", "expected"),
    [
        (
            _daily_round(_failed_task("异象家具"), failed=["异象家具"]),
            _daily_round(),
            None,
        ),
        (
            _daily_round(),
            _daily_round(_failed_task("委托"), failed=["委托"]),
            _FAILURE_PREFIX + "委托",
        ),
        (
            _daily_round(
                _failed_task("日常领取", _NO_CLAIM_REWARD), failed=["日常领取"]
            ),
            _daily_round(_failed_task("日常领取"), failed=["日常领取"]),
            _FAILURE_PREFIX + "日常领取",
        ),
        (
            _daily_round(),
            _daily_round(end=False) + "DailyRoutineTask error\n",
            "OK-NTE 日常任务未确认正常结束",
        ),
        (_daily_round(), _daily_round(end=False), None),
        (
            _daily_round(),
            "DailyRoutineTask:开始任务: 日常领取\n",
            "OK-NTE 日常任务未确认正常结束",
        ),
        (
            _daily_round(_failed_task("委托"), failed=["委托"]),
            "DailyRoutineTask:cleanup\n",
            _FAILURE_PREFIX + "委托",
        ),
        (_daily_round(), "DailyRoutineTask:cleanup\n", None),
        (
            _daily_round(
                _failed_task("影院约会", _NO_CINEMA_TARGET), failed=["影院约会"]
            ),
            "DailyRoutineTask:cleanup\n",
            _FAILURE_PREFIX + "影院约会",
        ),
        (
            _daily_round(
                _failed_task("影院约会", _NO_CINEMA_TARGET), failed=["影院约会"]
            ),
            _failed_task("日常领取"),
            _FAILURE_PREFIX + "日常领取",
        ),
    ],
)
def test_daily_verdict_only_uses_latest_round(first, last, expected):
    result = proxy_module._analyze_oknte_daily_log(
        first + last, daily_activity_required=True
    )
    assert result.error == expected
    assert not result.stop_retry


def test_extra_or_malformed_failed_summary_keeps_valid_failures():
    log = (
        "DailyRoutineTask:开始执行日常任务\n"
        "DailyRoutineTask:info_set success ['日常领取']\n"
        "DailyRoutineTask:info_set failed ['委托']\n"
        "DailyRoutineTask:info_set failed: count 1\n"
        "DailyRoutineTask:info_set failed 未完成\n"
        "DailyRoutineTask:info_set skipped []\n"
        "DailyRoutineTask:结束执行日常任务\n"
    )
    result = proxy_module._analyze_oknte_daily_log(log, daily_activity_required=True)
    assert result.error == _FAILURE_PREFIX + "委托"
    assert not result.cinema_only
    assert not result.stop_retry


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("details", "failed", "exit_on_finish", "attempts", "status"),
    [
        pytest.param(
            _failed_task("影院约会", _NO_CINEMA_TARGET)
            + _failed_task("异象追猎", "info_set 当前体力 59", "体力不足，退出"),
            ["Cinema Date", "Anomaly Hunts"],
            False,
            1,
            "仅影院约会失败，已停止整轮重试（未识别到可选约会角色）",
            id="cinema-with-stamina-exemption",
        ),
        pytest.param(
            _failed_task("影院约会", _NO_CINEMA_TARGET),
            ["影院约会", "异象家具"],
            True,
            2,
            "OK-NTE 日常任务失败: 异象家具、影院约会",
            id="another-failure-in-summary",
        ),
        pytest.param(
            _failed_task("影院约会", "CinemaDateTask:left_click fallback_target"),
            ["影院约会"],
            True,
            2,
            "OK-NTE 日常任务失败: 影院约会（已尝试备用角色，约会结果未确认）",
            id="fallback-keeps-retrying",
        ),
        pytest.param(
            _failed_task("影院约会", _NO_CINEMA_TARGET)
            + _failed_task("日常领取", _NO_CLAIM_REWARD),
            ["影院约会", "日常领取"],
            True,
            2,
            "OK-NTE 日常任务失败: 日常领取、影院约会",
            id="missing-claim-box-keeps-retrying",
        ),
    ],
)
async def test_daily_retry_uses_complete_cinema_failure_summary(
    attempt_proxy, monkeypatch, details, failed, exit_on_finish, attempts, status
):
    proxy = attempt_proxy
    proxy.cur_user_config.Task.TaskIndex = "2"
    proxy.cur_user_config.Task.ExitOnFinish = exit_on_finish
    await proxy.cur_user_config.commit()
    assert await proxy.check() == "Pass"
    log = _daily_round(details, failed=failed)
    if exit_on_finish:
        log += "END:42\n"

    async def deliver_log(*args, **kwargs):
        await proxy.check_log(log.splitlines(keepends=True), proxy.log_start_time)

    monkeypatch.setattr(
        proxy_module,
        "LogMonitor",
        lambda *args: Mock(start_monitor_file=deliver_log, stop=AsyncMock()),
    )

    async with asyncio.timeout(5):
        await proxy.main_task()

    history = proxy.cur_user_item.iter_history_logs()
    assert [record.status for _, record in history] == [status] * attempts
    assert proxy.cur_user_item.status == "异常"
    if attempts == 1:
        assert status in Notify.send_notice.await_args.args[0].message
