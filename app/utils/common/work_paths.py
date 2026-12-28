"""宿主和子执行器在装配 Config 时提供目录，工具模块无需导入应用层。"""

from pathlib import Path
from typing import Protocol


class WorkPaths(Protocol):
    cache_path: Path
    state_path: Path


_current: WorkPaths | None = None


def bind(paths: WorkPaths) -> None:
    global _current
    _current = paths


def current() -> WorkPaths:
    if _current is None:
        raise RuntimeError("工作目录尚未初始化")
    return _current
