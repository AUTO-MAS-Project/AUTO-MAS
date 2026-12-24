"""规则、主动上报与独立采集进程间的私有证据契约。"""

import json
from datetime import UTC, date, datetime

import pytest
from auto_mas_core.log_flow import (
    FileInput,
    FunctionRef,
    LineRule,
    SimpleFlowDeclaration,
    SubmitResult,
    TimeSpec,
    WindowRule,
    analyze_logs,
)
from pydantic import ValidationError

from app.utils.common.log_flow.contracts import (
    PipelineSpec,
    ReportedRecord,
    encode_input,
    encode_observed,
    encode_start,
)
from app.utils.common.log_flow.observation import Node, NodeMeta
from app.utils.common.log_flow.push import GuardedReporter
from app.utils.common.log_flow.timing import EventClock

TIME = TimeSpec(
    pattern=r"(?P<ts>\d\d:\d\d:\d\d)",
    format="%H:%M:%S",
    anchor_date=date(2026, 12, 31),
    timezone="UTC",
    rollover=True,
)


def test_time_and_rule_validation():
    for pattern in ("(", "no-group", "(?P<wrong>.*)", "(?P<ts>.)(?P<extra>.)"):
        with pytest.raises(ValidationError):
            TimeSpec(pattern=pattern, format="%H")
    with pytest.raises(ValidationError):
        TimeSpec(pattern=TIME.pattern, format=TIME.format, timezone="invalid/zone")
    for rule, start in ((LineRule, {"match": "x"}), (WindowRule, {"start": "x"})):
        for name in ("node_id", "item_key"):
            with pytest.raises(ValidationError):
                rule.model_validate(
                    {**start, "node_type": "step", name: "a", name + "_extract": "$(x)"}
                )
            with pytest.raises(ValidationError):
                rule.model_validate({**start, "node_type": "step", name: "bad/key"})
    assert (
        EventClock(TIME.model_copy(update={"anchor_date": None}))
        .parse("00:00:01")
        .value
        is None
    )
    clock = EventClock(TIME)
    first = clock.parse("23:59:58").value
    assert clock.parse("23:59:57").value == first - 1
    assert clock.parse("invalid").value is None
    assert clock.parse("00:00:01").value == first + 3
    fixed = EventClock(TIME.model_copy(update={"rollover": False}))
    fixed.parse("23:59:58")
    assert fixed.parse("00:00:01").value < first


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("events", "expected_ms", "end"),
    [
        (
            ("start", "info", "info", "done"),
            4000,
            datetime(2027, 1, 1, 0, 0, 2, tzinfo=UTC),
        ),
        (
            ("info", "info", "start", "done"),
            3000,
            datetime(2027, 1, 1, 0, 0, 2, tzinfo=UTC),
        ),
        (
            ("start", "info", "done", "info"),
            1000,
            datetime(2026, 12, 31, 23, 59, 59, tzinfo=UTC),
        ),
    ],
)
async def test_late_line_after_midnight_uses_previous_day(events, expected_ms, end):
    declaration = SimpleFlowDeclaration(
        timestamp=TIME,
        rules=(
            LineRule(match="start", node_type="step", node_id="job", status="running"),
            LineRule(match="done", node_type="step", node_id="job", status="success"),
        ),
    )
    stamps = ("23:59:58", "00:00:01", "23:59:59", "00:00:02")
    async with analyze_logs(declaration, accept_push=True) as flow:
        assert flow.reporter is not None
        for stamp, event in zip(stamps, events, strict=True):
            assert flow.reporter.text(f"{stamp} {event}") == SubmitResult.ACCEPTED
    assert flow.result and flow.result.complete
    (node,) = flow.result.nodes
    evidence = flow.observation.metadata_for(node.sequence)
    assert evidence.duration_ms == expected_ms
    assert evidence.event_timestamp == end.timestamp()


