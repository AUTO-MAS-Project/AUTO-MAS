"""用真实文件和进程守住实时可见、尾部冲刷及超时释放。"""

import asyncio
import json
import os
import shutil
import sys
from datetime import datetime, timedelta
from pathlib import Path

import aiofiles
import psutil
import pytest
from auto_mas_core.log_flow import SubmitResult

from app.models.task import TaskUserItem
from app.utils.common.log.flow_file import FlowFileSource
from app.utils.common.log.flow_monitor import LogFlowMonitor as LogMonitor
from app.utils.common.log_flow.analysis import analyze_logs
from app.utils.common.log_flow.contracts import (
    MAX_FRAME_BYTES,
    MAX_NATIVE_PENDING_RECORDS,
    MAX_NODE_FRAMES,
    FileInput,
    FunctionRef,
    LineRule,
    PipelineSpec,
    ProcessorFactorySpec,
    ReportedRecord,
    TextRecord,
    WindowRule,
    WithdrawnRecord,
    WorkerFactorySpec,
    WorkerPluginPackage,
    encode_input,
    encode_observed,
    encode_start,
    withdrawal_reserve,
)
from app.utils.common.log_flow.declaration import (
    GeneralFlowDeclaration,
    SimpleFlowDeclaration,
)
from app.utils.common.log_flow.observation import (
    InvalidObservationCursor,
    Node,
    NodeAttribute,
    NodeObservation,
    ObservationCursor,
    ReportEntry,
)
from app.utils.common.log_flow.report import render_node_details
from app.utils.common.log_flow.session import LogFlowSession, SessionOpenError

WORKER_TEST_TIMEOUT = 10


def append(path: Path, text: str) -> None:
    with path.open("a", encoding="utf-8") as file:
        file.write(text)


def pipeline(path: Path, *, match: str = "done:") -> PipelineSpec:
    return PipelineSpec(
        file=FileInput(path=str(path)),
        rules=(LineRule(match=match, extract=r"$(done:(\d+))", node_type="success"),),
    )


async def wait_for_first_node(session: LogFlowSession) -> None:
    async with asyncio.timeout(5):
        while not session.snapshot():
            await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_declared_preprocessor_makes_rich_text_available_to_report():
    declaration = SimpleFlowDeclaration(
        rules=(LineRule(match="^失败: ", extract=r"$(失败: (.+))", node_type="普通"),),
        preprocess=FunctionRef(
            name="probe:plain",
            module="tests.support.log_flow_functions",
            attribute="strip_sample_span",
        ),
        postprocess=FunctionRef(
            name="probe:report",
            module="tests.support.log_flow_functions",
            attribute="identity_report",
        ),
    )
    async with analyze_logs(
        declaration, accept_push=True, close_timeout=WORKER_TEST_TIMEOUT
    ) as flow:
        assert flow.reporter is not None
        assert (
            flow.reporter.text("<span>失败: 样本采集</span>", timestamp=1.0)
            == SubmitResult.ACCEPTED
        )
    assert flow.result is not None and flow.result.complete
    assert flow.result.report_entries == (
        ReportEntry(node_type="普通", text="样本采集", timestamp=1.0),
    )


@pytest.mark.asyncio
async def test_file_session_streams_and_closes_with_final_complete_lines(tmp_path):
    path = tmp_path / "script.log"
    append(path, "done:99\n")
    session = await LogFlowSession.open(pipeline(path))
    process = psutil.Process(session.pid)
    try:
        append(path, "done:1\n")
        await wait_for_first_node(session)
        assert [node.text for node in session.snapshot()] == ["1"]

        # 轮转旧文件留下未读的完整行，新文件留下半行。
        append(path, "done:2\n")
        path.rename(path.with_suffix(".bak"))
        append(path, "done:3\ndone:4")
        first, second = await asyncio.gather(
            session.close(timeout=WORKER_TEST_TIMEOUT), session.close()
        )
        assert first == second
        assert first.reason == "complete"
        assert [(node.sequence, node.text) for node in first.nodes] == [
            (1, "1"),
            (2, "2"),
            (3, "3"),
        ]
        await asyncio.to_thread(process.wait, timeout=1)
    finally:
        await session.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", ["ignore", "flush", "gap"])
async def test_partial_policy_only_applies_to_current_run_at_close(tmp_path, policy):
    path = tmp_path / "partial.log"
    append(path, "old:")
    config = pipeline(path).model_copy(
        update={"file": FileInput(path=str(path), trailing_partial=policy)}
    )
    session = await LogFlowSession.open(config)
    try:
        append(path, "done:0\ndone:1\ndone:2")
        await wait_for_first_node(session)
        assert [node.text for node in session.snapshot()] == ["1"]
        result = await session.close(timeout=WORKER_TEST_TIMEOUT)
        assert result.reason == ("worker_error" if policy == "gap" else "complete")
        assert [node.text for node in result.nodes] == (
            ["1", "2"] if policy == "flush" else ["1"]
        )
    finally:
        await session.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", ["ignore", "gap", "flush"])
async def test_live_rotation_finalizes_only_the_retired_file(tmp_path, policy):
    path = tmp_path / "script.log"
    config = pipeline(path).model_copy(
        update={"file": FileInput(path=str(path), trailing_partial=policy)}
    )
    session = await LogFlowSession.open(config)
    try:
        append(path, "done:1\ndone:2")
        await wait_for_first_node(session)
        assert [node.text for node in session.snapshot()] == ["1"]
        path.rename(path.with_suffix(".bak"))
        append(path, "done:3\n")
        # 确认运行中已切走旧文件，避免 close 的末次读取掩盖缺口。
        async with asyncio.timeout(5):
            while not any(node.text == "3" for node in session.snapshot()):
                await asyncio.sleep(0.01)
        result = await session.close(timeout=WORKER_TEST_TIMEOUT)
        expected = ["1", "2", "3"] if policy == "flush" else ["1", "3"]
        assert [node.text for node in result.nodes] == expected
        assert result.reason == ("worker_error" if policy == "gap" else "complete")
        if policy == "gap":
            assert result.detail == "日志末行未闭合"
    finally:
        await session.close()


@pytest.mark.parametrize("policy", ["gap", "flush"])
def test_missing_path_does_not_finalize_rotating_file(tmp_path, policy):
    path = tmp_path / "script.log"
    path.touch()
    source = FlowFileSource(path)
    source.open()
    append(path, "done:")
    old = path.rename(path.with_suffix(".bak"))
    assert source.read_new(rotated_partial=policy) == []
    assert not source.rotation_gap
    append(old, "2\n")
    append(path, "done:3\n")
    assert [line.strip() for line in source.read_new(rotated_partial=policy)] == [
        "done:2",
        "done:3",
    ]
    assert not source.rotation_gap


