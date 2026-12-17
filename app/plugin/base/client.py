"""本地客户端进程适配中间契约。"""

from pathlib import Path
from typing import TypedDict, TypeVar

from app.models.config.game import GameDeviceEntry, GameEntry
from app.plugin.base.game import GameControl
from app.utils import ProcessInfo

TClient = TypeVar("TClient", bound=GameEntry, covariant=True)
TClientDevice = TypeVar("TClientDevice", bound=GameDeviceEntry, covariant=True)


class ProcessStartOptions(TypedDict, total=False):
    cwd: Path | None
    target_process: ProcessInfo | None
    stdin: int
    stdout: int
    stderr: int
    null_stream_to_pipe: bool
    elevated: bool
    breakaway: bool
    env: dict[str, str] | None


class ClientControl(GameControl[TClient, TClientDevice]):
    """[即将移除][兼容旧专项] 客户端类型标记；新实现直接采用 GameControl。"""
