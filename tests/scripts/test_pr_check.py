"""scripts/pr_check.py 门禁路由与失败指引契约测试。"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

MODULE_PATH = Path(__file__).resolve().parents[2] / "scripts" / "pr_check.py"
SPEC = importlib.util.spec_from_file_location("pr_check", MODULE_PATH)
assert SPEC and SPEC.loader
pr_check = importlib.util.module_from_spec(SPEC)
sys.modules["pr_check"] = pr_check
SPEC.loader.exec_module(pr_check)


def test_backend_preflight_rejects_stale_version(tmp_path: Path) -> None:
    """旧版本残留目录不算装好，否则同步 dev 后仍会在收集阶段炸。"""
    requirements = tmp_path / "requirements-plugins.txt"
    requirements.write_text(
        "auto-mas-src-adapter==0.1.0 --hash=sha256:deadbeef\n", encoding="utf-8"
    )
    plugins_dir = tmp_path / ".test-plugins"
    (plugins_dir / "auto_mas_src_adapter-0.0.9.dist-info").mkdir(parents=True)

    hints = pr_check.backend_test_preflight(plugins_dir, requirements)

    assert hints, "版本不符必须拦住"
    assert "auto-mas-src-adapter==0.1.0" in hints[0]
    assert any("prepare_test_plugins.py" in hint for hint in hints)