@pytest.mark.asyncio
async def test_truncation_keeps_new_lines_and_reports_gap(tmp_path):
    path = tmp_path / "truncated.log"
    append(path, "old line is longer\n")
    source = FlowFileSource(path)
    source.open()
    # 本轮先正常读到内容，随后中途被截断才应记为缺口。
    append(path, "current run line is longer\n")
    assert [line.strip() for line in source.read_new()] == [
        "current run line is longer"
    ]
    assert not source.rotation_gap
    path.write_bytes(b"new\n")
    assert source.read_new() == ["new"]
    assert source.rotation_gap == "日志文件已截断"
    first_gap = source.rotation_gap
    append(path, "partial")
    assert source.read_new(trailing_partial="gap") == []
    assert source.rotation_gap == first_gap
    path.write_bytes(b"new\n")
    gaps = []
    raw = []
    stop = asyncio.Event()

    async def display(lines, _latest_time):
        if not stop.is_set() and lines:
            path.write_bytes(b"x\n")
            stop.set()

    monitor = LogMonitor((0, 0), "", display, on_raw_line=raw.append)
    monitor.on_raw_incomplete = gaps.append
    async with asyncio.timeout(5):
        complete = await monitor.monitor_file(
            lambda: path, datetime.now(), initial_offset=0, stop_event=stop
        )
    assert not complete
    assert gaps == ["file_truncated"]
    assert raw == ["new\n", "x\n"]


@pytest.mark.parametrize(
    ("old", "tail", "truncated"),
    [
        (b"previous long line\r\n", b"done:1", True),
        (b"previous long line", b" continuation", False),
        (b"previous long line", b" continuation\r\n", False),
        (b"previous long line", b" continuation\r\ndone:1", True),
        (b"", b"long partial", True),
        (b"x\n", b"long partial", True),
        (b"123456\n", b"partial", True),
    ],
)
def test_truncation_after_partial_read(tmp_path, old, tail, truncated):
    path = tmp_path / "partial.log"
    path.write_bytes(old)
    source = FlowFileSource(path)
    source.open()
    with path.open("ab") as stream:
        stream.write(tail)
    assert source.read_new() == []
    assert source.read_new() == []
    path.write_bytes(b"done:2\n")
    assert source.read_new(trailing_partial="gap") == ["done:2"]
    assert source.rotation_gap == ("日志文件已截断" if truncated else "")


@pytest.mark.parametrize("limit", [None, 64])
def test_rotation_resets_observed_end(tmp_path, limit):
    path = tmp_path / "rotate.log"
    path.write_bytes(b"")
    source = FlowFileSource(path, max_read_bytes=limit)
    source.open()
    path.write_bytes(b"old file partial")
    assert source.read_new() == []
    with path.open("ab") as stream:
        stream.write(b"\n")
    path.rename(tmp_path / "rotate.log.bak")
    path.write_bytes(b"x\n")
    lines = source.read_new() + source.read_new() + source.read_new()
    assert lines == ["old file partial", "x"]
    assert not source.rotation_gap


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("old", "partial", "truncated"),
    [
        (b"previous long line\r\n", b"done:1", True),
        (b"x\n", b"long partial", True),
        (None, b"\x1b[32m10:00:00 current partial", True),
        (None, b"09:59:59 previous partial", False),
        (None, b"no timestamp in this partial", False),
    ],
)
async def test_native_truncation_after_partial_read(
    tmp_path, monkeypatch, old, partial, truncated
):
    path = tmp_path / "native.log"
    path.write_bytes((old or b"") + partial)
    replacement = b"done:2\n" if old is not None else b"10:00:01 done:2\n"
    stop = asyncio.Event()
    gaps = []
    raw = []

    async def display(_lines, _latest_time):
        pass

    monitor = LogMonitor((0, 8), "%H:%M:%S", display, on_raw_line=raw.append)
    monitor.strip_raw_ansi = True
    monitor.on_raw_incomplete = gaps.append
    consume = monitor._consume_stream_lines

    async def truncate_after_read(*args, **kwargs):
        result = await consume(*args, **kwargs)
        if not stop.is_set():
            assert raw == []
            path.write_bytes(replacement)
            stop.set()
        return result

    monkeypatch.setattr(monitor, "_consume_stream_lines", truncate_after_read)
    async with asyncio.timeout(5):
        complete = await monitor.monitor_file(
            lambda: path,
            datetime.now().replace(hour=10, minute=0, second=0, microsecond=900000),
            initial_offset=len(old) if old is not None else None,
            stop_event=stop,
        )
    assert complete is not truncated
    assert gaps == (["file_truncated"] if truncated else [])
    assert raw == [replacement.decode()]


