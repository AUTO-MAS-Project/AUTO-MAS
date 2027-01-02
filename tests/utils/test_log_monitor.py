"""LogMonitor / LogFlowMonitor 多行日志时间戳活跃度跟踪回归测试。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

import pytest

from app.utils.common.log.flow_monitor import LogFlowMonitor
from app.utils.common.log.monitor import LogMonitor
from app.utils.common.log_flow.analysis import analyze_logs
from app.utils.common.log_flow.contracts import LineRule
from app.utils.common.log_flow.declaration import SimpleFlowDeclaration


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

    # 两行堆栈重复不推进，改第二行、变短遇空行均推进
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
@pytest.mark.parametrize(
    ("monitor_cls", "with_raw"),
    [(LogMonitor, False), (LogFlowMonitor, False), (LogFlowMonitor, True)],
)
async def test_unterminated_changed_header_updates_live_while_ambiguous_chunks_wait(
    tmp_path, monitor_cls, with_raw
):
    """未换行但已可解析且换头的短末行须在运行中立即刷新时间；不确定半行继续等待补全。"""
    base = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
    t1 = base + timedelta(seconds=10)
    t2 = base + timedelta(seconds=20)
    t3 = base + timedelta(seconds=361)
    t4 = base + timedelta(seconds=380)
    s1, s2, s3, s4 = (t.strftime("%H:%M:%S.%f")[:-3] for t in (t1, t2, t3, t4))

    # 1. 不确定的跨块半行正文与相同头前缀不得误推进
    chunk_path = tmp_path / "chunked.log"
    body_dup = "你好abc\r\n".encode("utf-8")
    chunk_path.write_bytes(f"[{s1}] [ERR] OldStep\r\n".encode("utf-8") + body_dup)

    log_contents: list[str] = []
    raw_lines: list[str] = []
    monitor = (
        monitor_cls(
            (1, 13), "%H:%M:%S.%f", _noop_callback, on_raw_line=raw_lines.append
        )
        if with_raw
        else monitor_cls((1, 13), "%H:%M:%S.%f", _noop_callback)
    )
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

    # 相同头部的未写完前缀（OldSt）仍不确定，必须等待补全
    with chunk_path.open("ab") as handle:
        handle.write(f"[{s2}] [ERR] OldSt".encode("utf-8"))
    offset, started = await poll(offset, started)
    assert monitor.latest_time == t1

    # 补全头部与半个 UTF-8 字符的重复正文，仍不得推进
    with chunk_path.open("ab") as handle:
        handle.write(b"ep\r\n" + body_dup[:2])
    offset, started = await poll(offset, started)
    assert monitor.latest_time == t1

    with chunk_path.open("ab") as handle:
        handle.write(body_dup[2:])
    offset, started = await poll(offset, started)
    assert monitor.latest_time == t1

    # 2. 真实文件轮询：写入无 LF 的新头部 `[s3] [INF] NewStep`，必须在 stop() 前即时刷新 latest_time
    live_path = tmp_path / "live_unterminated.log"
    live_path.write_bytes(f"[{s1}] [ERR] OldStep\r\nerror detail\r\n".encode("utf-8"))
    saw_initial = asyncio.Event()
    saw_t3_live = asyncio.Event()
    observed: list[tuple[list[str], datetime]] = []

    async def on_log(lines: list[str], latest_time: datetime) -> None:
        observed.append((list(lines), latest_time))
        if any("error detail" in line for line in lines):
            saw_initial.set()
        if latest_time == t3:
            saw_t3_live.set()

    live = (
        monitor_cls((1, 13), "%H:%M:%S.%f", on_log, on_raw_line=lambda _: None)
        if with_raw
        else monitor_cls((1, 13), "%H:%M:%S.%f", on_log)
    )
    await live.start_monitor_file(lambda: live_path, base)
    try:
        await asyncio.wait_for(saw_initial.wait(), timeout=5)
        assert observed[-1][1] == t1

        with live_path.open("ab") as handle:
            handle.write(f"[{s3}] [INF] NewStep".encode("utf-8"))
        await asyncio.wait_for(saw_t3_live.wait(), timeout=5)
        assert observed[-1][1] == t3

        # 随后追加同头前缀的未完成半行 `[s4] [INF] NewSt`，不应误推进到 t4
        with live_path.open("ab") as handle:
            handle.write(f"\r\n[{s4}] [INF] NewSt".encode("utf-8"))
        await asyncio.sleep(1.2)
        assert observed[-1][1] == t3
    finally:
        await live.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("monitor_cls", [LogMonitor, LogFlowMonitor])
async def test_oversized_physical_line_fingerprint_is_chunk_boundary_invariant(
    tmp_path, monitor_cls
):
    """超过 64 KiB 的单行正文：整行写入与分块写入指纹一致，仅末字节变化也能检出。"""
    log_path = tmp_path / "oversized.log"
    base = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
    t1 = base + timedelta(seconds=1)
    t2 = base + timedelta(seconds=2)
    t3 = base + timedelta(seconds=3)
    s1, s2, s3 = (t.strftime("%H:%M:%S.%f")[:-3] for t in (t1, t2, t3))

    body_x = b"a" * 65536 + b"x"
    body_y = b"a" * 65536 + b"y"
    log_path.write_bytes(f"[{s1}] [INF] Worker\r\n".encode("utf-8") + body_x + b"\r\n")

    log_contents: list[str] = []
    monitor = monitor_cls((1, 13), "%H:%M:%S.%f", _noop_callback)
    monitor.last_callback_time = base
    await monitor.update_latest_timestamp("", if_init=True)

    async def poll(offset: int, started: bool) -> tuple[int, bool]:
        if isinstance(monitor, LogFlowMonitor):
            new_off, new_started, err = await monitor._consume_stream_lines(
                log_path, offset, log_contents, started, base
            )
        else:
            new_off, new_started, err = await monitor._consume_new_lines(
                log_path, offset, log_contents, started, base
            )
        assert err is None
        return new_off, new_started

    # 第 1 条：65,537 字节整行写入
    offset, started = await poll(0, False)
    assert monitor.latest_time == t1

    # 第 2 条：完全相同的 65,537 字节拆成两轮写入，不得误推进
    with log_path.open("ab") as handle:
        handle.write(f"[{s2}] [INF] Worker\r\n".encode("utf-8") + body_x[:30000])
    offset, started = await poll(offset, started)
    assert monitor.latest_time == t1

    with log_path.open("ab") as handle:
        handle.write(body_x[30000:] + b"\r\n")
    offset, started = await poll(offset, started)
    assert monitor.latest_time == t1

    # 第 3 条：同样拆成两轮写入，仅第 65,537 字节由 x 改为 y，补齐后必须推进到 t3
    with log_path.open("ab") as handle:
        handle.write(f"[{s3}] [INF] Worker\r\n".encode("utf-8") + body_y[:30000])
    offset, started = await poll(offset, started)
    assert monitor.latest_time == t1

    with log_path.open("ab") as handle:
        handle.write(body_y[30000:] + b"\r\n")
    offset, started = await poll(offset, started)
    assert monitor.latest_time == t3

    # 第 4 条：超过 64 KiB 的单行尾部含 except_logs（整写与跨块拆分），均须正常排除不推进
    t4 = base + timedelta(seconds=4)
    t5 = base + timedelta(seconds=5)
    s4, s5 = (t.strftime("%H:%M:%S.%f")[:-3] for t in (t4, t5))
    exc_path = tmp_path / "oversized_except.log"
    exc_path.write_bytes(f"[{s1}] [INF] Worker\r\n".encode("utf-8"))
    exc_buf: list[str] = []
    exc_mon = monitor_cls(
        (1, 13), "%H:%M:%S.%f", _noop_callback, except_logs=["Heartbeat"]
    )
    exc_mon.last_callback_time = base
    await exc_mon.update_latest_timestamp("", if_init=True)
    exc_off, exc_started = await _poll_file_once(
        exc_mon, exc_path, 0, False, exc_buf, base
    )
    assert exc_mon.latest_time == t1

    long_hb_whole = f"[{s4}] [INF] ".encode("utf-8") + b"a" * 66000 + b"Heartbeat\r\n"
    with exc_path.open("ab") as handle:
        handle.write(long_hb_whole)
    exc_off, exc_started = await _poll_file_once(
        exc_mon, exc_path, exc_off, exc_started, exc_buf, base
    )
    assert exc_mon.latest_time == t1

    long_hb_split = f"[{s5}] [INF] ".encode("utf-8") + b"a" * 66000 + b"Heartbeat\r\n"
    split_at = len(long_hb_split) - len(b"beat\r\n")
    with exc_path.open("ab") as handle:
        handle.write(long_hb_split[:split_at])
    exc_off, exc_started = await _poll_file_once(
        exc_mon, exc_path, exc_off, exc_started, exc_buf, base
    )
    with exc_path.open("ab") as handle:
        handle.write(long_hb_split[split_at:])
    exc_off, exc_started = await _poll_file_once(
        exc_mon, exc_path, exc_off, exc_started, exc_buf, base
    )
    assert exc_mon.latest_time == t1


@pytest.mark.asyncio
async def test_temporary_path_switch_and_revisit_preserves_incomplete_raw_line(
    tmp_path,
):
    """写半行 → 临时切换到新日期路径 → 回访旧路径补齐时，原始订阅与解析只收到完整行。"""
    day1 = tmp_path / "log-day1.log"
    day2 = tmp_path / "log-day2.log"
    base = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
    t1 = base + timedelta(seconds=1)
    t2 = base + timedelta(seconds=2)
    s1 = t1.strftime("%Y-%m-%d %H:%M:%S")
    s2 = t2.strftime("%Y-%m-%d %H:%M:%S")

    day1.write_bytes(f"{s1} done:first\n{s2} done:par".encode("utf-8"))
    day2.write_bytes(b"")

    current_target = day1
    saw_first = asyncio.Event()
    visited_day2 = asyncio.Event()
    saw_complete = asyncio.Event()
    raw_lines: list[str] = []

    def resolve_path():
        if current_target == day2:
            visited_day2.set()
        return current_target

    async def on_log(lines: list[str], _latest_time: datetime) -> None:
        if any("done:first" in line for line in lines):
            saw_first.set()
        if any("done:partial" in line for line in lines):
            saw_complete.set()

    monitor = LogFlowMonitor((0, 19), "%Y-%m-%d %H:%M:%S", on_log)
    declaration = SimpleFlowDeclaration(
        rules=(LineRule(match="done:", extract=r"$(done:(\w+))", node_type="普通"),)
    )
    async with analyze_logs(declaration, monitor=monitor) as flow:
        # analyze_logs 会串连 monitor.on_raw_line，外层也用列表镜像核对原始行不分裂
        chained = monitor.on_raw_line
        assert chained is not None

        def tee_raw(line: str) -> None:
            raw_lines.append(line)
            chained(line)

        monitor.on_raw_line = tee_raw
        await monitor.start_monitor_file(resolve_path, base)
        try:
            await asyncio.wait_for(saw_first.wait(), timeout=5)
            assert raw_lines == [f"{s1} done:first\n"]

            current_target = day2
            await asyncio.wait_for(visited_day2.wait(), timeout=5)
            await asyncio.sleep(0.2)
            # 非最终切换不得把未闭合的 done:par 提前拆出
            assert raw_lines == [f"{s1} done:first\n"]

            current_target = day1
            with day1.open("ab") as handle:
                handle.write(b"tial\n")
            await asyncio.wait_for(saw_complete.wait(), timeout=5)
        finally:
            await monitor.stop()

    assert raw_lines == [f"{s1} done:first\n", f"{s2} done:partial\n"]
    observation = flow._observation
    assert observation is not None
    assert [node.text for node in observation.snapshot()] == ["first", "partial"]


@pytest.mark.asyncio
@pytest.mark.parametrize("monitor_cls", [LogMonitor, LogFlowMonitor])
async def test_monitor_file_stop_finalizes_state_without_overwriting_decided_verdict(
    tmp_path, monitor_cls
):
    """消费者因卡死置位终止事件后调用 stop()：监控器完成末轮结算，但不覆盖已决异常状态。"""
    log_path = tmp_path / "stop_verdict.log"
    base = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
    t1 = base + timedelta(seconds=1)
    t2 = base + timedelta(seconds=310)
    s1, s2 = (t.strftime("%H:%M:%S.%f")[:-3] for t in (t1, t2))

    # 同头正文由 A+B 缩短为 A（带 LF，无后续头行或空行）
    log_path.write_bytes(
        (f"[{s1}] [ERR] Worker\r\nA\r\nB\r\n\r\n[{s2}] [ERR] Worker\r\nA\r\n").encode(
            "utf-8"
        )
    )

    terminated = asyncio.Event()
    status = "正常运行中"

    async def consumer_check_log(lines: list[str], latest_time: datetime) -> None:
        nonlocal status
        log = "".join(lines)
        # 模拟 BetterGI check_log（无终态锁存）：若 stop() 重入回调并送入 t2，会把已决卡死改回正常运行中
        if (
            "[ERR]" in log
            and latest_time == t1
            and any(line.startswith(f"[{s2}]") for line in lines)
        ):
            status = "出现 [ERR] 后 5 分钟无进展"
            terminated.set()
        else:
            status = "正常运行中"

    monitor = monitor_cls((1, 13), "%H:%M:%S.%f", consumer_check_log)
    await monitor.start_monitor_file(lambda: log_path, base)
    await asyncio.wait_for(terminated.wait(), timeout=5)
    assert status == "出现 [ERR] 后 5 分钟无进展"

    await monitor.stop()
    # 监控器自身的末轮状态与日志收尾保留，而消费端已决终态不被改写
    assert monitor.latest_time == t2
    assert len(monitor.log_contents) == 6
    assert status == "出现 [ERR] 后 5 分钟无进展"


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


async def _poll_file_once(
    monitor: LogMonitor,
    path,
    offset: int,
    started: bool,
    log_contents: list[str],
    base: datetime,
) -> tuple[int, bool]:
    if isinstance(monitor, LogFlowMonitor):
        new_off, new_started, err = await monitor._consume_stream_lines(
            path, offset, log_contents, started, base
        )
    else:
        new_off, new_started, err = await monitor._consume_new_lines(
            path, offset, log_contents, started, base
        )
    assert err is None
    return new_off, new_started


@pytest.mark.asyncio
@pytest.mark.parametrize("monitor_cls", [LogMonitor, LogFlowMonitor])
async def test_monitor_file_blank_line_shortening_and_slow_duplicate_dedup(
    tmp_path, monitor_cls
):
    """文件入口完整空行首轮即推进；同头重复正文跨多轮缓慢补齐不得误推进。"""
    log_path = tmp_path / "shortened.log"
    base = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
    t1 = base + timedelta(seconds=1)
    t2 = base + timedelta(seconds=361)
    t3 = base + timedelta(seconds=370)
    t4 = base + timedelta(seconds=425)
    s1, s2, s3, s4 = (t.strftime("%H:%M:%S.%f")[:-3] for t in (t1, t2, t3, t4))

    # 1. 带结尾空行的缩短正文：首次包含 s2 完整记录的回调就必须是 t2
    log_path.write_bytes(
        (
            f"[{s1}] [ERR] Worker\r\nA\r\nB\r\n\r\n[{s2}] [ERR] Worker\r\nA\r\n\r\n"
        ).encode("utf-8")
    )

    saw_s2_first = asyncio.Event()
    saw_s4_first = asyncio.Event()
    saw_s4_complete = asyncio.Event()
    first_s2_time: datetime | None = None
    observed_after_s3: list[datetime] = []

    async def on_log(lines: list[str], latest_time: datetime) -> None:
        nonlocal first_s2_time
        if first_s2_time is None and any(line.startswith(f"[{s2}]") for line in lines):
            first_s2_time = latest_time
            saw_s2_first.set()
        if any(line.startswith(f"[{s3}]") for line in lines):
            observed_after_s3.append(latest_time)
        if any(line.startswith(f"[{s4}]") for line in lines):
            saw_s4_first.set()
        if sum(line.strip() == "Y" for line in lines) >= 2:
            saw_s4_complete.set()

    monitor = monitor_cls((1, 13), "%H:%M:%S.%f", on_log)
    await monitor.start_monitor_file(lambda: log_path, base)
    try:
        await asyncio.wait_for(saw_s2_first.wait(), timeout=3)
        assert first_s2_time == t2

        # 2. 同头重复正文（X + Y）在 X 后静默超过 3 轮再补 Y：全程保持去重，不得误推进到 t4
        with log_path.open("ab") as handle:
            handle.write(
                (
                    f"[{s3}] [ERR] Worker\r\nX\r\nY\r\n[{s4}] [ERR] Worker\r\nX\r\n"
                ).encode("utf-8")
            )
        await asyncio.wait_for(saw_s4_first.wait(), timeout=5)
        await asyncio.sleep(3.2)
        with log_path.open("ab") as handle:
            handle.write(b"Y\r\n")
        await asyncio.wait_for(saw_s4_complete.wait(), timeout=5)
        assert observed_after_s3 and all(t == t3 for t in observed_after_s3)
    finally:
        await monitor.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("monitor_cls", "with_raw"),
    [(LogMonitor, False), (LogFlowMonitor, False), (LogFlowMonitor, True)],
)
async def test_unterminated_header_gbk_and_except_logs_consistency(
    tmp_path, monitor_cls, with_raw
):
    """未闭合行预判对 GBK（含跨编码歧义前缀）与 except_logs 均不产生虚假进展，且不重复刷微秒。"""
    base = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
    t1 = base + timedelta(seconds=1)
    t2 = base + timedelta(seconds=61)
    t3 = base + timedelta(seconds=121)
    t4 = base + timedelta(seconds=181)
    s1, s2, s3, s4 = (t.strftime("%H:%M:%S.%f")[:-3] for t in (t1, t2, t3, t4))

    def make_monitor(
        ts_range=(1, 13),
        ts_fmt="%H:%M:%S.%f",
        except_logs: list[str] | None = None,
    ):
        return (
            monitor_cls(
                ts_range,
                ts_fmt,
                _noop_callback,
                except_logs=except_logs,
                on_raw_line=lambda _: None,
            )
            if with_raw
            else monitor_cls(ts_range, ts_fmt, _noop_callback, except_logs=except_logs)
        )

    # 1. GBK 重复记录（含「录」GBK 字节 C2 BC 同时为合法 UTF-8 的歧义拆写）不误推进；换头立即推进
    gbk_path = tmp_path / "gbk.log"
    gbk_path.write_bytes(f"[{s1}] [ERR] 录制旧记录\r\n".encode("gbk"))
    gbk_mon = make_monitor()
    gbk_mon.last_callback_time = base
    await gbk_mon.update_latest_timestamp("", if_init=True)
    buf: list[str] = []

    offset, started = await _poll_file_once(gbk_mon, gbk_path, 0, False, buf, base)
    assert gbk_mon.latest_time == t1

    with gbk_path.open("ab") as handle:
        handle.write(f"[{s2}] [ERR] 录".encode("gbk"))
    offset, started = await _poll_file_once(
        gbk_mon, gbk_path, offset, started, buf, base
    )
    assert gbk_mon.latest_time == t1

    with gbk_path.open("ab") as handle:
        handle.write("制旧记录".encode("gbk"))
    offset, started = await _poll_file_once(
        gbk_mon, gbk_path, offset, started, buf, base
    )
    assert gbk_mon.latest_time == t1

    with gbk_path.open("ab") as handle:
        handle.write(b"\r\n")
    offset, started = await _poll_file_once(
        gbk_mon, gbk_path, offset, started, buf, base
    )
    assert gbk_mon.latest_time == t1

    with gbk_path.open("ab") as handle:
        handle.write(f"[{s3}] [INF] 新步骤".encode("gbk"))
    offset, started = await _poll_file_once(
        gbk_mon, gbk_path, offset, started, buf, base
    )
    assert gbk_mon.latest_time == t3

    # 2. 配置 except_logs 时，拆分写入的心跳全程不推进
    exc_path = tmp_path / "except_split.log"
    exc_path.write_bytes(f"[{s1}] [ERR] OldStep\r\n".encode("utf-8"))
    exc_mon = make_monitor(except_logs=["Heartbeat"])
    exc_mon.last_callback_time = base
    await exc_mon.update_latest_timestamp("", if_init=True)
    exc_buf: list[str] = []

    offset, started = await _poll_file_once(exc_mon, exc_path, 0, False, exc_buf, base)
    assert exc_mon.latest_time == t1

    with exc_path.open("ab") as handle:
        handle.write(f"[{s4}] [INF] Keepalive".encode("utf-8"))
    offset, started = await _poll_file_once(
        exc_mon, exc_path, offset, started, exc_buf, base
    )
    assert exc_mon.latest_time == t1

    with exc_path.open("ab") as handle:
        handle.write(b" Heartbeat\r\n")
    offset, started = await _poll_file_once(
        exc_mon, exc_path, offset, started, exc_buf, base
    )
    assert exc_mon.latest_time == t1

    # 3. 秒级格式（无 %f）的未换行新头停止写入后，重复轮询不得因 last_callback_time 微秒变化而反复刷新
    sec_path = tmp_path / "sec_precision.log"
    sec_start = base.strftime("%Y-%m-%d %H:%M:%S")
    sec_new = t2.strftime("%Y-%m-%d %H:%M:%S")
    sec_path.write_bytes(f"{sec_start} OldStep\n{sec_new} NewStep".encode("utf-8"))
    sec_mon = make_monitor(ts_range=(0, 19), ts_fmt="%Y-%m-%d %H:%M:%S")
    sec_mon.last_callback_time = base.replace(microsecond=111111)
    await sec_mon.update_latest_timestamp("", if_init=True)
    sec_buf: list[str] = []

    offset, started = await _poll_file_once(
        sec_mon, sec_path, 0, False, sec_buf, base - timedelta(seconds=5)
    )
    first_precommitted = sec_mon.latest_time
    assert first_precommitted.replace(microsecond=0) == t2

    sec_mon.last_callback_time = base.replace(microsecond=999999)
    await _poll_file_once(
        sec_mon, sec_path, offset, started, sec_buf, base - timedelta(seconds=5)
    )
    assert sec_mon.latest_time == first_precommitted


@pytest.mark.asyncio
async def test_flow_monitor_raw_subscription_delivers_tail_to_callback_on_stop(
    tmp_path,
):
    """订阅原始行时，stop() 前最后写入的尾部日志仍须到达回调。"""
    log_path = tmp_path / "zzzod_tail.log"
    base = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
    t1 = base + timedelta(seconds=1)
    t2 = base + timedelta(seconds=2)
    s1 = t1.strftime("%Y-%m-%d %H:%M:%S")
    s2 = t2.strftime("%Y-%m-%d %H:%M:%S")

    log_path.write_bytes(f"{s1} done:start\n".encode("utf-8"))
    saw_start = asyncio.Event()
    raw_lines: list[str] = []
    delivered_snapshots: list[list[str]] = []

    async def on_log(lines: list[str], _latest_time: datetime) -> None:
        delivered_snapshots.append(list(lines))
        if any("done:start" in line for line in lines):
            saw_start.set()

    monitor = LogFlowMonitor(
        (0, 19), "%Y-%m-%d %H:%M:%S", on_log, on_raw_line=raw_lines.append
    )
    await monitor.start_monitor_file(lambda: log_path, base)
    try:
        await asyncio.wait_for(saw_start.wait(), timeout=5)
        with log_path.open("ab") as handle:
            handle.write(f"{s2} done:tail_summary\n".encode("utf-8"))
    finally:
        await monitor.stop()

    assert any("done:tail_summary" in line for line in raw_lines)
    assert any("done:tail_summary" in line for line in delivered_snapshots[-1])


@pytest.mark.asyncio
async def test_log_monitor_switch_to_missing_file_then_stop_does_not_reread_old_file(
    tmp_path,
):
    """LogMonitor 跨日切往尚未创建的新文件即 stop()，不得按旧 inode 从 0 重读旧文件。"""
    day1 = tmp_path / "log-day1.log"
    day2 = tmp_path / "log-day2.log"
    base = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
    t_old = base + timedelta(seconds=1)
    t_run = base + timedelta(seconds=2)
    s_old = t_old.strftime("%Y-%m-%d %H:%M:%S")
    s_run = t_run.strftime("%Y-%m-%d %H:%M:%S")

    pre_run = f"{s_old} pre_run_history\n".encode("utf-8")
    day1.write_bytes(pre_run + f"{s_run} current_run_line\n".encode("utf-8"))

    target = day1
    saw_current = asyncio.Event()
    switched_to_day2 = asyncio.Event()
    day2_missing_polled = asyncio.Event()

    def resolve_path():
        if target == day2:
            switched_to_day2.set()
        return target

    async def on_log(lines: list[str], _latest_time: datetime) -> None:
        if any("current_run_line" in line for line in lines):
            saw_current.set()
        if switched_to_day2.is_set():
            day2_missing_polled.set()

    monitor = LogMonitor((0, 19), "%Y-%m-%d %H:%M:%S", on_log)
    await monitor.start_monitor_file(resolve_path, base, initial_offset=len(pre_run))
    try:
        await asyncio.wait_for(saw_current.wait(), timeout=5)
        target = day2
        await asyncio.wait_for(day2_missing_polled.wait(), timeout=5)
    finally:
        await monitor.stop()

    assert monitor.log_contents == [f"{s_run} current_run_line\n"]
