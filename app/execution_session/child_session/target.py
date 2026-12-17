from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class DesktopProcessTarget:
    session_id: int
    source: Path
    root: Path