@pytest.mark.asyncio
async def test_startup_overwrite_stays_complete(tmp_path):
    # 1. FileInput + LogFlowSession：启动前捕获旧日志末尾，脚本启动时覆盖重写，仍为 complete。
    path = tmp_path / "overwrite.log"
    append(path, "previous run log is much longer\n")
    session = await LogFlowSession.open(pipeline(path))
    try:
        path.write_bytes(b"done:1\n")
        await wait_for_first_node(session)
        result = await session.close(timeout=WORKER_TEST_TIMEOUT)
        assert [node.text for node in result.nodes] == ["1"]
        assert result.reason == "complete"
    finally:
        await session.close()

    # 2. FlowFileSource：启动覆盖不报缺口，本轮读到新行后再中途截断仍正常报缺口。
    source_path = tmp_path / "overwrite-then-truncate.log"
    append(source_path, "previous run log is much longer\n")
    source = FlowFileSource(source_path)
    source.open()
    source_path.write_bytes(b"first line\n")
    assert source.read_new() == ["first line"]
    assert not source.rotation_gap
    source_path.write_bytes(b"x\n")
    assert source.read_new() == ["x"]
    assert source.rotation_gap == "日志文件已截断"

    # 3. LogFlowMonitor（首轮 stat 前已覆盖，命中 log_stat.st_size < offset 分支）
    monitor_path = tmp_path / "monitor-overwrite-before-poll.log"
    old_bytes = b"09:00:00 previous run log is much longer\n"
    monitor_path.write_bytes(old_bytes)
    initial_offset = len(old_bytes)
    monitor_path.write_bytes(b"10:00:01 new\n")
    gaps: list[str] = []
    raw: list[str] = []
    stop = asyncio.Event()
    start_time = datetime.now().replace(hour=10, minute=0, second=0, microsecond=0)

    async def stop_on_line(lines, _latest_time):
        if lines:
            stop.set()

    monitor = LogMonitor((0, 8), "%H:%M:%S", stop_on_line, on_raw_line=raw.append)
    monitor.on_raw_incomplete = gaps.append
    async with asyncio.timeout(5):
        complete = await monitor.monitor_file(
            lambda: monitor_path,
            start_time,
            initial_offset=initial_offset,
            stop_event=stop,
        )
    assert complete
    assert gaps == []
    assert raw == ["10:00:01 new\n"]

    # 4. LogFlowMonitor（首轮 stat 见过旧文件长度、未读到本轮内容后才覆盖，命中 log_stat 缩水分支）
    later_path = tmp_path / "monitor-overwrite-after-poll.log"
    later_path.write_bytes(old_bytes)
    later_offset = len(old_bytes)
    later_gaps: list[str] = []
    later_raw: list[str] = []
    later_stop = asyncio.Event()
    resolver_calls = 0

    def resolve_and_overwrite() -> Path:
        nonlocal resolver_calls
        resolver_calls += 1
        # 第 1 次初始化、第 2 次首轮 stat 旧长度；第 3 次（第 2 轮轮询）模拟脚本刚启动覆盖重写。
        if resolver_calls == 3:
            later_path.write_bytes(b"10:00:02 fresh\n")
        return later_path

    async def stop_on_fresh(lines, _latest_time):
        if lines:
            later_stop.set()

    later_monitor = LogMonitor(
        (0, 8), "%H:%M:%S", stop_on_fresh, on_raw_line=later_raw.append
    )
    later_monitor.on_raw_incomplete = later_gaps.append
    async with asyncio.timeout(5):
        complete_later = await later_monitor.monitor_file(
            resolve_and_overwrite,
            start_time,
            initial_offset=later_offset,
            stop_event=later_stop,
        )
    assert complete_later
    assert later_gaps == []
    assert later_raw == ["10:00:02 fresh\n"]


@pytest.mark.asyncio
async def test_same_second_raw_start_does_not_change_business_filter(tmp_path):
    path = tmp_path / "same-second.log"
    path.write_bytes(b"09:10:10 old\n09:10:11 first\ncontinuation\n09:10:12 next\n")
    start = datetime.now().replace(hour=9, minute=10, second=11, microsecond=900000)
    raw = []
    display_lines = []

    async def display(_lines, _latest_time):
        pass

    monitor = LogMonitor((0, 8), "%H:%M:%S", display, on_raw_line=raw.append)
    await monitor.update_latest_timestamp("", if_init=True)
    monitor.last_callback_time = start.replace(microsecond=1)
    _, _, error = await monitor._consume_stream_lines(
        path, 0, display_lines, False, start
    )
    assert error is None
    assert raw == ["09:10:11 first\n", "continuation\n", "09:10:12 next\n"]
    assert len(display_lines) == 1 and "next" in display_lines[0]


@pytest.mark.asyncio
async def test_dispatch_failure_notifies_and_still_drains_monitor(tmp_path):
    path = tmp_path / "drain.log"
    append(path, "first\n")
    gaps = []
    delivered = []
    failed = asyncio.Event()

    def reject(_line):
        raise ValueError("consumer failure")

    def notify(detail):
        gaps.append(detail)
        failed.set()
        raise RuntimeError("notification failure")

    async def display(lines, _latest_time):
        delivered[:] = lines

    monitor = LogMonitor((0, 0), "", display, on_raw_line=reject)
    monitor.on_raw_incomplete = notify
    await monitor.start_monitor_file(lambda: path, datetime.now(), initial_offset=0)
    try:
        await asyncio.wait_for(failed.wait(), 5)
        assert monitor.on_raw_line is None
        append(path, "last\n")
    finally:
        await monitor.stop()
    assert gaps == ["raw_dispatch_error"]
    assert [line.strip() for line in delivered] == ["first", "last"]


@pytest.mark.asyncio
async def test_wire_start_budget_preserves_explicit_values_and_kind():
    config = PipelineSpec(
        accept_push=True,
        sink=WorkerFactorySpec(
            factory=FunctionRef(name="sink", module="example", attribute="factory"),
            options={"nested": [None, False, 0]},
        ),
    )
    data = json.loads(encode_start(config))
    assert "strip_ansi" not in data
    assert data["sink"]["options"] == {"nested": [None, False, 0]}
    record = ReportedRecord(
        node_type="步骤",
        text="中文",
        attributes=(NodeAttribute(key="value", value=None),),
    )
    assert json.loads(encode_input(record))["attributes"][0]["value"] is None
    assert json.loads(encode_input(record))["kind"] == "reported"
    spec = PipelineSpec(accept_push=True, general_hooks="中")
    padding = "a" * (MAX_FRAME_BYTES - len(encode_start(spec)))
    spec = spec.model_copy(update={"general_hooks": "中" + padding})
    assert len(encode_start(spec)) == MAX_FRAME_BYTES
    session = await LogFlowSession.open(spec)
    assert (await session.close()).complete
    with pytest.raises(SessionOpenError, match="启动消息容量"):
        await LogFlowSession.open(
            spec.model_copy(update={"general_hooks": "中" + padding + "b"})
        )
    tombstone = Node(
        sequence=MAX_NODE_FRAMES,
        revision=MAX_NODE_FRAMES,
        node_type="",
        text="",
        source="push",
        node_id="push/a",
        withdrawn=True,
    )
    assert withdrawal_reserve("push", "push/a") == len(encode_observed(tombstone))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "launcher_denied",
    [
        False,
        pytest.param(
            True,
            marks=pytest.mark.skipif(
                sys.platform != "win32", reason="使用 Windows Job 回收"
            ),
        ),
    ],
)
async def test_stuck_worker_is_reaped_and_keeps_already_observed_nodes(
    tmp_path, monkeypatch, launcher_denied
):
    path = tmp_path / "script.log"
    session = await LogFlowSession.open(pipeline(path))
    process = psutil.Process(session.pid)
    if launcher_denied:

        def deny_launcher_kill():
            raise PermissionError("启动器拒绝终止")

        monkeypatch.setattr(session._process, "kill", deny_launcher_kill)
    try:
        append(path, "done:1\n")
        await wait_for_first_node(session)
        observed = session.snapshot()
        process.suspend()
        append(path, "done:2\n")
        async with asyncio.timeout(3):
            closing = asyncio.Event()

            async def close_session():
                closing.set()
                return await session.close(timeout=0.2)

            close = asyncio.create_task(close_session())
            await closing.wait()
            assert not close.done()
            close.cancel()
            with pytest.raises(asyncio.CancelledError):
                await close
            summary = await session.close(timeout=20)
        assert summary.reason == "timeout"
        assert summary.nodes == session.snapshot() == observed
        assert "worker 退出未确认" not in summary.detail
        await asyncio.to_thread(process.wait, timeout=1)
    finally:
        await session.close(timeout=0)


