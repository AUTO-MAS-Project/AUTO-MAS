"""声明式文本节点处理；每个来源独立保留多行窗口。"""

import re
from collections.abc import Iterable, Iterator, Mapping
from importlib import import_module
from typing import Protocol, cast, runtime_checkable

from app.utils.common.expression import ExpressionFunction, compile_expression
from app.utils.common.log.flow_file import LogReadLimitExceeded
from app.utils.common.log.patterns import MultiLineAggregator, RegexMatcher

from .contracts import (
    MAX_FRAME_BYTES,
    FunctionRef,
    LinePreprocessor,
    PipelineSpec,
    ReportedRecord,
    WithdrawnRecord,
)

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


class RuleNodeProcessor:
    def __init__(
        self, config: PipelineSpec, functions: Mapping[str, ExpressionFunction]
    ) -> None:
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
                rule.status,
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
                rule.status,
            )
            for rule in config.windows
        ]

    def process(self, line: str) -> Iterator[ReportedRecord]:
        line = line.strip()
        if not line:
            return
        if len(line.encode("utf-8")) >= MAX_FRAME_BYTES:
            raise LogReadLimitExceeded("单行日志超出处理容量")
        if self.preprocess is not None:
            processed = self.preprocess(line)
            if not processed:
                return
            if len(processed.encode("utf-8")) >= MAX_FRAME_BYTES:
                raise LogReadLimitExceeded("预处理后的日志超出处理容量")
            line = processed
        match_line = line.strip()
        for matcher, status in self.rules:
            if text := matcher.apply(match_line):
                yield ReportedRecord(
                    node_type=matcher.log_type, text=text, status=status
                )
                break
        for window, status in self.windows:
            if text := window.apply(line):
                yield ReportedRecord(
                    node_type=window.log_type, text=text, status=status
                )

    def close(self) -> Iterator[ReportedRecord]:
        for window, status in self.windows:
            if text := window.flush():
                yield ReportedRecord(
                    node_type=window.log_type, text=text, status=status
                )
