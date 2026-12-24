"""独立 LogFlow 工具通过真实 Windows/Linux 子进程采集日志。"""

import asyncio
import re

import pytest

from app.utils.common.log.patterns import MultiLineAggregator, WindowResult
from app.utils.common.log_flow.analysis import analyze_logs
from app.utils.common.log_flow.contracts import FileInput, LineRule, WindowRule
from app.utils.common.log_flow.declaration import SimpleFlowDeclaration
from app.utils.common.log_flow.push import SubmitResult


def test_window_result_tracks_its_own_lines_and_closing_reason():
    window = MultiLineAggregator(re.compile("^begin"), re.compile("end$"), max_lines=3)
    assert window.apply_detailed("begin 1") is None
    assert window.apply_detailed("part") is None
    assert window.apply_detailed("begin 2") == WindowResult(
        "begin 1\npart", "begin 1", "part", "restart"
    )
    assert window.apply_detailed("middle") is None
    assert window.apply_detailed("last") == WindowResult(
        "begin 2\nmiddle\nlast", "begin 2", "last", "limit"
    )
    assert window.apply_detailed("begin end") == WindowResult(
        "begin end", "begin end", "begin end", "end"
    )
    assert window.apply("begin 3") is None
    assert window.flush_detailed() == WindowResult(
        "begin 3", "begin 3", "begin 3", "eof"
    )
    assert window.flush() is None
    assert window.apply("begin end") == "begin end"


@pytest.mark.asyncio
async def test_forced_window_does_not_borrow_next_event_timestamp():
    declaration = SimpleFlowDeclaration(
        windows=(
            WindowRule(start="^begin", end="^end", node_type="step", status="success"),
        )
    )
    async with analyze_logs(declaration, accept_push=True) as flow:
        assert flow.reporter is not None
        for index, line in enumerate(("begin 1", "begin 2", "end", "begin 3"), 1):
            assert flow.reporter.text(line, timestamp=index) == SubmitResult.ACCEPTED
    assert flow.result is not None and flow.result.complete
    assert [
        flow.observation.is_forced_window(n.sequence) for n in flow.result.nodes
    ] == [True, False, True]
    assert [(node.text, node.timestamp, node.status) for node in flow.result.nodes] == [
        ("begin 1", None, "success"),
        ("begin 2\nend", 3, "success"),
        ("begin 3", None, "success"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("strip", [True, False])
async def test_file_and_push_ansi_normalization_is_opt_in(tmp_path, strip):
    path = tmp_path / "colour.log"
    line = "\x1b[31mready\x1b[0m"
    path.write_bytes((line + "\n").encode())
    declaration = SimpleFlowDeclaration(
        rules=(LineRule(match="ready", node_type="step"),), strip_ansi=strip
    )
    async with analyze_logs(
        declaration,
        file=FileInput(path=str(path), start_from_end=False),
        accept_push=True,
    ) as flow:
        assert flow.reporter is not None
        assert flow.reporter.text(line) == SubmitResult.ACCEPTED
    assert flow.result is not None and flow.result.complete
    expected = "ready" if strip else line
    assert {(node.source, node.text) for node in flow.result.nodes} == {
        ("file", expected),
        ("push", expected),
    }
    assert path.read_bytes() == (line + "\n").encode()


@pytest.mark.asyncio
async def test_analysis_flushes_accepted_lines_when_the_caller_is_cancelled():
    declaration = SimpleFlowDeclaration(
        rules=(LineRule(match=r"^ready:", node_type="step", status="success"),),
    )
    started = asyncio.Event()
    finished = asyncio.Event()

    async def run() -> None:
        try:
            async with analyze_logs(
                declaration, accept_push=True, close_timeout=10
            ) as analysis:
                assert analysis.reporter is not None
                started.set()
                try:
                    await finished.wait()
                finally:
                    assert (
                        analysis.reporter.text("ready: last line")
                        == SubmitResult.ACCEPTED
                    )
        finally:
            assert analysis.result is not None and analysis.result.complete
            assert [node.text for node in analysis.result.nodes] == ["ready: last line"]
            for mode in ("逐条", "汇总"):
                assert "ready: last line" in "\n".join(analysis.report_lines(mode=mode))

    task = asyncio.create_task(run())
    async with asyncio.timeout(5):
        await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
