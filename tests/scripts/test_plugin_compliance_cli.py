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


def test_cli_rejects_conflicting_enforcement_options(tmp_path):
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            str(tmp_path),
            "--shadow",
            "--enforcement",
            "enforce-strict",
        ],
        capture_output=True,
    )
    assert result.returncode == 2
    assert b"--shadow" in result.stderr and b"--enforcement" in result.stderr


@pytest.mark.parametrize("mode", ["shadow", "enforce-strict"])
@pytest.mark.parametrize("batch", ["empty", "missing", "wrong-count", "duplicate"])
def test_incomplete_workflow_batch_produces_json(tmp_path, batch, mode, capsys):
    import runpy

    main = runpy.run_path(str(SCRIPT))["main"]
    paths = []
    if batch != "empty":
        for folder in ("build-a", "build-b") if batch == "duplicate" else ("build-a",):
            wheel = tmp_path / folder / "same-1-py3-none-any.whl"
            wheel.parent.mkdir()
            if batch != "missing":
                wheel.write_bytes(b"invalid")
            paths.append(str(wheel))
    status = main(
        [
            *paths,
            "--enforcement",
            mode,
            "--select-platform-wheels",
            "--expected-wheels",
            "1" if batch == "missing" else "2",
            "--require-non-empty",
            "--json",
        ]
    )
    report = json.loads(capsys.readouterr().out)
    assert status == 2 and report["tool_error"] and not report["blocked"]
    assert report["stage_status"]["static"] == "NOT_RUN"
    assert {f["rule"] for f in report["findings"]} == {"INPUT"}
