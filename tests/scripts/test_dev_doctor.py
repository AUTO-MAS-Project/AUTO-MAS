"""Worktree 的 VS Code 配置与诊断不得回退到错误的环境。"""

import importlib.util
import json
from pathlib import Path

MODULE_PATH = Path(__file__).resolve().parents[2] / "scripts/dev_doctor.py"
SPEC = importlib.util.spec_from_file_location("dev_doctor", MODULE_PATH)
assert SPEC and SPEC.loader
dev_doctor = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(dev_doctor)


def test_vscode_reuses_verified_shared_interpreter(tmp_path, monkeypatch):
    repo = tmp_path / "worktree"
    repo.mkdir()
    python = tmp_path / "shared" / "python"
    monkeypatch.setattr(dev_doctor, "REPO_ROOT", repo)
    monkeypatch.setattr(dev_doctor, "verified_shared_python", lambda: python)

    assert dev_doctor.main(["--init-vscode", "--port", "36165"]) == 0

    launch = json.loads((repo / ".vscode/launch.json").read_text(encoding="utf-8"))
    (debugger,) = launch["configurations"]
    assert debugger["python"] == str(python)
    assert debugger["type"] == "debugpy"
    assert debugger["env"]["AUTO_MAS_HTTP_PORT"] == "36165"
    assert not (repo / ".venv").exists()


def test_uninherited_windows_pool_does_not_overwrite_launch(tmp_path, monkeypatch):
    monkeypatch.setattr(dev_doctor, "REPO_ROOT", tmp_path)
    monkeypatch.delenv("AUTO_MAS_DEV_ENV_ROOT", raising=False)
    monkeypatch.setattr(dev_doctor, "registered_windows_pool", lambda: True)
    launch = tmp_path / ".vscode/launch.json"
    launch.parent.mkdir()
    launch.write_text('{"name":"existing"}', encoding="utf-8")

    assert dev_doctor.main(["--init-vscode", "--force", "--port", "36165"]) == 1

    assert json.loads(launch.read_text(encoding="utf-8")) == {"name": "existing"}
    assert not (tmp_path / ".venv").exists()


def test_worktree_doctor_checks_development_ports_only(tmp_path, monkeypatch):
    monkeypatch.setattr(dev_doctor, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(dev_doctor, "FRONTEND_DIR", tmp_path / "frontend")
    monkeypatch.setattr(
        dev_doctor, "verified_shared_python", lambda: tmp_path / "shared/python"
    )
    monkeypatch.setattr(dev_doctor, "find_repo_dev_backends", lambda: [])

    def dev_port_only(port: int) -> bool:
        assert port in {36165, dev_doctor.DEFAULT_VITE_PORT}
        return False

    monkeypatch.setattr(dev_doctor, "is_port_open", dev_port_only)
    dev_doctor.main(["--port", "36165"])


def test_standalone_vscode_config_includes_vp_and_compound(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr(dev_doctor, "REPO_ROOT", repo)
    monkeypatch.setattr(dev_doctor, "verified_shared_python", lambda: None)

    assert dev_doctor.main(["--init-vscode", "--port", "36164"]) == 0

    launch = json.loads((repo / ".vscode/launch.json").read_text(encoding="utf-8"))
    names = [item["name"] for item in launch["configurations"]]
    assert "Electron + Runtime" in names
    assert "Python (debugpy)" in names
    assert "Frontend (dev)" in names
    assert launch["configurations"][0]["command"] == "vp run dev"
    (compound,) = launch["compounds"]
    assert compound["name"] == "Fullstack (debugpy)"
    assert compound["stopAll"] is True
    assert set(compound["configurations"]).issubset(names)
