#!/usr/bin/env python3
"""AUTO-MAS 本地 PR 预检兼容入口。

实际实现与 CI 检查清单已统一收口至 scripts/ci_checks.py 与 .github/ci-checks.toml；
本文件保留为薄转发入口，兼容既有 `python scripts/pr_check.py ...` 调用方式。
"""

from __future__ import annotations

import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from ci_checks import (  # noqa: E402, F401
    MANIFEST_PATH,
    REPO_ROOT,
    Gate,
    _resolve_python_subprocess_env,
    collect_changed_files,
    detect_pr_labels,
    format_failure,
    plan_gates,
    run_gates,
)
from ci_checks import check_main as main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