@pytest.mark.asyncio
async def test_custom_processor_releases_resources_after_a_processing_error(tmp_path):
    marker = tmp_path / "released.txt"
    session = await LogFlowSession.open(
        PipelineSpec(
            accept_push=True,
            processor=ProcessorFactorySpec(
                factory=FunctionRef(
                    name="probe:prefix",
                    module="tests.support.log_flow_functions",
                    attribute="prefix_processor",
                ),
                options={"prefix": "", "release_marker": str(marker)},
            ),
        )
    )
    try:
        reporter = session.push_reporter()
        assert reporter.text("done:first") == SubmitResult.ACCEPTED
        assert reporter.text("crash") == SubmitResult.ACCEPTED
        summary = await session.close(timeout=WORKER_TEST_TIMEOUT)
        assert summary.reason == "worker_error"
        assert [node.text for node in summary.nodes] == ["first"]
        assert marker.read_text(encoding="utf-8") == "released"
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_unavailable_worker_does_not_prevent_execution_inside_flow():
    run = TaskUserItem()
    declaration = SimpleFlowDeclaration(rules=(LineRule(match="(", node_type="普通"),))
    async with analyze_logs(
        declaration,
        accept_push=True,
    ) as flow:
        assert flow._observation.read().close_reason == "worker_error"
        assert flow.reporter is not None
        assert flow.reporter.node("普通", "no worker") == SubmitResult.CLOSED
        await run.set_state(status="完成")

    assert run.info.status == "完成"
    assert flow.report_lines(mode="汇总") == ["⚠️ 节点采集不完整"]


@pytest.mark.asyncio
async def test_file_backlog_reports_an_incomplete_session(tmp_path):
    path = tmp_path / "script.log"
    session = await LogFlowSession.open(pipeline(path))
    try:
        append(path, "done:1\n")
        await wait_for_first_node(session)
        # 单行也可能超过预算；不能把它一直当作尚未闭合的尾部并声称完整。
        append(path, "x" * (2 * 1024 * 1024))
        summary = await session.close(timeout=WORKER_TEST_TIMEOUT)
        assert summary.reason == "capacity"
        assert [node.text for node in summary.nodes] == ["1"]
        assert render_node_details(summary, mode="汇总") == [
            "1",
            "⚠️ 节点采集不完整",
        ]
    finally:
        await session.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("problem", "close_reason"),
    [("lost_rotation", "worker_error"), ("oversized_line", "capacity")],
)
async def test_file_gap_preserves_later_file_and_push_nodes(
    tmp_path, problem, close_reason
):
    path = tmp_path / "script.log"
    first = "开始"
    later = "继续"
    session = await LogFlowSession.open(
        PipelineSpec(
            file=FileInput(path=str(path)),
            accept_push=True,
            rules=(
                LineRule(match="done:", extract=r"$(done:(\w+))", node_type="步骤"),
            ),
        )
    )
    try:
        path.write_bytes(f"done:{first}\n".encode("gbk"))
        await wait_for_first_node(session)
        if problem == "lost_rotation":
            replacement = tmp_path / "replacement.log"
            replacement.write_bytes(f"done:{later}\n".encode("gbk"))
            os.replace(replacement, path)
        else:
            with path.open("ab") as output:
                output.write(b"x" * 70_000 + b"\n" + f"done:{later}\n".encode("gbk"))

        async with asyncio.timeout(5):
            while len(session.snapshot()) < 2:
                await asyncio.sleep(0.01)
        assert (
            session.push_reporter().node("步骤", "push-after-gap")
            == SubmitResult.ACCEPTED
        )
        summary = await session.close(timeout=WORKER_TEST_TIMEOUT)
        assert summary.reason == close_reason
        assert [(node.source, node.text) for node in summary.nodes] == [
            ("file", first),
            ("file", later),
            ("push", "push-after-gap"),
        ]
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_oversized_custom_line_keeps_later_nodes_and_push_records():
    session = await LogFlowSession.open(
        PipelineSpec(
            accept_push=True,
            source=WorkerFactorySpec(
                factory=FunctionRef(
                    name="probe:source",
                    module="tests.support.log_flow_functions",
                    attribute="oversized_source",
                )
            ),
            rules=(LineRule(match="^done:", node_type="普通"),),
        )
    )
    try:
        assert (
            session.push_reporter().node("普通", "push node") == SubmitResult.ACCEPTED
        )
        summary = await session.close(timeout=WORKER_TEST_TIMEOUT)
        assert summary.reason == "capacity"
        assert {(node.source, node.text) for node in summary.nodes} == {
            ("push", "push node"),
            ("custom", "done:tail"),
        }
    finally:
        await session.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("budget", ["events", "bytes"])