def test_midnight_lateness_is_bounded_and_requires_a_confirmed_rollover():
    clock = EventClock(TIME)
    clock.parse("00:00:01")
    assert (
        clock.parse("23:59:59").value
        == datetime(2026, 12, 31, 23, 59, 59, tzinfo=UTC).timestamp()
    )
    clock.parse("00:00:01")
    assert (
        clock.parse("23:55:01").value
        == datetime(2026, 12, 31, 23, 55, 1, tzinfo=UTC).timestamp()
    )
    assert (
        clock.parse("18:00:00").value
        == datetime(2027, 1, 1, 18, tzinfo=UTC).timestamp()
    )


def test_month_day_rollover_only_advances_year_on_large_backward_jump():
    spec = TimeSpec(
        pattern=r"(?P<ts>\d\d-\d\d \d\d:\d\d:\d\d)",
        format="%m-%d %H:%M:%S",
        anchor_date=date(2023, 12, 31),
        timezone="UTC",
        rollover=True,
    )
    clock = EventClock(spec)
    clock.parse("12-31 23:59:59")
    assert (
        clock.parse("12-30 08:00:00").value
        == datetime(2023, 12, 30, 8, tzinfo=UTC).timestamp()
    )
    assert (
        clock.parse("01-01 00:00:01").value
        == datetime(2024, 1, 1, 0, 0, 1, tzinfo=UTC).timestamp()
    )
    assert (
        clock.parse("12-31 23:59:59").value
        == datetime(2023, 12, 31, 23, 59, 59, tzinfo=UTC).timestamp()
    )
    assert (
        clock.parse("01-01 00:00:02").value
        == datetime(2024, 1, 1, 0, 0, 2, tzinfo=UTC).timestamp()
    )
    assert (
        clock.parse("02-29 12:00:00").value
        == datetime(2024, 2, 29, 12, tzinfo=UTC).timestamp()
    )
    fixed = EventClock(spec.model_copy(update={"rollover": False}))
    fixed.parse("12-31 23:59:59")
    assert (
        fixed.parse("01-01 00:00:01").value
        == datetime(2023, 1, 1, 0, 0, 1, tzinfo=UTC).timestamp()
    )


def test_legacy_frames_and_reporter_omit_new_options():
    spec = PipelineSpec(
        file=FileInput(path="a"),
        rules=(LineRule(match="x", node_type="step"),),
        windows=(WindowRule(start="x", node_type="step"),),
    )
    assert encode_start(spec) == (
        b'{"file":{"path":"a","start_from_end":true,"rotated_name":null,"start_cursor":null},'
        b'"rules":[{"match":"x","extract":"","node_type":"step","status":"info"}],'
        b'"windows":[{"start":"x","end":null,"extract":"","max_lines":50,"node_type":"step","status":"info"}],'
        b'"accept_push":false,"accept_mas":false,"functions":[],"preprocess":null,"postprocess":null,'
        b'"report_order":"first_seen","general_patterns":null,"general_hooks":"","general_log_time":null,'
        b'"processor":null,"source":null,"sink":null,"plugin_package":null}' + b"\n"
    )
    legacy = ReportedRecord(node_type="step", text="x")
    assert encode_input(legacy) == (
        b'{"kind":"reported","node_type":"step","text":"x","timestamp":null,"node_id":null,'
        b'"status":null,"attributes":[]}' + b"\n"
    )
    node = Node(sequence=1, node_type="step", source="push", text="x")
    assert encode_observed(node, metadata=NodeMeta()) == encode_observed(node)
    assert "metadata" not in json.loads(encode_observed(node))

    class Legacy:
        def node(self, node_type, text, *, timestamp, node_id, status, attributes):
            return SubmitResult.ACCEPTED

    assert (
        GuardedReporter(Legacy(), lambda: True).node("step", "x")
        == SubmitResult.ACCEPTED
    )


