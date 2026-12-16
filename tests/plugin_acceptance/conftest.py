"""只为显式运行的插件集成测试引入当前验收批次。"""

import json
import sys
from pathlib import Path

import pytest

from app.plugin.runtime.core_version import current_core_version

plugins = Path(__file__).resolve().parents[2] / ".test-plugins"
manifest = plugins / ".acceptance.json"
if (
    not manifest.is_file()
    or json.loads(manifest.read_text(encoding="utf-8"))["sdk"] != current_core_version()
):
    raise pytest.UsageError(
        "缺少当前 SDK 的验收批次，请先运行 scripts/prepare_test_plugins.py --wheel-dir <配套包目录>"
    )
sys.path.insert(0, str(plugins))
