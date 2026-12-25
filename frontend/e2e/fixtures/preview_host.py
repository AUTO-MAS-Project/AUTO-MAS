"""E2E 后端统一隔离系统自启。只有普通隔离用例使用预览版宿主。"""

import os
import runpy
import sys
from pathlib import Path

from packaging.version import Version

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))


def prepare_preview_host() -> None:
    """在版本入账前以 b2 求解新版插件，不影响正式启动或真实 E2E。"""
    from app.core import Config
    from app.utils.common.tools import to_pep440

    if Version(to_pep440(Config.VERSION)) < Version("5.10.0b2"):
        Config.VERSION = "v5.10.0-beta.2"


if __name__ == "__main__":
    from tests.support.windows_startup import isolated_windows_startup

    with isolated_windows_startup():
        if os.environ.get("AUTO_MAS_E2E_PREVIEW") == "1":
            prepare_preview_host()
        runpy.run_path(str(ROOT / "main.py"), run_name="__main__")
