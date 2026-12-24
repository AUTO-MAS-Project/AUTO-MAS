"""声明式文本节点处理；每个来源独立保留多行窗口。"""

import re
from collections.abc import Iterable, Iterator, Mapping
from datetime import datetime
from importlib import import_module
from typing import Protocol, cast, runtime_checkable

from pydantic import TypeAdapter

from app.utils.common.constants import ANSI_ESCAPE_RE
from app.utils.common.expression import (
    CompiledExpression,
    ExpressionError,
    ExpressionFunction,
    compile_expression,
)
from app.utils.common.log.flow_file import LogReadLimitExceeded
from app.utils.common.log.hooks import make_line_hook
from app.utils.common.log.monitor import strptime
from app.utils.common.log.patterns import (
    MultiLineAggregator,
    RegexMatcher,
    WindowClose,
    WindowResult,
    apply_patterns,
    flush_patterns,
    load_patterns,
)

from .contracts import (
    MAX_FRAME_BYTES,
    FunctionRef,
    LinePreprocessor,
    LineRule,
    PipelineSpec,
    ReportedRecord,
    TimeSpec,
    WindowRule,
    WithdrawnRecord,
)
from .observation import DurationMs, ReportedNodeKey
from .timing import EventClock, EventTime, elapsed_ms

type ProcessorOutput = tuple[str, str] | ReportedRecord | WithdrawnRecord


class TextProcessor(Protocol):
    """单来源处理实例。可实现 open()，在 worker 就绪前初始化。

    close() 也承担部分初始化失败后的清理。
    """

    def process(self, line: str) -> Iterable[ProcessorOutput]: ...

    def close(self) -> Iterable[ProcessorOutput]: ...


@runtime_checkable
class OpenableProcessor(Protocol):
    def open(self) -> None: ...


def load_functions(refs: tuple[FunctionRef, ...]) -> dict[str, ExpressionFunction]:
    """解析宿主提供的可信工厂快照；不读取配置或初始化宿主。"""
    functions: dict[str, ExpressionFunction] = {}
    for ref in refs:
        if ref.name in functions:
            raise ValueError(f"重复的表达式函数：{ref.name}")
        implementation = getattr(import_module(ref.module), ref.attribute)
        if not callable(implementation):
            raise TypeError(f"表达式函数不可调用：{ref.name}")
        functions[ref.name] = cast(ExpressionFunction, implementation)
    return functions


_KEY: TypeAdapter[str] = TypeAdapter(ReportedNodeKey)
_DURATION: TypeAdapter[int] = TypeAdapter(DurationMs)


class RuleRecord(ReportedRecord, frozen=True):
    """规则命中时的内部证据，不把原文或提取表达式交给宿主。"""

    closed_by: WindowClose | None = None
    inline: bool = False
    uncertain: bool = False
    window_ms: int | None = None


class _Binding:
    def __init__(
        self,
        rule: LineRule | WindowRule,
        default_time: TimeSpec | None,
        functions: Mapping[str, ExpressionFunction],
    ):
        self.rule = rule
        self.spec = rule.timestamp or default_time
        self.expressions: dict[str, CompiledExpression] = {}
        self.invalid_expression = False
        for name, expr in (
            ("item_key", rule.item_key_extract),
            ("node_id", rule.node_id_extract),
            ("duration_ms", rule.duration_ms_extract),
        ):
            if expr is not None:
                try:
                    self.expressions[name] = compile_expression(
                        expr, extensions=functions, strict_functions=True
                    )
                except ExpressionError:
                    self.invalid_expression = True
        self.pending: list[tuple[str, EventTime]] = []

    def record(
        self,
        text: str,
        raw: str,
        event: EventTime,
        *,
        closed_by: WindowClose | None = None,
        window_ms: int | None = None,
    ) -> RuleRecord:
        item_key, node_id = self.rule.item_key, self.rule.node_id
        duration = None
        forced = closed_by is not None and closed_by != "end"
        uncertain = (
            self.invalid_expression
            or forced
            or (self.spec is not None and event.value is None)
        )
        for name, expr in self.expressions.items():
            try:
                value = expr.extract(raw)
                if name == "item_key":
                    item_key = _KEY.validate_python(value, strict=True)
                elif name == "node_id":
                    node_id = _KEY.validate_python(value, strict=True)
                else:
                    if not re.fullmatch(r"[0-9]+", value):
                        raise ValueError("耗时必须是非负整数")
                    duration = _DURATION.validate_python(int(value))
            except Exception:
                # 可选表达式（包括插件函数）失败不应丢掉原有展示节点。
                uncertain = True
        return RuleRecord(
            node_type=self.rule.node_type,
            text=text,
            status=self.rule.status,
            node_id=node_id,
            item_key=item_key,
            uncertain=uncertain,
            duration_ms=None if forced else duration,
            closed_by=closed_by,
            timestamp=event.value,
            inline=event.inline,
            window_ms=window_ms,
        )

    def window_record(self, result: WindowResult) -> RuleRecord:
        raw = "\n".join(line for line, _ in self.pending) if self.expressions else ""
        start, end = self.pending[0][1], self.pending[-1][1]
        if result.closed_by != "end":
            end = EventTime(None)
        record = self.record(
            result.text,
            raw,
            end,
            closed_by=result.closed_by,
            window_ms=elapsed_ms(start, end),
        )
        if self.spec is not None and start.value is None:
            return record.model_copy(update={"uncertain": True})
        return record