@pytest.mark.asyncio
async def test_push_occurrence_duration_precedence_and_withdrawal():
    async with analyze_logs(SimpleFlowDeclaration(), accept_push=True) as flow:
        reporter = flow.reporter
        assert reporter is not None
        for invalid in (-1, True, 1.0, "2", 2**63):
            assert (
                reporter.node("step", "x", duration_ms=invalid) == SubmitResult.INVALID
            )
        assert reporter.node("step", "x", item_key="bad/key") == SubmitResult.INVALID

        def send(status, timestamp, **kw):
            assert (
                reporter.node(
                    "step", "x", timestamp=timestamp, node_id="id", status=status, **kw
                )
                == SubmitResult.ACCEPTED
            )

        send("running", 0, item_key="daily")
        send("running", 1)
        send("success", 1.25)
        send("running", 4, item_key="daily")
        send("failed", 5, duration_ms=0)
        send("running", 6, item_key="daily")
        assert reporter.withdraw("id") == SubmitResult.ACCEPTED
        send("success", 9)
        send("running", 10)
        send("exception", 9)
        send("running", None)
        send("running", 11)
        send("skipped", 12)
    assert flow.result and flow.result.complete
    get = flow.observation.metadata_for
    assert get(3) == NodeMeta(
        item_key="daily",
        duration_ms=1250,
        duration_source="event",
        event_timestamp=1.25,
    )
    assert get(5) == NodeMeta(
        item_key="daily",
        duration_ms=0,
        duration_source="reported",
        occurrence=2,
        event_timestamp=5,
    )
    assert get(7) == NodeMeta(item_key="daily", occurrence=3)
    assert get(8).occurrence == 4
    assert all(get(i).duration_ms is None for i in (8, 10, 13))
    with pytest.raises(IndexError):
        get(0)
    with pytest.raises(ValidationError):
        get(3).item_key = "new"


@pytest.mark.asyncio
async def test_binding_before_preprocessing_rollover_and_clock_separation():
    declaration = SimpleFlowDeclaration(
        timestamp=TIME.model_copy(
            update={"pattern": r"^<span>\w+ (?P<ts>\d\d:\d\d:\d\d)"}
        ),
        strip_ansi=True,
        preprocess=FunctionRef(
            name="strip",
            module="tests.support.log_flow_functions",
            attribute="strip_sample_span",
        ),
        rules=tuple(
            LineRule(
                match=f"^{name}",
                node_type="step",
                status=status,
                extract='"display"',
                item_key_extract=r"$(key=(\w+))",
                node_id_extract=r"$(id=(\w+))",
            )
            for name, status in (("start", "running"), ("done", "success"))
        ),
    )
    async with analyze_logs(declaration, accept_push=True) as flow:
        assert flow.reporter is not None
        for name, time, stamp in (
            ("start", "23:59:59", None),
            ("done", "00:00:02", None),
            ("start", "00:00:03", 0),
            ("done", "00:00:04", None),
        ):
            line = f"\x1b[31m<span>{name} {time} key=daily id=work</span>\x1b[0m"
            assert flow.reporter.text(line, timestamp=stamp) == SubmitResult.ACCEPTED
    assert flow.result and flow.result.complete
    get = flow.observation.metadata_for
    assert (
        get(2).event_timestamp == datetime(2027, 1, 1, 0, 0, 2, tzinfo=UTC).timestamp()
    )
    assert get(2).duration_ms == 3000 and get(2).item_key == "daily"
    assert get(3).event_timestamp == 0 and get(4).duration_ms is None
    assert [(n.node_id, n.text) for n in flow.result.nodes] == [
        ("push/work", "display")
    ]