async def test_worker_preserves_withdrawal_at_observation_capacity(budget):
    spec = PipelineSpec(
        accept_push=True,
        postprocess=FunctionRef(
            name="probe:report",
            module="tests.support.log_flow_functions",
            attribute="identity_report",
        ),
    )
    ordinary = "ordinary" if budget == "events" else "x" * 32768
    count = MAX_NODE_FRAMES - 1 if budget == "events" else 140
    records = (
        ReportedRecord(node_type="普通", text="stale", node_id="a"),
        *[ReportedRecord(node_type="普通", text=ordinary)] * count,
        WithdrawnRecord(node_id="a"),
    )
    session = await LogFlowSession.open(spec)
    try:
        async with asyncio.timeout(10):
            for record in records:
                while not session.submit(record):
                    await asyncio.sleep(0.001)
        summary = await session.close(timeout=5)
        assert summary.reason == "capacity"
        observation = session.observation
        if budget == "events":
            assert len(observation) == MAX_NODE_FRAMES
        else:
            assert 1 < len(observation) < count
        tail = observation.read(
            after=ObservationCursor(observation.session_id, len(observation) - 1)
        )
        assert len(tail.nodes) == 1 and tail.nodes[0].withdrawn
        assert observation.size_bytes == sum(
            len(encode_observed(node)) for node in observation.changes_since(0)
        )
        assert [node.text for node in summary.nodes] == [ordinary] * (
            len(observation) - 2
        )
        assert summary.report_entries is not None
        assert [entry.text for entry in summary.report_entries] == [ordinary] * (
            len(observation) - 2
        )
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_mixed_session_drains_accepted_records_and_rejects_late_input(tmp_path):
    path = tmp_path / "script.log"
    file_spec = pipeline(path)
    unrelated = NodeObservation()
    session = await LogFlowSession.open(
        PipelineSpec(file=file_spec.file, rules=file_spec.rules, accept_push=True)
    )
    try:
        append(path, "done:1\n")
        await wait_for_first_node(session)
        observation = session.observation
        assert observation is not None
        before = observation.read()
        assert [node.text for node in before.nodes] == ["1"]
        assert before.close_reason is None
        with pytest.raises(InvalidObservationCursor):
            unrelated.read(after=before.cursor)
        assert session.submit(TextRecord(text="done:2"))
        assert session.submit(
            ReportedRecord(node_type="warning", text="done:3", timestamp=123.0)
        )

        summary = await session.close(timeout=WORKER_TEST_TIMEOUT)
        assert summary.complete
        assert [(node.source, node.node_type, node.text) for node in summary.nodes] == [
            ("file", "success", "1"),
            ("push", "success", "2"),
            ("push", "warning", "done:3"),
        ]
        assert not session.submit(TextRecord(text="done:4"))
        after = observation.read(after=before.cursor)
        assert after.nodes == summary.nodes[1:]
        assert after.close_reason == "complete"
        assert after.nodes[-1].timestamp == 123.0
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_push_returns_backpressure_without_blocking_host():
    session = await LogFlowSession.open(PipelineSpec(accept_push=True))
    process = psutil.Process(session.pid)
    try:
        process.suspend()
        reporter = session.push_reporter()
        submitted = {reporter.node("success", "x" * 8192) for _ in range(512)}
        assert submitted == {SubmitResult.ACCEPTED, SubmitResult.BACKPRESSURE}
        assert not session.snapshot()
        async with asyncio.timeout(3):
            summary = await session.close(timeout=0.2)
        assert summary.reason == "timeout"
        assert not summary.nodes
        await asyncio.to_thread(process.wait, timeout=1)
    finally:
        await session.close(timeout=0)


@pytest.mark.asyncio
async def test_native_burst_reports_dropped_input_as_incomplete():
    session = await LogFlowSession.open(
        PipelineSpec(
            accept_mas=True, rules=(LineRule(match="^step ", node_type="普通"),)
        )
    )
    try:
        receive = session.native_line_receiver()
        # 真实监控器可能在同一个事件循环轮次交接一批已经缓冲的行。
        for index in range(MAX_NATIVE_PENDING_RECORDS + 2):
            receive(f"step {index}")
        summary = await session.close(timeout=WORKER_TEST_TIMEOUT)
        assert summary.reason == "capacity"
        assert [node.text for node in summary.nodes] == [
            f"step {index}" for index in range(MAX_NATIVE_PENDING_RECORDS)
        ]
        assert session.observation.read().close_reason == "capacity"
        assert render_node_details(summary, mode="汇总")[-1] == "⚠️ 节点采集不完整"
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_simple_flow_handles_stdout_burst_from_real_log_monitor():
    async def save_display(_lines, _latest_time):
        pass

    monitor = LogMonitor((0, 0), "", save_display)
    declaration = SimpleFlowDeclaration(
        rules=(LineRule(match="^step ", node_type="普通"),)
    )
    async with analyze_logs(
        declaration,
        monitor=monitor,
    ) as flow:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            'import sys; sys.stdout.buffer.write((b"step " + b"x"*114 + b"\\n") * 1024)',
            stdout=asyncio.subprocess.PIPE,
        )
        await asyncio.wait_for(monitor.monitor_process(process, "stdout"), 5)
        assert await process.wait() == 0

    observation = flow._observation
    assert observation is not None
    assert observation.read().close_reason == "complete"
    assert len(observation.snapshot()) == 1024


@pytest.mark.asyncio
@pytest.mark.parametrize("hold_pipe_open", [False, True])
async def test_native_process_flow_drains_pipe_on_stop(monkeypatch, hold_pipe_open):
    from app.utils.common.log import flow_monitor as monitor_module

    async def display(_lines, _latest_time):
        pass

    if hold_pipe_open:
        monkeypatch.setattr(monitor_module, "_STOP_DRAIN_SECONDS", 0.3)
    monitor = LogMonitor((0, 0), "", display)
    declaration = SimpleFlowDeclaration(
        rules=(LineRule(match="^done:", extract=r"$(done:(\w+))", node_type="普通"),)
    )
    async with analyze_logs(
        declaration,
        monitor=monitor,
    ) as flow:
        read_nodes = flow._observation.read
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            'import sys; print("done:tail", flush=True); sys.stdin.read()',
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )
        assert process.stdin is not None
        try:
            if not hold_pipe_open:
                process.stdin.close()
                assert await asyncio.wait_for(process.wait(), 5) == 0
            await monitor.start_monitor_process(process)
            if hold_pipe_open:
                async with asyncio.timeout(5):
                    while not read_nodes().nodes:
                        await asyncio.sleep(0.01)
            async with asyncio.timeout(2):
                await monitor.stop()
        finally:
            process.stdin.close()
            await asyncio.wait_for(process.wait(), 5)

    page = read_nodes()
    assert [node.text for node in page.nodes] == ["tail"]
    assert page.close_reason == ("worker_error" if hold_pipe_open else "complete")
    assert flow.report_lines(mode="逐条") == [
        "tail",
        *(["⚠️ 节点采集不完整"] if hold_pipe_open else []),
    ]


@pytest.mark.asyncio
async def test_native_stdout_skips_an_entire_oversized_line_and_reports_a_gap():
    async def display(_lines, _latest_time):
        pass

    monitor = LogMonitor((0, 0), "", display)
    declaration = SimpleFlowDeclaration(
        rules=(LineRule(match="^done:", extract=r"$(done:(\w+))", node_type="普通"),)
    )
    async with analyze_logs(
        declaration,
        monitor=monitor,
    ) as flow:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            'import sys; out = sys.stdout.buffer; out.write(b"done:before\\n" + b"x" * 2048); '
            'out.flush(); sys.stdin.read(); out.write(b"done:fragment\\ndone:after\\n"); out.flush()',
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            limit=128,
        )
        mark_incomplete = monitor.on_raw_incomplete
        assert mark_incomplete is not None
        stdin = process.stdin
        assert stdin is not None

        def release_fragment(detail: str) -> None:
            mark_incomplete(detail)
            stdin.close()

        monitor.on_raw_incomplete = release_fragment
        try:
            await asyncio.wait_for(monitor.monitor_process(process, "stdout"), 5)
        finally:
            monitor.on_raw_incomplete = mark_incomplete
            stdin.close()
            exit_code = await asyncio.wait_for(process.wait(), 5)
        assert exit_code == 0

    assert flow.report_lines(mode="逐条") == ["before", "after", "⚠️ 节点采集不完整"]
    observation = flow._observation
    assert observation is not None and observation.summary is not None
    assert [node.text for node in observation.snapshot()] == ["before", "after"]
    assert observation.summary.reason == "worker_error"


