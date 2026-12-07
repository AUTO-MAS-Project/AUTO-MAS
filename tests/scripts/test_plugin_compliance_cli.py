"""回归覆盖 Windows CI 重定向输出为旧代码页时的合规入口。"""

from __future__ import annotations

import json
import os
import runpy
import subprocess
import sys
from pathlib import Path

import pytest

from tests.wheel_support import library_wheel

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "plugin_compliance_check.py"


@pytest.mark.parametrize(
    ("mode", "status"), [(["--shadow"], 0), (["--enforcement", "enforce-strict"], 1)]
)
def test_cli_invalid_record_is_candidate_violation(tmp_path, mode, status):
    wheel = library_wheel(tmp_path, record=b'"broken CSV')
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            str(wheel),
            "--json",
            "--install-deps",
            "--no-index",
            *mode,
        ],
        capture_output=True,
        encoding="utf-8",
        timeout=30,
    )
    assert result.returncode == status, result.stderr
    report = json.loads(result.stdout)
    assert report["blocked"] == (status == 1)
    assert not report["tool_error"]
    assert report["stage_status"] == {
        "static": "FAIL",
        "runtime": "NOT_RUN",
        "install": "NOT_RUN",
    }
    assert any("RECORD" in item["error"] for item in report["findings"])


def test_cli_real_uv_build_rejects_candidate_backend(tmp_path):
    project = tmp_path / "sample_lib"
    package = project / "src" / "sample_lib"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (project / "pyproject.toml").write_text(
        '[build-system]\nrequires = []\nbuild-backend = "backend"\nbackend-path = ["."]\n'
        '[project]\nname = "sample-lib"\nversion = "1.0"\nkeywords = ["auto-mas-library"]\n'
        'dependencies = ["auto-mas-core>=0.1.0"]\n'
    )
    (project / "backend.py").write_text(
        'def build_wheel(*args, **kwargs):\n    raise RuntimeError("fixture backend failed")\n'
    )
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            str(project),
            "--json",
            "--enforcement",
            "enforce-strict",
            "--build-wheels",
            "--candidate-origin",
            "official",
        ],
        env={
            **os.environ,
            "UV_OFFLINE": "1",
            "UV_PYTHON": sys.executable,
            "UV_PYTHON_DOWNLOADS": "never",
        },
        capture_output=True,
        encoding="utf-8",
        timeout=60,
    )
    assert result.returncode == 1, (result.stderr, result.stdout)
    report = json.loads(result.stdout)
    assert report["blocked"] and not report["tool_error"]
    assert report["stage_status"] == {
        "static": "PASS",
        "runtime": "NOT_RUN",
        "build": "FAIL",
    }
    assert any(
        "fixture backend failed" in (item["actual"] or "")
        for item in report["findings"]
    )


def test_cli_env_rejects_invalid_enforcement(tmp_path):
    result = subprocess.run(
        [sys.executable, str(SCRIPT), str(tmp_path), "--json"],
        env={**os.environ, "AUTO_MAS_COMPLIANCE_MODE": "invalid"},
        capture_output=True,
        encoding="utf-8",
        timeout=30,
    )
    assert result.returncode == 2
    assert "AUTO_MAS_COMPLIANCE_MODE" in result.stderr


def test_cli_rejects_duplicate_candidate_paths(tmp_path, capsys, monkeypatch):
    main = runpy.run_path(str(SCRIPT))["main"]
    wheel = library_wheel(tmp_path)
    monkeypatch.chdir(tmp_path)
    assert main([str(wheel), wheel.name, "--shadow", "--json"]) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["tool_error"] and not report["blocked"]
    assert report["stage_status"]["runtime"] == "NOT_RUN"
    assert any("候选路径重复" in item["error"] for item in report["findings"])


def test_cli_wheel_permission_failure_is_a_tool_error(tmp_path, capsys, monkeypatch):
    main = runpy.run_path(str(SCRIPT))["main"]
    wheel = library_wheel(tmp_path)
    read_bytes = Path.read_bytes

    def denied(path):
        if path == wheel:
            raise PermissionError("permission denied")
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", denied)
    assert main([str(wheel), "--enforcement", "enforce-strict", "--json"]) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["tool_error"] and not report["blocked"]
    assert report["stage_status"]["static"] == "tool_error"


def test_cli_skipped_platform_wheel_does_not_change_selected_coverage(tmp_path, capsys):
    main = runpy.run_path(str(SCRIPT))["main"]
    wheel = library_wheel(tmp_path)
    foreign = library_wheel(tmp_path, tag="cp311-cp311-macosx_11_0_arm64")
    assert (
        main(
            [
                str(wheel),
                str(foreign),
                "--select-platform-wheels",
                "--enforcement",
                "enforce-strict",
                "--json",
            ]
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert report["rule_coverage"]["BASE-S01"] == "PASS"
    assert report["artifact_coverage"][foreign.as_posix()]["BASE-S01"] == "NOT_RUN"
    assert [item["path"] for item in report["skipped_wheels"]] == [foreign.as_posix()]


@pytest.mark.parametrize("defect", ["syntax", "schema", "permission"])
def test_cli_exceptions_file_failure_preserves_json(
    tmp_path, capsys, monkeypatch, defect
):
    main = runpy.run_path(str(SCRIPT))["main"]
    wheel = library_wheel(tmp_path)
    exceptions = tmp_path / "exceptions.toml"
    exceptions.write_text("exception = [" if defect == "syntax" else "exception = 1")
    if defect == "permission":
        read_text = Path.read_text

        def denied(path, *args, **kwargs):
            if path == exceptions:
                raise PermissionError("permission denied")
            return read_text(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", denied)
    assert (
        main([str(wheel), "--shadow", "--json", "--exceptions", str(exceptions)]) == 2
    )
    report = json.loads(capsys.readouterr().out)
    assert report["tool_error"] and not report["blocked"]
    assert report["stage_status"]["static"] == "PASS"
    assert any(
        item["file"] == str(exceptions) and item["tool_error"]
        for item in report["findings"]
    )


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
