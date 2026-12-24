"""LogFlow 会话的内部声明和进程消息。"""

import asyncio
import re
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Annotated, Any, Literal, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    BaseModel,
    Field,
    JsonValue,
    TypeAdapter,
    field_validator,
    model_validator,
)

from app.utils.common.log.flow_file import FileCursor, capture_file_cursor

from .observation import (
    DurationMs,
    LogTimestamp,
    Node,
    NodeAttributes,
    NodeDisplayStatus,
    NodeMeta,
    NodeSource,
    ReportedNodeKey,
    ReportEntry,
    ReportOrder,
)

# 进程管道的单条消息预算；不是日志文件或 SDK 限额。
MAX_FRAME_BYTES = 64 * 1024
MAX_PENDING_RECORDS = 64
MAX_NATIVE_PENDING_RECORDS = 2048
MAX_HOST_PENDING_BYTES = MAX_PENDING_RECORDS * MAX_FRAME_BYTES
MAX_NODE_FRAMES = 4096
MAX_NODE_BYTES = 4 * 1024 * 1024

type PostProcessor = Callable[[list[ReportEntry]], list[ReportEntry]]
type LinePreprocessor = Callable[[str], str | None]


class TimeSpec(BaseModel, frozen=True, extra="forbid"):
    pattern: str = Field(min_length=1)
    format: str = Field(min_length=1)
    anchor_date: date | None = None
    timezone: str | None = None
    rollover: bool = False

    @field_validator("pattern")
    @classmethod
    def validate_pattern(cls, value: str) -> str:
        try:
            groups = re.compile(value).groupindex
        except re.error as exc:
            raise ValueError("无效的时间正则表达式") from exc
        if set(groups) != {"ts"}:
            raise ValueError("时间正则需要唯一命名捕获组 ts")
        return value

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str | None) -> str | None:
        if value is not None:
            try:
                ZoneInfo(value)
            except (ValueError, ZoneInfoNotFoundError) as exc:
                raise ValueError("无效的 IANA 时区") from exc
        return value


class _RuleBinding(BaseModel, frozen=True):
    timestamp: TimeSpec | None = None
    item_key: ReportedNodeKey | None = None
    item_key_extract: str | None = Field(default=None, min_length=1)
    node_id: ReportedNodeKey | None = None
    node_id_extract: str | None = Field(default=None, min_length=1)
    duration_ms_extract: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def check_binding(self) -> Self:
        if self.item_key is not None and self.item_key_extract is not None:
            raise ValueError("item_key 与 item_key_extract 不能同时声明")
        if self.node_id is not None and self.node_id_extract is not None:
            raise ValueError("node_id 与 node_id_extract 不能同时声明")
        return self


class LineRule(_RuleBinding, frozen=True):
    match: str = Field(min_length=1)
    extract: str = ""
    node_type: str = Field(min_length=1)
    status: NodeDisplayStatus = "info"


class WindowRule(_RuleBinding, frozen=True):
    start: str = Field(min_length=1)
    end: str | None = None
    extract: str = ""
    max_lines: int = Field(default=50, ge=2, le=100)
    node_type: str = Field(min_length=1)
    status: NodeDisplayStatus = "info"


class FunctionRef(BaseModel, frozen=True):
    name: str = Field(min_length=1)
    module: str = Field(min_length=1)
    attribute: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")


class FileInput(BaseModel, frozen=True):
    path: str = Field(min_length=1)
    start_from_end: bool = True
    rotated_name: str | None = None
    start_cursor: FileCursor | None = None
    trailing_partial: Literal["ignore", "flush", "gap"] = "ignore"

    async def capture_start(self) -> Self:
        """在启动脚本之前固定本轮文件及字节起点。"""
        path = str(Path(self.path).absolute())
        cursor = await asyncio.to_thread(
            capture_file_cursor, path, start_from_end=self.start_from_end
        )
        return self.model_copy(update={"path": path, "start_cursor": cursor})


class WorkerFactorySpec(BaseModel, frozen=True):
    """宿主选出的工厂及可序列化参数，不是公开插件注册声明。"""

    factory: FunctionRef
    options: dict[str, JsonValue] = Field(default_factory=dict)


class WorkerPluginPackage(BaseModel, frozen=True):
    name: str
    import_root: str
    dependency_root: str
    sdk_root: str


ProcessorFactorySpec = WorkerFactorySpec


class PipelineSpec(BaseModel, frozen=True):
    timestamp: TimeSpec | None = None
    strip_ansi: bool = False
    file: FileInput | None = None
    rules: tuple[LineRule, ...] = ()
    windows: tuple[WindowRule, ...] = Field(default=(), max_length=16)
    accept_push: bool = False
    accept_mas: bool = False
    functions: tuple[FunctionRef, ...] = ()
    preprocess: FunctionRef | None = None
    postprocess: FunctionRef | WorkerFactorySpec | None = None
    report_order: ReportOrder = "first_seen"
    general_patterns: str | None = None
    general_hooks: str = ""
    general_log_time: tuple[int, int, str] | None = None
    processor: ProcessorFactorySpec | None = None
    source: WorkerFactorySpec | None = None
    sink: WorkerFactorySpec | None = None
    plugin_package: WorkerPluginPackage | None = None

    @model_validator(mode="after")
    def check_sources(self) -> Self:
        if (
            self.file is None
            and self.source is None
            and not (self.accept_push or self.accept_mas)
        ):
            raise ValueError("至少声明一个日志来源")
        if self.file is not None and not (
            self.rules
            or self.windows
            or self.general_patterns is not None
            or self.processor is not None
        ):
            raise ValueError("文件采集必须声明规则")
        if self.general_patterns is not None and (
            self.rules or self.windows or self.functions or self.preprocess is not None
        ):
            raise ValueError("通用脚本和专项规则必须选用一种处理方式")
        if self.processor is not None and (
            self.rules
            or self.windows
            or self.functions
            or self.preprocess is not None
            or self.general_patterns is not None
            or self.general_hooks
        ):
            raise ValueError("自定义处理器与内置处理规则不能同时使用")
        return self