@pytest.mark.asyncio
async def test_window_extracts_original_text_and_rejects_forced_success():
    declaration = SimpleFlowDeclaration(
        windows=(
            WindowRule(
                start="^begin",
                end="^end",
                node_type="step",
                status="success",
                timestamp=TIME,
                item_key_extract=r"$(^begin [\d:]+ key=(\w+))",
                node_id="job",
                extract='"shown"',
            ),
        ),
        rules=(
            LineRule(
                match="^sample",
                node_type="sample",
                status="success",
                item_key_extract=r"$(key=(\S+))",
                duration_ms_extract=r"$(ms=(\S+))",
                extract='"sample"',
            ),
        ),
    )
    async with analyze_logs(declaration, accept_push=True) as flow:
        assert flow.reporter is not None
        for line in (
            "begin 23:59:59 key=A",
            "end 00:00:01",
            "begin 00:00:02 key=B",
            "begin 00:00:03 key=C",
            "sample key=test ms=0",
            "sample key=bad/key ms=-1",
            "sample key=C ms=9223372036854775808",
        ):
            assert flow.reporter.text(line) == SubmitResult.ACCEPTED
    assert flow.result and flow.result.complete
    get = flow.observation.metadata_for
    assert (get(1).item_key, get(1).duration_ms, get(1).duration_source) == (
        "A",
        2000,
        "event",
    )
    assert (get(2).item_key, get(6).item_key) == ("B", "C")
    assert all(
        get(i).forced_window and get(i).uncertain and get(i).duration_ms is None
        for i in (2, 6)
    )
    assert get(3).duration_ms == 0 and get(3).duration_source == "reported"
    assert get(4).uncertain and get(4).item_key is None
    assert get(5).uncertain and get(5).duration_ms is None
    assert [n.text for n in flow.result.nodes] == [
        "shown",
        "sample",
        "sample",
        "sample",
    ]


@pytest.mark.asyncio
async def test_file_read_time_is_display_only_and_sources_never_pair(tmp_path):
    path = tmp_path / "old.log"
    path.write_bytes(b"start\ndone\n")
    declaration = SimpleFlowDeclaration(
        rules=(
            LineRule(match="start", node_id="x", node_type="step", status="running"),
            LineRule(match="done", node_id="x", node_type="step", status="success"),
        )
    )
    async with analyze_logs(
        declaration,
        file=FileInput(path=str(path), start_from_end=False),
        accept_push=True,
    ) as flow:
        assert flow.reporter is not None
        assert flow.reporter.text("done", timestamp=5) == SubmitResult.ACCEPTED
    assert flow.result and flow.result.complete
    assert {n.node_id for n in flow.result.nodes} == {"push/x", "file/x"}
    for n in flow.observation.changes_since(0):
        assert n.timestamp is not None
        meta = flow.observation.metadata_for(n.sequence)
        assert meta.duration_ms is None
        assert meta.event_timestamp == (5 if n.source == "push" else None)


@pytest.mark.asyncio
async def test_explicit_window_timestamps_and_failed_dynamic_selectors():
    declaration = SimpleFlowDeclaration(
        timestamp=TIME,
        windows=(
            WindowRule(start="start", end="end", item_key="daily", node_type="window"),
        ),
        rules=(
            LineRule(match="invalid", node_type="bad", node_id_extract="$(("),
            LineRule(
                match="override",
                node_type="full",
                timestamp=TimeSpec(
                    pattern=r"(?P<ts>\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)",
                    format="%Y-%m-%d %H:%M:%S",
                    timezone="Asia/Shanghai",
                ),
            ),
        ),
    )
    async with analyze_logs(declaration, accept_push=True) as flow:
        assert flow.reporter is not None
        for line, stamp in (
            ("start 23:59:59", 0),
            ("end 00:00:10", 2),
            ("start 00:00:11", 3),
            ("end 00:00:13", None),
            ("invalid 00:00:14", None),
            ("override 2026-01-02 08:00:00", None),
        ):
            assert flow.reporter.text(line, timestamp=stamp) == SubmitResult.ACCEPTED
    assert flow.result and flow.result.complete
    get = flow.observation.metadata_for
    assert get(1).duration_ms == 2000 and get(1).event_timestamp == 2
    assert get(2).duration_ms is None
    assert get(3).uncertain and flow.result.nodes[2].text == "invalid 00:00:14"
    assert get(4).event_timestamp == datetime(2026, 1, 2, tzinfo=UTC).timestamp()
