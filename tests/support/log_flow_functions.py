"""仅为真实 worker 集成测试提供可导入的函数实现。"""

import os
import time
from collections.abc import Mapping
from pathlib import Path

from pydantic import JsonValue

from app.utils.common.log_flow.contracts import ReportedRecord, TextRecord
from app.utils.common.log_flow.observation import Node, ReportEntry


def report_worker_pid(_text: str, _args: list[str | int]) -> str:
    return str(os.getpid())


class _PrefixProcessor:
    def __init__(self, prefix: str, release_marker: Path | None) -> None:
        self.prefix = prefix
        self.release_marker = release_marker

    def open(self) -> None:
        self.count = 0

    def process(self, line: str):
        if line == "crash":
            raise RuntimeError("sample processor failed")
        if line.startswith("done:"):
            self.count += 1
            yield "普通", f"{self.prefix}{line.strip().removeprefix('done:')}"

    def close(self):
        if self.release_marker is not None:
            self.release_marker.write_text("released", encoding="utf-8")
        yield "普通", f"合计: {self.count}"


def prefix_processor(options: Mapping[str, JsonValue]) -> _PrefixProcessor:
    prefix = options["prefix"]
    assert isinstance(prefix, str)
    marker = options.get("release_marker")
    return _PrefixProcessor(prefix, Path(str(marker)) if marker is not None else None)


class _SampleSource:
    def open(self):
        self.pending = True

    def poll(self):
        if self.pending:
            self.pending = False
            yield TextRecord(text="done:sample", source="mas")

    def close(self):
        yield ReportedRecord(node_type="普通", text="source tail")


class _SampleSink:
    def __init__(self, path: Path, mode: str) -> None:
        self.path = path
        self.mode = mode

    def open(self):
        self.path.write_text(f"pid:{os.getpid()}\n", encoding="utf-8")
        if self.mode == "fail_open":
            raise RuntimeError("sample sink failed during open")

    def write(self, node: Node):
        if self.mode == "fail":
            raise RuntimeError("sample sink failed")
        if self.mode == "block":
            time.sleep(60)
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(f"{node.source}:{node.text}\n")

    def close(self):
        if self.mode == "block_close":
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write("closing\n")
            time.sleep(60)
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write("closed\n")
        if self.mode == "fail_close":
            raise RuntimeError("sample sink failed during close")


def sample_source(_options: Mapping[str, JsonValue]) -> _SampleSource:
    return _SampleSource()


def oversized_source(_options: Mapping[str, JsonValue]) -> _SampleSource:
    class OversizedSource(_SampleSource):
        def poll(self):
            return ()

        def close(self):
            yield TextRecord(text="x" * 65536)
            yield TextRecord(text="done:tail")

    return OversizedSource()


def blocking_start_source(options: Mapping[str, JsonValue]) -> _SampleSource:
    Path(str(options["pid_path"])).write_text(str(os.getpid()), encoding="utf-8")
    time.sleep(60)
    return _SampleSource()


def sample_sink(options: Mapping[str, JsonValue]) -> _SampleSink:
    return _SampleSink(Path(str(options["path"])), str(options["mode"]))


class _FailingInitializer:
    def __init__(self, path: Path) -> None:
        self.path = path

    def open(self) -> None:
        self.path.write_text("opened\n", encoding="utf-8")
        raise RuntimeError("sample input failed during open")

    def poll(self):
        raise AssertionError("source must not poll after failed open")

    def process(self, _line: str):
        raise AssertionError("processor must not process after failed open")

    def close(self):
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write("closed\n")
        return (ReportedRecord(node_type="普通", text="unfinished tail"),)


def failing_initializer(options: Mapping[str, JsonValue]) -> _FailingInitializer:
    return _FailingInitializer(Path(str(options["path"])))


def sample_report(_entries):
    return [ReportEntry(node_type="普通", text="sample report")]


def identity_report(entries):
    return entries


def strip_sample_span(line: str) -> str:
    return line.removeprefix("<span>").removesuffix("</span>")


def disabled_report(_entries):
    raise AssertionError("关闭通知时不得执行报告归并")


async def exercise_remote_analysis(worker):
    """由真实 L4 执行，两个本地包均不在分析进程继承的 PYTHONPATH 中。"""
    from auto_mas_core.log_flow import (
        FunctionRef,
        LineRule,
        LogFlow,
        LogMonitor,
        SimpleFlowDeclaration,
        SubmitResult,
        WorkerFactorySpec,
        WorkerPluginPackage,
        analyze_logs,
    )

    def ref(attribute, module="remote_flow_a"):
        return FunctionRef(
            name="probe:" + attribute, module=module, attribute=attribute
        )

    def factory(attribute, **options):
        return WorkerFactorySpec(
            factory=ref(attribute, "remote_flow_b"), options=options
        )

    sink = Path.cwd() / "sample.txt"
    async with analyze_logs(
        SimpleFlowDeclaration(
            processor=factory("prefix_processor", prefix="seen:"),
            postprocess=ref("disabled_report", "not_authorized"),
        ),
        source=factory("sample_source"),
        sink=factory("sample_sink", path=str(sink), mode="ok"),
        prepare_report=False,
        accept_push=True,
    ) as analysis:
        assert analysis.reporter.text("done:push") == SubmitResult.ACCEPTED
    assert analysis.result.complete and not analysis.result.sink_error
    assert "seen:push" in sink.read_text(encoding="utf-8")
    assert any(node.text == "source tail" for node in analysis.result.nodes)

    async with analyze_logs(SimpleFlowDeclaration(), accept_push=True) as pure:
        assert pure.reporter.node("step", "plain") == SubmitResult.ACCEPTED
    assert pure.result.complete

    async with analyze_logs(
        SimpleFlowDeclaration(preprocess=ref("strip_sample_span", "not_authorized")),
        accept_push=True,
    ) as denied:
        assert denied.reporter.text("ignored") == SubmitResult.CLOSED
    assert denied.result.reason == "worker_error"

    root = Path.cwd().parent / "remote_flow_a" / "src"
    async with analyze_logs(
        SimpleFlowDeclaration(postprocess=ref("identity_report")),
        accept_push=True,
        plugin_package=WorkerPluginPackage(
            name="remote_flow_a",
            import_root=str(root),
            sdk_root=str(root),
            dependency_root=str(root),
        ),
    ) as explicit:
        assert explicit.reporter.node("step", "legacy") == SubmitResult.ACCEPTED
    assert explicit.result.complete

    async def display(lines, timestamp):
        pass

    async def source(monitor):
        assert flow.reporter.text("<span>done</span>") == SubmitResult.ACCEPTED

    flow = LogFlow(
        LogMonitor((0, 0), "", display, source_runner=source),
        worker.user_info,
        SimpleFlowDeclaration(
            functions=(ref("extract"),),
            preprocess=ref("strip_sample_span", "remote_flow_b"),
            postprocess=ref("identity_report"),
            rules=(
                LineRule(
                    match="^done", extract="$().probe:extract()", node_type="step"
                ),
            ),
        ),
        accept_push=True,
    )
    await worker.spawn(flow)
    assert flow.result.complete
