"""回归覆盖 Windows CI 重定向输出为旧代码页时的合规入口。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "plugin_compliance_check.py"


@pytest.mark.parametrize("as_json", [False, True])
def test_compliance_reports_use_utf8_with_legacy_output_encoding(
    tmp_path: Path, as_json: bool
) -> None:
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            str(tmp_path),
            "--shadow",
            *(["--json"] if as_json else []),
        ],
        env={**os.environ, "PYTHONIOENCODING": "cp1252:strict"},
        capture_output=True,
        encoding="utf-8",
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    if as_json:
        assert json.loads(result.stdout)["findings"]
    else:
        assert "插件合规检查完成" in result.stdout


def test_compliance_cli_keeps_usage_error_exit_code() -> None:
    result = subprocess.run(
        [sys.executable, str(SCRIPT)],
        env={**os.environ, "PYTHONIOENCODING": "cp1252:strict"},
        capture_output=True,
        encoding="utf-8",
        check=False,
        timeout=30,
    )
    assert result.returncode == 2, result.stderr
    assert "请指定候选插件" in result.stderr