@pytest.mark.asyncio
async def test_native_file_flow_keeps_incomplete_lines_until_they_are_written(tmp_path):
    path = tmp_path / "script.log"
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    append(path, f"{stamp} done:first\n{stamp} done:par")
    saw_final = asyncio.Event()
    appended = False

    async def display(lines, _latest_time):
        nonlocal appended
        if lines and not appended:
            append(path, f"tial\n{stamp} done:final\n{stamp} done:unfinished")
            appended = True
        if any("done:final" in line for line in lines):
            saw_final.set()

    monitor = LogMonitor((0, 19), "%Y-%m-%d %H:%M:%S", display)
    declaration = SimpleFlowDeclaration(
        rules=(LineRule(match="done:", extract=r"$(done:(\w+))", node_type="普通"),)
    )
    async with analyze_logs(
        declaration,
        monitor=monitor,
    ) as flow:
        await monitor.start_monitor_file(
            lambda: path, datetime.now() - timedelta(seconds=10)
        )
        try:
            await asyncio.wait_for(saw_final.wait(), 5)
        finally:
            await monitor.stop()

    observation = flow._observation
    assert observation is not None
    assert [node.text for node in observation.snapshot()] == [
        "first",
        "partial",
        "final",
        "unfinished",
    ]


@pytest.mark.asyncio
async def test_native_file_lost_rotation_marks_gap_and_still_reads_new_file(
    tmp_path, monkeypatch
):
    path = tmp_path / "script.log"
    replacement = tmp_path / "replacement.log"
    now = datetime.now()
    stamp = now.strftime("%Y-%m-%d %H:%M:%S")
    append(path, f"{stamp} first\n")
    rotated = False
    gaps = []

    async def display(lines, _latest_time):
        nonlocal rotated
        if len(lines) == 1 and not rotated:
            append(path, f"{stamp} lost\n")
            append(replacement, f"{stamp} next\n")
            os.replace(replacement, path)
            rotated = True

    raw = []
    monitor = LogMonitor((0, 19), "%Y-%m-%d %H:%M:%S", display, on_raw_line=raw.append)
    monitor.on_raw_incomplete = gaps.append
    await monitor.start_monitor_file(lambda: path, now - timedelta(seconds=10))
    stop_event = monitor._file_stop
    task = monitor.task
    assert stop_event is not None and task is not None
    live_polls = 0
    live_lines = []

    async def advance_poll():
        nonlocal live_polls, live_lines
        # Run the first read and the rotation read without relying on wall time.
        # Snapshot the live reads before the shutdown drain can supply new lines.
        if not stop_event.is_set():
            live_polls += 1
            if live_polls == 2:
                live_lines = raw.copy()
                stop_event.set()
        return stop_event.is_set()

    monkeypatch.setattr(stop_event, "wait", advance_poll)
    try:
        async with asyncio.timeout(WORKER_TEST_TIMEOUT):
            await task
    finally:
        await monitor.stop()

    assert [line.split()[-1] for line in live_lines] == ["first", "next"]
    assert raw == live_lines
    assert gaps == ["原生文件日志未能完成末次读取"]


@pytest.mark.asyncio
async def test_script_can_rotate_while_native_file_monitor_reads(tmp_path):
    path = tmp_path / "script.log"
    rotated = path.with_suffix(".bak")
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    append(path, f"{stamp} done:first\n")
    read = asyncio.Event()

    def roll_after_first_line(line):
        if "done:first" in line and not rotated.exists():
            path.rename(rotated)
        return line

    async def display(lines, _latest_time):
        if lines:
            read.set()

    monitor = LogMonitor(
        (0, 19), "%Y-%m-%d %H:%M:%S", display, line_hook=roll_after_first_line
    )
    await monitor.start_monitor_file(
        lambda: path, datetime.now() - timedelta(seconds=10)
    )
    try:
        await asyncio.wait_for(read.wait(), 5)
        assert rotated.is_file()
    finally:
        await monitor.stop()


@pytest.mark.asyncio
async def test_native_file_monitor_keeps_offset_when_open_races_rotation(
    tmp_path, monkeypatch
):
    path = tmp_path / "script.log"
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    append(path, f"{stamp} first\n")
    raw = []
    appended = False
    rotated = False
    read_replacement = asyncio.Event()
    original_open = aiofiles.open

    def rotate_before_open(file, *args, **kwargs):
        nonlocal rotated
        if file == path and appended and not rotated:
            rotated = True
            path.rename(path.with_suffix(".bak"))
            append(path, f"{stamp} new00\n{stamp} new01\n")
        return original_open(file, *args, **kwargs)

    async def display(lines, _latest_time):
        nonlocal appended
        if not appended and lines:
            append(path, f"{stamp} last0\n")
            appended = True
        if any("new00" in line for line in lines):
            read_replacement.set()

    monkeypatch.setattr(aiofiles, "open", rotate_before_open)
    monitor = LogMonitor((0, 19), "%Y-%m-%d %H:%M:%S", display, on_raw_line=raw.append)
    await monitor.start_monitor_file(
        lambda: path, datetime.now() - timedelta(seconds=10)
    )
    try:
        await asyncio.wait_for(read_replacement.wait(), 7)
    finally:
        await monitor.stop()
    assert [line.strip().split()[-1] for line in raw] == [
        "first",
        "last0",
        "new00",
        "new01",
    ]


@pytest.mark.asyncio
async def test_webui_flow_counts_blank_lines_in_multiline_windows():
    pattern = {"type": "multiline", "start": "^BEGIN", "end": "^END", "maxLines": 3}
    declaration = GeneralFlowDeclaration(patterns=json.dumps([pattern]))
    async with analyze_logs(
        declaration, accept_push=True, close_timeout=WORKER_TEST_TIMEOUT
    ) as flow:
        assert flow.reporter is not None
        for line in ["BEGIN", " ", "part", "END", "BEGIN", "unclosed"]:
            assert flow.reporter.text(line + "\r\n") is SubmitResult.ACCEPTED
    snapshot = flow._observation.capture()
    assert snapshot.close_reason == "complete"
    assert [node.text for node in snapshot.nodes] == [
        "BEGIN\n\npart",
        "BEGIN\nunclosed",
    ]


