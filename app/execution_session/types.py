"""执行位置只保存稳定引用，不持久化 Windows 分配的会话编号。"""

from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import BaseModel, Field, TypeAdapter

SessionOrigin = Literal["task_created", "manual_opened", "adopted"]
SessionControlMode = Literal["mas", "manual"]
CloseMode = Literal["disconnect", "logoff"]
AuthMode = Literal["password", "credssp", "passwordless"]

ExecutionSessionKind = Literal["main", "child_session", "local_user"]
ExecutionSessionRef = Annotated[
    str, Field(pattern=r"^(main|child_session|local_user:[^:\s]+)$")
]
QueueSessionRef = Literal["inherit"] | ExecutionSessionRef
_ref = TypeAdapter(ExecutionSessionRef)


class ExecutionSessionSpec(BaseModel, frozen=True, extra="forbid"):
    kind: ExecutionSessionKind = "main"
    channel_id: str | None = None

    def model_post_init(self, context: object) -> None:
        if (self.kind == "local_user") != (self.channel_id is not None):
            raise ValueError("仅本地多用户会话需要通道 ID")
        _ref.validate_python(self.ref)

    @property
    def ref(self) -> str:
        return (
            self.kind if self.channel_id is None else f"{self.kind}:{self.channel_id}"
        )

    @classmethod
    def resolve(
        cls,
        default: ExecutionSessionRef = "main",
        override: QueueSessionRef = "inherit",
    ) -> Self:
        ref = _ref.validate_python(default if override == "inherit" else override)
        if ref.startswith("local_user:"):
            return cls(kind="local_user", channel_id=ref.partition(":")[2])
        return cls(kind="child_session") if ref == "child_session" else cls()


ExecutionSessionFallbackReason = Literal["mode_changed", "platform_unsupported"]


class ExecutionSessionFallback(BaseModel, frozen=True, extra="forbid"):
    requested: ExecutionSessionSpec
    reason: ExecutionSessionFallbackReason = "mode_changed"


ExecutionSessionTarget = ExecutionSessionSpec


ExecutionSessionDisabledReason = Literal[
    "mode_mismatch",
    "unsupported",
    "plugin_unsupported",
    "unavailable",
    "invalid_device",
]


@dataclass(frozen=True)
class ExecutionSessionOption:
    value: str
    label: str
    disabled: bool = False
    disabled_reason: ExecutionSessionDisabledReason | None = None


@dataclass(frozen=True)
class ReadySession:
    target: ExecutionSessionTarget
    session_id: int
    user_sid: str
    logon_id: int
    adopted: bool = False


@dataclass(frozen=True)
class WorkerLaunchSpec:
    python: Path
    source_root: Path
    work_path: Path
    data_path: Path
    cwd: Path
    downloads: tuple[Path, ...] = ()


@dataclass(frozen=True)
class EnvironmentProbeResult:
    available: bool
    reason: str = ""


@dataclass(frozen=True)
class CloseResult:
    closed: bool
    reason: str = ""
    unmanaged_processes: tuple[str, ...] = ()
