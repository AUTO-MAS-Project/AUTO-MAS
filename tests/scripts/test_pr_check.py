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


def test_host_checks_do_not_require_adapter_packages(tmp_path: Path) -> None:
    """框架和词表检查默认不准备或收集配套包，且不再挂载已移除的插件合规门禁。"""
    gates = {
        gate.id: gate.command
        for gate in pr_check.plan_gates(
            ["app/plugin/openapi.py", "frontend/src/App.vue"], repo_root=tmp_path
        )
    }
    assert "--ignore=tests/plugin_acceptance" in gates["BACKEND-TEST"]
    assert gates["I18N-AUDIT"] == ("yarn", "audit:i18n", "--check")
    assert "PLUGIN-COMPLIANCE" not in gates
