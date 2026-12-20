"""本地会话模式和首期通道配置，凭据由连接端单独管理。"""

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field, ValidationError, model_validator

from ..errors import SessionUnavailable

if TYPE_CHECKING:
    from ..types import ExecutionSessionSpec

LocalSessionMode = Literal["desktop-session", "local-rdp"]


class LocalChannel(BaseModel, extra="allow"):
    id: str = Field(min_length=1, pattern=r"^[^:\s]+$")
    username: str = Field(min_length=1)
    sid: str = Field(pattern=r"(?i)^S-1-\d+(?:-\d+)+$")


class LocalSessionSettings(BaseModel, extra="allow"):
    mode: LocalSessionMode
    channels: list[LocalChannel]

    def mode_stale(self, target: "ExecutionSessionSpec") -> bool:
        """只有仍存在、但属于另一模式的保存目标才能回退；丢失的通道必须报错。"""
        return (target.kind == "child_session" and self.mode == "local-rdp") or (
            target.kind == "local_user"
            and self.mode == "desktop-session"
            and any(channel.id == target.channel_id for channel in self.channels)
        )

    @model_validator(mode="after")
    def check_unique_channels(self):
        size = len(self.channels)
        if (
            len({channel.id for channel in self.channels}) != size
            or len({channel.sid.casefold() for channel in self.channels}) != size
        ):
            raise ValueError("本地会话通道重复")
        return self


class LocalSessionConfig:
    def __init__(self, path: Callable[[], Path]):
        self._path = path

    def read(self) -> LocalSessionSettings:
        try:
            data = self._path().read_bytes()
        except FileNotFoundError:
            return LocalSessionSettings(mode="desktop-session", channels=[])
        except OSError as error:
            raise SessionUnavailable("local_session_config_unreadable") from error
        try:
            return LocalSessionSettings.model_validate_json(data)
        except ValidationError as error:
            raise SessionUnavailable("local_session_config_invalid") from error

    def write(self, settings: LocalSessionSettings) -> None:
        # 子执行器也会导入会话契约，宿主 I/O 及其日志只在保存时导入。
        from app.utils.common.io import atomic_write

        try:
            atomic_write(
                self._path(), (settings.model_dump_json(indent=2) + "\n").encode()
            )
        except OSError as error:
            raise SessionUnavailable("local_session_config_write_failed") from error
