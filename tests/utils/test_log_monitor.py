"""LogMonitor / LogFlowMonitor 多行日志时间戳活跃度跟踪回归测试。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

import pytest

from app.utils.common.log.flow_monitor import LogFlowMonitor
from app.utils.common.log.monitor import LogMonitor


async def _noop_callback(_lines: list[str], _latest_time: datetime) -> None:
    return None


class _FakeProcess:
    def __init__(self, stream: asyncio.StreamReader, pid: int = 12345) -> None:
        self._pid = pid
        self._stdout = stream
        self._stderr = None

    @property
    def pid(self) -> int:
        return self._pid

    @property
    def stdout(self) -> asyncio.StreamReader | None:
        return self._stdout

    @property
    def stderr(self) -> asyncio.StreamReader | None:
        return self._stderr


@pytest.mark.asyncio
async def test_multiline_same_header_different_body_advances_latest_time():
    """Serilog 双行日志：连续同头不同正文时 latest_time 随正文推进。"""
    monitor = LogMonitor((1, 13), "%H:%M:%S.%f", _noop_callback)
    monitor.last_callback_time = datetime(2026, 12, 22, 4, 44, 0)
    await monitor.update_latest_timestamp("", if_init=True)

    header = "[{ts}] [INF] [Primary:S1:P1:T1] BetterGenshinImpact.Core.Script.Dependence.Log\r\n"

    await monitor.update_latest_timestamp(header.format(ts="04:44:23.303"))
    await monitor.update_latest_timestamp("已使用收藏模式\r\n")
    await monitor.update_latest_timestamp("\r\n")
    assert monitor.latest_time == datetime(2026, 12, 22, 4, 44, 23, 303000)

    # 仅收到相同头部时暂不推进，待正文确认变化后再推进到该条时间戳
    await monitor.update_latest_timestamp(header.format(ts="04:44:42.978"))
    assert monitor.latest_time == datetime(2026, 12, 22, 4, 44, 23, 303000)

    await monitor.update_latest_timestamp("开始执行第1/9次奇域挑战\r\n")
    await monitor.update_latest_timestamp("\r\n")
    assert monitor.latest_time == datetime(2026, 12, 22, 4, 44, 42, 978000)

    await monitor.update_latest_timestamp(header.format(ts="04:45:47.915"))
    await monitor.update_latest_timestamp("本次关卡结束\r\n")
    assert monitor.latest_time == datetime(2026, 12, 22, 4, 45, 47, 915000)


@pytest.mark.asyncio
async def test_multiline_same_header_dedup_and_body_shape_changes():
    """同头同正文（含内部空行和超长堆栈）保持去重；正文改行、变长、变短均推进。"""
    monitor = LogMonitor((1, 13), "%H:%M:%S.%f", _noop_callback)
    monitor.last_callback_time = datetime(2026, 12, 22, 4, 8, 0)
    await monitor.update_latest_timestamp("", if_init=True)

    header = "[{ts}] [ERR] BetterGenshinImpact.GameTask.TaskRunner\r\n"

    # 含内部空行的多行正文重复两次，不误推进
    for ts in ("04:08:10.000", "04:08:20.000"):
        await monitor.update_latest_timestamp(header.format(ts=ts))
        await monitor.update_latest_timestamp("执行异常\r\n")
        await monitor.update_latest_timestamp("\r\n")
        await monitor.update_latest_timestamp("   at InnerStep()\r\n")
        await monitor.update_latest_timestamp("\r\n")
    assert monitor.latest_time == datetime(2026, 12, 22, 4, 8, 10)

    # 两行堆栈重复不推进，改第二行、追加第三行、变短遇空行均推进
    err_header = "[{ts}] [ERR] BetterGenshinImpact.GameTask.AutoBoss\r\n"
    for ts in ("04:09:00.000", "04:09:10.000"):
        await monitor.update_latest_timestamp(err_header.format(ts=ts))
        await monitor.update_latest_timestamp("超时未找到征讨之花\r\n")
        await monitor.update_latest_timestamp("   at StepA()\r\n")
        await monitor.update_latest_timestamp("\r\n")
    assert monitor.latest_time == datetime(2026, 12, 22, 4, 9, 0)

    await monitor.update_latest_timestamp(err_header.format(ts="04:09:20.000"))
    await monitor.update_latest_timestamp("超时未找到征讨之花\r\n")
    assert monitor.latest_time == datetime(2026, 12, 22, 4, 9, 0)
    await monitor.update_latest_timestamp("   at StepB()\r\n")
    assert monitor.latest_time == datetime(2026, 12, 22, 4, 9, 20)

    await monitor.update_latest_timestamp(err_header.format(ts="04:09:30.000"))
    await monitor.update_latest_timestamp("超时未找到征讨之花\r\n")
    assert monitor.latest_time == datetime(2026, 12, 22, 4, 9, 20)
    await monitor.update_latest_timestamp("\r\n")
    assert monitor.latest_time == datetime(2026, 12, 22, 4, 9, 30)

    # 超长堆栈（>64 行，走流式摘要分支）：重复不推进，第 70 行变化时推进
    big_header = "[{ts}] [ERR] BigStack\r\n"
    frames = [f"   at Frame{i}()\r\n" for i in range(70)]
    for ts in ("04:10:00.000", "04:10:10.000"):
        await monitor.update_latest_timestamp(big_header.format(ts=ts))
        for frame in frames:
            await monitor.update_latest_timestamp(frame)
    monitor.finalize_latest_timestamp()
    assert monitor.latest_time == datetime(2026, 12, 22, 4, 10, 0)

    changed = [*frames[:-1], "   at Frame69_Changed()\r\n"]
    await monitor.update_latest_timestamp(big_header.format(ts="04:10:20.000"))
    for frame in changed:
        await monitor.update_latest_timestamp(frame)
    assert monitor.latest_time == datetime(2026, 12, 22, 4, 10, 20)


@pytest.mark.asyncio
async def test_single_line_dedup_and_except_logs():
    """单行去重、换行归一化、if_init 重置及 except_logs 过滤不破坏去重基线。"""
    single = LogMonitor((0, 19), "%Y-%m-%d %H:%M:%S", _noop_callback)
    single.last_callback_time = datetime(2026, 12, 22, 4, 0, 0)
    await single.update_latest_timestamp("", if_init=True)

    await single.update_latest_timestamp("2026-12-22 04:05:01 Waiting\r\n")
    await single.update_latest_timestamp("2026-12-22 04:05:10 Waiting\n")
    await single.update_latest_timestamp("2026-12-22 04:05:20 Waiting")
    assert single.latest_time == datetime(2026, 12, 22, 4, 5, 1)

    await single.update_latest_timestamp("2026-12-22 04:05:30 Entered\r\n")
    assert single.latest_time == datetime(2026, 12, 22, 4, 5, 30)

    # except_logs 命中头行或同头全部正文时，不推进也不覆盖上一条正文基线
    filtered = LogMonitor(
        (1, 13),
        "%H:%M:%S.%f",
        _noop_callback,
        except_logs=["Heartbeat", "heartbeat tick"],
    )
    filtered.last_callback_time = datetime(2026, 12, 22, 4, 10, 0)
    await filtered.update_latest_timestamp("", if_init=True)

    worker = "[{ts}] [INF] Worker\r\n"
    await filtered.update_latest_timestamp(worker.format(ts="04:10:00.000"))
    await filtered.update_latest_timestamp("stuck step\r\n")

    await filtered.update_latest_timestamp("[04:10:05.000] [INF] Heartbeat\r\n")
    await filtered.update_latest_timestamp("ping #1\r\n")
    await filtered.update_latest_timestamp(worker.format(ts="04:10:10.000"))
    await filtered.update_latest_timestamp("heartbeat tick 1\r\n")
    await filtered.update_latest_timestamp(worker.format(ts="04:10:15.000"))
    await filtered.update_latest_timestamp("stuck step\r\n")
    assert filtered.latest_time == datetime(2026, 12, 22, 4, 10, 0)

    await filtered.update_latest_timestamp(worker.format(ts="04:10:20.000"))
    await filtered.update_latest_timestamp("next step\r\n")
    assert filtered.latest_time == datetime(2026, 12, 22, 4, 10, 20)


@pytest.mark.asyncio
@pytest.mark.parametrize("monitor_cls", [LogMonitor, LogFlowMonitor])
async def test_monitor_file_multiline_progress_and_dedup(tmp_path, monitor_cls):
    """文件监控端到端：双行正文推进 latest_time，追加重复条目不推进且不重读历史。"""
    log_path = tmp_path / "bettergi.log"
    base = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
    t1 = base + timedelta(seconds=10)
    t2 = base + timedelta(seconds=70)
    t3 = base + timedelta(seconds=130)
    t4 = base + timedelta(seconds=190)

    header = "[{ts}] [INF] BetterGenshinImpact.Core.Script.Dependence.Log\r\n"

    def stamp_of(ts: datetime) -> str:
        return ts.strftime("%H:%M:%S.%f")[:-3]

    def entry_bytes(ts: datetime, body: str) -> bytes:
        return f"{header.format(ts=stamp_of(ts))}{body}\r\n\r\n".encode("utf-8")

    t1_marker = f"[{stamp_of(t1)}]"
    t4_marker = f"[{stamp_of(t4)}]"
    log_path.write_bytes(
        entry_bytes(t1, "开始执行第1/9次奇域挑战")
        + entry_bytes(t2, "等待本次关卡结束...")
        + entry_bytes(t3, "本次关卡结束")
    )

    saw_t3 = asyncio.Event()
    saw_t4 = asyncio.Event()
    observed: list[tuple[list[str], datetime]] = []

    async def on_log(lines: list[str], latest_time: datetime) -> None:
        observed.append((list(lines), latest_time))
        if any(line.strip() == "本次关卡结束" for line in lines):
            saw_t3.set()
        if any(line.startswith(t4_marker) for line in lines) and (
            sum(line.strip() == "本次关卡结束" for line in lines) >= 2
        ):
            saw_t4.set()

    monitor = monitor_cls((1, 13), "%H:%M:%S.%f", on_log)
    await monitor.start_monitor_file(lambda: log_path, base)
    try:
        await asyncio.wait_for(saw_t3.wait(), timeout=5)
        assert not saw_t4.is_set()
        assert observed[-1][1] == t3

        with log_path.open("ab") as handle:
            handle.write(entry_bytes(t4, "本次关卡结束"))
        await asyncio.wait_for(saw_t4.wait(), timeout=5)

        final_lines, final_time = observed[-1]
        assert final_time == t3
        assert sum(line.startswith(t1_marker) for line in final_lines) == 1
        assert sum(line.startswith(t4_marker) for line in final_lines) == 1
    finally:
        await monitor.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("monitor_cls", [LogMonitor, LogFlowMonitor])
async def test_monitor_file_chunked_writes_and_unterminated_final_line(
    tmp_path, monitor_cls
):
    """跨块半行重复正文不误推进；未换行末行 DONE 实时可见且 stop() 结算其时间。"""
    base = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
    t1 = base + timedelta(seconds=10)
    t2 = base + timedelta(seconds=20)
    t3 = base + timedelta(seconds=30)
    s1, s2, s3 = (t.strftime("%H:%M:%S.%f")[:-3] for t in (t1, t2, t3))

    # 分块写入重复的 UTF-8 中文正文：不得误推进或破坏去重基线
    chunk_path = tmp_path / "chunked.log"
    body_dup = "你好abc\r\n".encode("utf-8")
    chunk_path.write_bytes(f"[{s1}] [INF] Worker\r\n".encode("utf-8") + body_dup)

    log_contents: list[str] = []
    monitor = monitor_cls((1, 13), "%H:%M:%S.%f", _noop_callback)
    monitor.last_callback_time = base
    await monitor.update_latest_timestamp("", if_init=True)

    async def poll(offset: int, started: bool) -> tuple[int, bool]:
        if isinstance(monitor, LogFlowMonitor):
            new_off, new_started, err = await monitor._consume_stream_lines(
                chunk_path, offset, log_contents, started, base
            )
        else:
            new_off, new_started, err = await monitor._consume_new_lines(
                chunk_path, offset, log_contents, started, base
            )
        assert err is None
        return new_off, new_started

    offset, started = await poll(0, False)
    assert monitor.latest_time == t1

    with chunk_path.open("ab") as handle:
        handle.write(f"[{s2}] [INF] Worker\r\n".encode("utf-8") + body_dup[:2])
    offset, started = await poll(offset, started)
    assert monitor.latest_time == t1

    with chunk_path.open("ab") as handle:
        handle.write(
            body_dup[2:] + f"[{s3}] [INF] Worker\r\n".encode("utf-8") + body_dup
        )
    offset, started = await poll(offset, started)
    assert monitor.latest_time == t1

    # 未换行末行 DONE 必须在 stop() 前就出现在回调中，且 stop() 后结算时间戳
    done_path = tmp_path / "done.log"
    done_path.write_bytes(f"[{s1}] [INF] start\r\n[{s2}] [INF] DONE".encode("utf-8"))
    saw_done = asyncio.Event()
    observed: list[tuple[list[str], datetime]] = []

    async def on_log(lines: list[str], latest_time: datetime) -> None:
        observed.append((list(lines), latest_time))
        if any("DONE" in line for line in lines):
            saw_done.set()

    live = monitor_cls((1, 13), "%H:%M:%S.%f", on_log)
    await live.start_monitor_file(lambda: done_path, base)
    try:
        await asyncio.wait_for(saw_done.wait(), timeout=5)
    finally:
        await live.stop()
    assert observed[-1][1] == t2


@pytest.mark.asyncio
@pytest.mark.parametrize("monitor_cls", [LogMonitor, LogFlowMonitor])
async def test_monitor_file_stop_and_rollover_finalize_tail(tmp_path, monitor_cls):
    """stop() 结算末条较短正文；日期切换完整排空未换行重复尾行且不误推进。"""
    base = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
    t1 = base + timedelta(seconds=1)
    t2 = base + timedelta(seconds=2)
    t3 = base + timedelta(seconds=3)
    s1, s2, s3 = (t.strftime("%H:%M:%S.%f")[:-3] for t in (t1, t2, t3))

    # 场景 1：stop() 结算无空行结尾的较短多行正文
    shorter = tmp_path / "shorter.log"
    shorter.write_bytes(
        (f"[{s1}] [ERR] Worker\r\nA\r\nB\r\n\r\n[{s2}] [ERR] Worker\r\nA\r\n").encode(
            "utf-8"
        )
    )
    saw_s2 = asyncio.Event()
    times_1: list[datetime] = []

    async def on_log_1(lines: list[str], latest_time: datetime) -> None:
        times_1.append(latest_time)
        if any(line.startswith(f"[{s2}]") for line in lines):
            saw_s2.set()

    m1 = monitor_cls((1, 13), "%H:%M:%S.%f", on_log_1)
    await m1.start_monitor_file(lambda: shorter, base)
    try:
        await asyncio.wait_for(saw_s2.wait(), timeout=5)
        assert times_1[-1] == t1
    finally:
        await m1.stop()
    assert times_1[-1] == t2

    # 场景 2：日期路径切换时旧文件末尾未换行重复正文不丢失、不误推进
    day1 = tmp_path / "day1.log"
    day2 = tmp_path / "day2.log"
    day1.write_bytes(
        f"[{s1}] [INF] Worker\r\nA\r\n[{s2}] [INF] Worker\r\nA".encode("utf-8")
    )
    day2.write_bytes(f"[{s3}] [INF] Worker\r\nA\r\n".encode("utf-8"))
    target = day1
    saw_day1 = asyncio.Event()
    saw_day2 = asyncio.Event()
    observed_2: list[tuple[list[str], datetime]] = []

    async def on_log_2(lines: list[str], latest_time: datetime) -> None:
        observed_2.append((list(lines), latest_time))
        if any(line.startswith(f"[{s2}]") for line in lines):
            saw_day1.set()
        if any(line.startswith(f"[{s3}]") for line in lines) and (
            sum(line.strip() == "A" for line in lines) >= 3
        ):
            saw_day2.set()

    m2 = monitor_cls((1, 13), "%H:%M:%S.%f", on_log_2)
    await m2.start_monitor_file(lambda: target, base)
    try:
        await asyncio.wait_for(saw_day1.wait(), timeout=5)
        target = day2
        await asyncio.wait_for(saw_day2.wait(), timeout=5)
    finally:
        await m2.stop()
    assert observed_2[-1][1] == t1


@pytest.mark.asyncio
@pytest.mark.parametrize("monitor_cls", [LogMonitor, LogFlowMonitor])
async def test_monitor_process_eof_finalizes_shorter_multiline_body(monitor_cls):
    """进程流结束时，末条较短多行正文在 EOF 最终回调前完成结算。"""
    base = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
    t1 = base + timedelta(seconds=1)
    t2 = base + timedelta(seconds=120)
    s1, s2 = (t.strftime("%H:%M:%S.%f")[:-3] for t in (t1, t2))

    stream = asyncio.StreamReader()
    stream.feed_data(
        (
            f"[{s1}] [ERR] Worker\r\n执行失败\r\n   at StepA()\r\n\r\n"
            f"[{s2}] [ERR] Worker\r\n执行失败\r\n"
        ).encode("utf-8")
    )
    stream.feed_eof()

    observed_times: list[datetime] = []

    async def on_log(_lines: list[str], latest_time: datetime) -> None:
        observed_times.append(latest_time)

    monitor = monitor_cls((1, 13), "%H:%M:%S.%f", on_log)
    await monitor.monitor_process(_FakeProcess(stream), "stdout")
    assert observed_times[-1] == t2


@pytest.mark.asyncio
@pytest.mark.parametrize("monitor_cls", [LogMonitor, LogFlowMonitor])
async def test_line_hook_dropped_body_still_propagates_latest_time(
    tmp_path, monitor_cls
):
    """正文行被 line_hook 丢弃（log_contents 完全不变）时，推进后的 latest_time 仍须回调。"""
    log_path = tmp_path / "hooked.log"
    base = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
    t1 = base + timedelta(seconds=10)
    t2 = base + timedelta(seconds=40)
    s1, s2 = (t.strftime("%H:%M:%S.%f")[:-3] for t in (t1, t2))

    log_path.write_bytes(
        (
            f"[{s1}] [INF] Worker\r\nvisible step 1\r\n\r\n[{s2}] [INF] Worker\r\n"
        ).encode("utf-8")
    )

    saw_t2_header = asyncio.Event()
    saw_t2_time = asyncio.Event()
    observed: list[tuple[list[str], datetime]] = []

    async def on_log(lines: list[str], latest_time: datetime) -> None:
        observed.append((list(lines), latest_time))
        if any(line.startswith(f"[{s2}]") for line in lines):
            saw_t2_header.set()
        if latest_time == t2:
            saw_t2_time.set()

    monitor = monitor_cls(
        (1, 13),
        "%H:%M:%S.%f",
        on_log,
        line_hook=lambda line: None if "noisy progress" in line else line,
    )
    await monitor.start_monitor_file(lambda: log_path, base)
    try:
        await asyncio.wait_for(saw_t2_header.wait(), timeout=5)
        lines_before, time_before = observed[-1]
        assert time_before == t1

        with log_path.open("ab") as handle:
            handle.write(b"noisy progress step 2\r\n")
        await asyncio.wait_for(saw_t2_time.wait(), timeout=5)
        lines_after, time_after = observed[-1]
        assert lines_after == lines_before
        assert time_after == t2
    finally:
        await monitor.stop()