@pytest.mark.asyncio
async def test_report_consumes_current_nodes_after_correction_and_withdrawal():
    async with analyze_logs(
        SimpleFlowDeclaration(), accept_push=True, close_timeout=WORKER_TEST_TIMEOUT
    ) as flow:
        reporter = flow.reporter
        assert reporter is not None
        assert (
            reporter.node("步骤", "step", node_id="step", status="running")
            == SubmitResult.ACCEPTED
        )
        assert (
            reporter.node("步骤", "step", node_id="step", status="success")
            == SubmitResult.ACCEPTED
        )
        assert (
            reporter.node("普通", "discard", node_id="discard") == SubmitResult.ACCEPTED
        )
        async with asyncio.timeout(5):
            while (snapshot := flow._observation.capture()).cursor.sequence < 3:
                await asyncio.sleep(0.01)
        assert snapshot.close_reason is None
        assert [node.text for node in snapshot.nodes] == ["step", "discard"]
        assert reporter.withdraw("discard") == SubmitResult.ACCEPTED
        assert reporter.withdraw("invalid/key") == SubmitResult.INVALID

    latest = flow._observation.capture()
    delta = flow._observation.read(after=snapshot.cursor)
    assert latest.close_reason == delta.close_reason == "complete"
    assert latest.cursor == delta.cursor
    assert len(delta.nodes) == 1 and delta.nodes[0].withdrawn
    assert delta.nodes[0].node_id == "push/discard"
    assert len(latest.nodes) == 1 and latest.nodes[0].status == "success"
    observation = flow._observation
    assert observation is not None and observation.summary is not None
    summary = observation.summary
    assert summary.nodes == latest.nodes
    assert render_node_details(summary, mode="逐条") == ["✅ 成功: step"]
    assert render_node_details(summary, mode="汇总") == ["✅ 成功: step"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("order", "postprocess", "expected"),
    [
        ("first_seen", None, ["⚠ 异常: A2", "B"]),
        (
            "last_updated",
            FunctionRef(name="probe:copy", module="builtins", attribute="list"),
            ["B", "⚠ 异常: A2"],
        ),
    ],
)
async def test_report_order_is_independent_of_observation(order, postprocess, expected):
    declaration = SimpleFlowDeclaration(report_order=order, postprocess=postprocess)
    async with analyze_logs(
        declaration, accept_push=True, close_timeout=WORKER_TEST_TIMEOUT
    ) as flow:
        assert flow.reporter is not None
        for key, text, status in [
            ("a", "A1", "running"),
            ("b", "B", "info"),
            ("a", "A2", "exception"),
            ("c", "C", "running"),
        ]:
            assert (
                flow.reporter.node("普通", text, node_id=key, status=status)
                is SubmitResult.ACCEPTED
            )

    assert [node.text for node in flow._observation.capture().nodes] == ["A2", "B", "C"]
    assert [node.text for node in flow._observation.read().nodes] == [
        "A1",
        "B",
        "A2",
        "C",
    ]
    observation = flow._observation
    assert observation is not None and observation.summary is not None
    assert render_node_details(observation.summary, mode="汇总") == expected
    assert render_node_details(
        observation.summary, mode="汇总", statuses={"running"}
    ) == ["⏳ 进行中: C"]


@pytest.mark.asyncio
@pytest.mark.parametrize("prepare_report", [True, False], ids=["enabled", "disabled"])
async def test_default_flow_shares_live_nodes_and_delivers_selected_report(
    prepare_report,
):
    declaration = SimpleFlowDeclaration(
        rules=(
            LineRule(
                match="^done:",
                extract="$(done: (.+))",
                node_type="步骤",
                status="success",
            ),
        ),
        windows=(
            WindowRule(
                start="^BEGIN",
                end="^END",
                extract='"8"',
                node_type="步骤",
                status="success",
            ),
        ),
        postprocess=(
            FunctionRef(
                name="sample:report",
                module="tests.support.log_flow_functions",
                attribute="disabled_report",
            )
            if not prepare_report
            else None
        ),
    )
    display: list[str] = []

    async def save_display(lines, latest_time):
        display[:] = lines

    monitor = LogMonitor(
        (0, 0),
        "",
        save_display,
        line_hook=lambda line: "显示已改写" if line else None,
    )
    async with analyze_logs(
        declaration,
        monitor=monitor,
        prepare_report=prepare_report,
        close_timeout=WORKER_TEST_TIMEOUT,
    ) as flow:
        read_nodes = flow._observation.read
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            "import sys; sys.stdout.buffer.write(b'done: 7\\nBEGIN\\n')",
            stdout=asyncio.subprocess.PIPE,
        )
        await asyncio.wait_for(monitor.monitor_process(process, "stdout"), 5)
        assert await process.wait() == 0
        assert display and all(line == "显示已改写" for line in display)
        async with asyncio.timeout(5):
            while not (page := read_nodes()).nodes:
                await asyncio.sleep(0.01)
        observation = flow._observation
        assert observation is not None
        assert page == observation.read()
        assert [(node.source, node.text, node.status) for node in page.nodes] == [
            ("mas", "7", "success")
        ]
        assert page.close_reason is None
    if prepare_report:
        assert flow.report_lines(mode="逐条") == ["✅ 成功: 7", "✅ 成功: 8"]
        assert flow.report_lines(mode="汇总") == ["✅ 成功: 7, 8"]
    else:
        assert flow.report_lines(mode="关闭") == []
    assert monitor.on_raw_line is None
    closed = read_nodes(after=page.cursor)
    assert closed.close_reason == "complete"
    assert [(node.text, node.status) for node in closed.nodes] == [("8", "success")]


@pytest.mark.asyncio
async def test_custom_flow_delivers_report_when_execution_raises():
    execution_error = RuntimeError("script failed")
    with pytest.raises(RuntimeError) as failure:
        async with analyze_logs(
            SimpleFlowDeclaration(),
            accept_push=True,
            close_timeout=WORKER_TEST_TIMEOUT,
        ) as flow:
            assert flow.reporter is not None
            assert (
                flow.reporter.node("普通", "node before failure")
                == SubmitResult.ACCEPTED
            )
            raise execution_error

    assert failure.value is execution_error
    assert flow._observation.read().close_reason == "complete"
    assert flow.report_lines(mode="逐条") == ["node before failure"]