class TextRecord(BaseModel, frozen=True):
    kind: Literal["text"] = "text"
    text: str
    source: Literal["push", "mas"] = "push"
    timestamp: LogTimestamp | None = None


class ReportedRecord(BaseModel, frozen=True):
    kind: Literal["reported"] = "reported"
    node_type: str = Field(min_length=1)
    text: str = Field(min_length=1)
    timestamp: LogTimestamp | None = None
    node_id: ReportedNodeKey | None = None
    status: NodeDisplayStatus | None = None
    attributes: NodeAttributes = ()
    item_key: ReportedNodeKey | None = None
    duration_ms: DurationMs | None = None


class WithdrawnRecord(BaseModel, frozen=True):
    kind: Literal["withdrawn"] = "withdrawn"
    node_id: ReportedNodeKey


type InputRecord = Annotated[
    TextRecord | ReportedRecord | WithdrawnRecord, Field(discriminator="kind")
]
INPUT_RECORD: TypeAdapter[InputRecord] = TypeAdapter(InputRecord)


class Ready(BaseModel):
    kind: Literal["ready"] = "ready"
    pid: int = Field(gt=0)


class Observed(BaseModel):
    kind: Literal["node"] = "node"
    node: Node
    metadata: NodeMeta | None = None


class Closed(BaseModel):
    kind: Literal["closed"] = "closed"
    sink_error: str = ""
    capacity_error: str = ""
    file_error: str = ""


class FinalEntry(BaseModel):
    kind: Literal["final_entry"] = "final_entry"
    entry: ReportEntry


class FinalReportReady(BaseModel):
    kind: Literal["final_report_ready"] = "final_report_ready"


class Failed(BaseModel):
    kind: Literal["failed"] = "failed"
    reason: Literal["worker_error", "capacity"] = "worker_error"
    detail: str


type WorkerMessage = Annotated[
    Ready | Observed | FinalEntry | FinalReportReady | Closed | Failed,
    Field(discriminator="kind"),
]
WORKER_MESSAGE: TypeAdapter[WorkerMessage] = TypeAdapter(WorkerMessage)


def _omit_defaults(value: BaseModel) -> dict[str, Any]:
    """仅用于新加的子模型，不能用于插件参数或旧字段。"""
    return {
        name: True
        for name, field in type(value).model_fields.items()
        if getattr(value, name) == field.default
    }


def encode_start(config: PipelineSpec) -> bytes:
    # 只裁剪新增默认项。插件 options 可能依赖显式的 null、false 和 0。
    exclude: dict[str, Any] = {}
    exclude["timestamp"] = (
        True if config.timestamp is None else _omit_defaults(config.timestamp)
    )
    for group, rules in (("rules", config.rules), ("windows", config.windows)):
        exclude[group] = {
            index: {
                **{
                    name: True
                    for name in _RuleBinding.model_fields
                    if getattr(rule, name) is None
                },
                **(
                    {"timestamp": _omit_defaults(rule.timestamp)}
                    if rule.timestamp is not None
                    else {}
                ),
            }
            for index, rule in enumerate(rules)
        }
    if not config.strip_ansi:
        exclude["strip_ansi"] = True
    if config.file is not None and config.file.trailing_partial == "ignore":
        exclude["file"] = {"trailing_partial"}
    return config.model_dump_json(exclude=exclude).encode("utf-8") + b"\n"


def encode_input(record: InputRecord) -> bytes:
    exclude = {
        name
        for name in ("item_key", "duration_ms")
        if getattr(record, name, None) is None
    }
    return record.model_dump_json(exclude=exclude).encode("utf-8") + b"\n"


def encode_worker_message(message: WorkerMessage) -> bytes:
    exclude: dict[str, Any] = {}
    if isinstance(message, Observed):
        excluded = _omit_defaults(message.metadata) if message.metadata else {}
        exclude["metadata"] = (
            True
            if message.metadata is None or len(excluded) == len(NodeMeta.model_fields)
            else excluded
        )
    return message.model_dump_json(exclude=exclude).encode("utf-8") + b"\n"


def encode_observed(node: Node, *, metadata: NodeMeta | None = None) -> bytes:
    return encode_worker_message(Observed(node=node, metadata=metadata))


def withdrawal_reserve(source: NodeSource, stable_id: str) -> int:
    # 序号与修订号都不会超过帧数上限，按最大位数预留一次实际撤回。
    return len(
        encode_observed(
            Node(
                sequence=MAX_NODE_FRAMES,
                revision=MAX_NODE_FRAMES,
                source=source,
                node_id=stable_id,
                node_type="",
                text="",
                withdrawn=True,
                status="info",
            )
        )
    )