class RuleNodeProcessor:
    def __init__(
        self, config: PipelineSpec, functions: Mapping[str, ExpressionFunction]
    ) -> None:
        self.strip_ansi = config.strip_ansi
        self.preprocess: LinePreprocessor | None = None
        if (ref := config.preprocess) is not None:
            implementation = getattr(import_module(ref.module), ref.attribute)
            if not callable(implementation):
                raise TypeError(f"行预处理器不可调用：{ref.name}")
            self.preprocess = cast(LinePreprocessor, implementation)
        self.rules = [
            (
                RegexMatcher(
                    match=re.compile(rule.match),
                    extract=compile_expression(rule.extract, extensions=functions)
                    if rule.extract
                    else None,
                    log_type=rule.node_type,
                ),
                _Binding(rule, config.timestamp, functions),
            )
            for rule in config.rules
        ]
        self.windows = [
            (
                MultiLineAggregator(
                    start_re=re.compile(rule.start),
                    end_re=re.compile(rule.end) if rule.end else None,
                    extract_expr=compile_expression(rule.extract, extensions=functions)
                    if rule.extract
                    else None,
                    max_lines=rule.max_lines,
                    log_type=rule.node_type,
                ),
                _Binding(rule, config.timestamp, functions),
            )
            for rule in config.windows
        ]

        self.clocks = {
            spec: EventClock(spec)
            for spec in {binding.spec for _, binding in [*self.rules, *self.windows]}
            if spec is not None
        }

    def process(
        self, line: str, *, timestamp: float | None = None
    ) -> Iterator[ReportedRecord]:
        line = line.strip()
        if not line:
            return
        if len(line.encode("utf-8")) >= MAX_FRAME_BYTES:
            raise LogReadLimitExceeded("单行日志超出处理容量")
        if self.strip_ansi:
            line = ANSI_ESCAPE_RE.sub("", line).strip()
            if not line:
                return
        raw = line
        # 时间与原文先于插件预处理捕获，同一来源的同一种格式每行只推进一次。
        times = {spec: clock.parse(raw) for spec, clock in self.clocks.items()}

        def event_for(binding: _Binding) -> EventTime:
            if timestamp is not None or binding.spec is None:
                return EventTime(timestamp)
            return times[binding.spec]

        if self.preprocess is not None:
            processed = self.preprocess(line)
            if not processed:
                return
            if len(processed.encode("utf-8")) >= MAX_FRAME_BYTES:
                raise LogReadLimitExceeded("预处理后的日志超出处理容量")
            line = processed
        match_line = line.strip()
        for matcher, binding in self.rules:
            if text := matcher.apply(match_line):
                yield binding.record(text, raw, event_for(binding))
                break
        for window, binding in self.windows:
            result = window.apply_detailed(line)
            current = (raw, event_for(binding))
            if result is not None:
                if result.closed_by != "restart":
                    binding.pending.append(current)
                yield binding.window_record(result)
            # 即使展示表达式为空、未产生结果，也要与聚合器同步重开和清空。
            if window.pending_lines <= 1:
                binding.pending.clear()
            if window.pending_lines:
                binding.pending.append(current)

    def close(self) -> Iterator[ReportedRecord]:
        for window, binding in self.windows:
            if result := window.flush_detailed():
                yield binding.window_record(result)
            binding.pending.clear()


class GeneralRuleProcessor:
    """复用 WebUI 规则的匹配顺序、停用项和预处理语义。"""

    def __init__(
        self, patterns: str, hooks: str, *, log_time: tuple[int, int, str] | None
    ) -> None:
        self.rules = load_patterns(patterns)
        self.hook = make_line_hook(hooks)
        self.log_time = log_time
        if len(self.rules) > 100 or any(
            isinstance(rule, MultiLineAggregator) and rule.max_lines > 100
            for rule in self.rules
        ):
            raise LogReadLimitExceeded("通用脚本规则数或多行窗口超过处理容量")

    def process(self, line: str) -> Iterator[tuple[str, str]]:
        processed = self.hook(line) if self.hook is not None else line
        if processed is None:
            return
        if len(processed.encode("utf-8")) >= MAX_FRAME_BYTES:
            raise LogReadLimitExceeded("单行日志超出处理容量")
        result = apply_patterns(processed, matchers=self.rules)
        if result is None:
            return
        node_type, text = result
        if self.log_time is not None:
            start, end, time_format = self.log_time
            try:
                timestamp = strptime(processed[start:end], time_format, datetime.now())
            except ValueError:
                pass
            else:
                # 通用脚本在两种通知排版里都保留正文的时间前缀。
                text = f"{timestamp:%H:%M} - {text}"
        yield node_type, text

    def close(self) -> list[tuple[str, str]]:
        return flush_patterns(self.rules)
