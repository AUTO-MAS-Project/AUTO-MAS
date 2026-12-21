"""专用包预检须核对 Runtime 启动真正使用的 uv。"""

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

entry = Path(__file__).resolve().parents[2] / "scripts/verify-dev-backend.py"
spec = importlib.util.spec_from_file_location("verify_dev_backend", entry)
assert spec and spec.loader
verify_dev_backend = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verify_dev_backend)


@pytest.mark.parametrize(
    ("payload", "exit_code", "error"),
    [
        ({"success": True, "details": {"uvReady": False}}, 0, "Prepare"),
        ({"success": True, "details": {"uvReady": True}}, 0, None),
        (
            {
                "success": False,
                "stage": "python.check",
                "code": "PYTHON_VERSION_MISMATCH",
            },
            50,
            None,
        ),
        (
            {"success": False, "stage": "uv.verify", "code": "UV_EXEC_FAILED"},
            50,
            "UV_EXEC_FAILED",
        ),
        ({"success": True, "details": {}}, 0, "Runtime 环境检查失败"),
    ],
)
def test_preflight_uses_offline_runtime_result(
    tmp_path, monkeypatch, payload, exit_code, error
):
    app_root = tmp_path / "test package"
    runtime = app_root / "resources/auto-mas-runtime.exe"

    def run(arguments, **kwargs):
        assert arguments[:3] == [str(runtime), "environment", "check"]
        assert "--offline" in arguments
        assert kwargs["cwd"] == app_root
        result = {"type": "result", "protocol": 1, **payload}
        return subprocess.CompletedProcess(arguments, exit_code, json.dumps(result))

    monkeypatch.setattr(verify_dev_backend.subprocess, "run", run)
    if error is None:
        verify_dev_backend.check_runtime_uv(runtime, app_root)
    else:
        with pytest.raises(ValueError, match=error):
            verify_dev_backend.check_runtime_uv(runtime, app_root)