@pytest.mark.asyncio
async def test_repeated_execution_cancellation_delivers_frozen_report(tmp_path):
    sink_log = tmp_path / "sink.txt"
    module = "tests.support.log_flow_functions"
    submitted = asyncio.Event()
    flow = None

    async def execute():
        nonlocal flow
        async with analyze_logs(
            SimpleFlowDeclaration(
                postprocess=FunctionRef(
                    name="sample:report", module=module, attribute="sample_report"
                )
            ),
            accept_push=True,
            sink=WorkerFactorySpec(
                factory=FunctionRef(
                    name="sample:sink", module=module, attribute="sample_sink"
                ),
                options={"path": str(sink_log), "mode": "block_close"},
            ),
        ) as flow:
            assert flow.reporter is not None
            assert flow.reporter.node("普通", "collected") == SubmitResult.ACCEPTED
            submitted.set()
            await asyncio.Future()

    execution = asyncio.create_task(execute())
    try:
        async with asyncio.timeout(8):
            await submitted.wait()
            execution.cancel()
            while "closing\n" not in sink_log.read_text(encoding="utf-8"):
                await asyncio.sleep(0.01)
            execution.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.shield(execution)

        assert execution.cancelled()
        assert flow is not None
        assert flow.report_lines(mode="汇总") == ["sample report", "⚠️ 节点采集不完整"]
        assert flow._observation is not None
        assert flow._observation.read().close_reason == "timeout"
    finally:
        if not execution.done():
            execution.cancel()
        await asyncio.gather(execution, return_exceptions=True)


@pytest.mark.asyncio
async def test_close_flushes_each_sources_unfinished_window(tmp_path):
    path = tmp_path / "script.log"
    session = await LogFlowSession.open(
        PipelineSpec(
            file=FileInput(path=str(path)),
            accept_push=True,
            windows=(
                WindowRule(
                    start="begin", extract=r"$(item:(\d+))", node_type="success"
                ),
            ),
        )
    )
    try:
        append(path, "begin\nitem:1\n")
        assert session.submit(TextRecord(text="begin"))
        assert session.submit(TextRecord(text="item:2"))
        summary = await session.close(timeout=WORKER_TEST_TIMEOUT)
        assert summary.complete
        assert {(node.source, node.text) for node in summary.nodes} == {
            ("file", "1"),
            ("push", "2"),
        }
    finally:
        await session.close(timeout=0)


@pytest.mark.asyncio
async def test_worker_loads_native_extension_from_plugin_package(tmp_path):
    import _socket

    origin = getattr(_socket, "__file__", None)
    if origin is None:
        pytest.skip("当前 Python 将 socket 编译为内置模块")
    package = tmp_path / "native_probe"
    package.mkdir()
    shutil.copyfile(origin, package / Path(origin).name)
    (package / "__init__.py").write_text(
        "from . import _socket\n"
        "def extract(text, _args): return f'{text}:{int(_socket.AF_INET)}'\n",
        encoding="utf-8",
    )
    session = await LogFlowSession.open(
        PipelineSpec(
            accept_push=True,
            rules=(
                LineRule(
                    match="^node", extract="$().probe:extract()", node_type="普通"
                ),
            ),
            functions=(
                FunctionRef(
                    name="probe:extract", module="native_probe", attribute="extract"
                ),
            ),
            plugin_package=WorkerPluginPackage(
                name="native_probe",
                import_root=str(tmp_path),
                dependency_root=str(tmp_path),
                sdk_root=str(tmp_path),
            ),
        )
    )
    try:
        assert session.push_reporter().text("node") is SubmitResult.ACCEPTED
        summary = await session.close(timeout=WORKER_TEST_TIMEOUT)
        assert summary.complete
        assert [node.text for node in summary.nodes] == [f"node:{int(_socket.AF_INET)}"]
    finally:
        await session.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_stop", [False, True], ids=["timeout", "cancel"])
async def test_stop_waits_for_monitor_cancellation_cleanup(monkeypatch, cancel_stop):
    from app.utils.common.log import flow_monitor

    async def display(_lines, _latest_time):
        pass

    monitor = LogMonitor((0, 0), "", display, on_raw_line=lambda _: None)
    incomplete = []
    monitor.on_raw_incomplete = incomplete.append
    started = asyncio.Event()
    cleaned_up = asyncio.Event()
    release = asyncio.Event()

    async def read():
        try:
            started.set()
            await asyncio.Future()
        finally:
            cleaned_up.set()
            await release.wait()

    monitored = asyncio.create_task(read())
    monitor.task = monitored
    await asyncio.wait_for(started.wait(), 2)
    monkeypatch.setattr(flow_monitor, "_STOP_DRAIN_SECONDS", 0.2)
    stopping = asyncio.create_task(monitor.stop())
    if cancel_stop:
        await asyncio.sleep(0)
        stopping.cancel()
    try:
        await asyncio.wait_for(cleaned_up.wait(), 2)
        assert not stopping.done()
        assert monitor.task is monitored
    finally:
        release.set()
        if cancel_stop:
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(stopping, 2)
        else:
            await asyncio.wait_for(stopping, 2)
        await asyncio.gather(monitored, return_exceptions=True)
    assert monitored.done() and monitor.task is None
    assert len(incomplete) == 1


@pytest.mark.parametrize("mode", ["逐条", "汇总"])
def test_rendered_reports_mask_credentials(mode):
    from app.utils.common.log_flow.observation import Node, SessionSummary

    sample = "task finished token=example_private_value"
    summary = SessionSummary(
        reason="complete",
        nodes=(Node(sequence=1, node_type="step", text=sample, source="push"),),
        report_entries=(ReportEntry(node_type="step", text=sample, status="success"),),
    )
    for result in (summary, SessionSummary(reason="complete", nodes=summary.nodes)):
        [line] = render_node_details(result, mode=mode)
        assert "task finished" in line
        assert "example_private_value" not in line


def test_no_inode_rotation_skips_shorter_backup(tmp_path, monkeypatch):
    from app.utils.common.log import flow_file

    active = tmp_path / "script.log"
    active.write_text("already-processed-line\n", encoding="utf-8")
    active.with_suffix(".log.bak").write_text("old backup\n", encoding="utf-8")
    identities = iter(((0, 1), (0, 2)))
    monkeypatch.setattr(flow_file, "file_identity", lambda _: next(identities))
    source = FlowFileSource(active)
    source.open()
    active.write_text("new line\n", encoding="utf-8")
    assert [line.rstrip() for line in source.read_new()] == ["new line"]
    assert source.rotation_gap
