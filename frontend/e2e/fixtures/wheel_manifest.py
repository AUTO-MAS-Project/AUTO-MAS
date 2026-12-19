"""转发到主仓共享的配套 wheel 校验模块，保持既有导入路径不变。"""

from __future__ import annotations

import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from plugin_acceptance.wheel_manifest import (  # noqa: E402
    REQUIRED_PACKAGES,
    SdkVersionMismatch,
    read_wheel_manifest,
)

__all__ = ["REQUIRED_PACKAGES", "SdkVersionMismatch", "read_wheel_manifest"]
