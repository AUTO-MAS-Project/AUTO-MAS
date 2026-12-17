"""Project #6 插件框架 PR 审查脚本的契约与规则回归测试。"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "scripts" / "check_plugin_framework_compliance.py"


def _load_checker() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "check_plugin_framework_compliance", SCRIPT_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


checker = _load_checker()


def test_scope_matches_project6_sub_issue_and_skips_unrelated_pr() -> None:
    sub_issues = {2436, 2441, 2446, 2447}

    hit_body = checker.evaluate_pr_scope(
        parent_issue=2435,
        sub_issues=sub_issues,
        pr_title="feat(plugin): T11 必需插件启动分阶段状态",
        pr_body="Closes #2446",
        pr_labels=[],
        changed_files=["app/core/plugin/manager.py"],
    )
    assert hit_body.in_scope is True
    assert hit_body.matched_issues == (2446,)
    assert hit_body.run_python is True
    assert hit_body.run_electron is False

    hit_closing = checker.evaluate_pr_scope(
        parent_issue=2435,
        sub_issues=sub_issues,
        pr_title="feat(update): 接入 Runtime 交接",
        pr_body="无显式井号引用，通过 Development 栏关联",
        pr_labels=[],
        closing_issues=[2447],
        changed_files=["frontend/electron/services/operationHandoffService.ts"],
    )
    assert hit_closing.in_scope is True
    assert hit_closing.matched_issues == (2447,)
    assert hit_closing.run_python is False
    assert hit_closing.run_electron is True

    skipped = checker.evaluate_pr_scope(
        parent_issue=2435,
        sub_issues=sub_issues,
        pr_title="fix(ui): 修复主页样式",
        pr_body="Closes #9999",
        pr_labels=["frontend"],
        changed_files=["frontend/src/views/Home.vue"],
    )
    assert skipped.in_scope is False
    assert skipped.run_python is False
    assert skipped.run_electron is False


def test_scope_runs_on_self_workflow_changes() -> None:
    decision = checker.evaluate_pr_scope(
        parent_issue=2435,
        sub_issues=set(),
        pr_title="ci: 调整框架审查规则",
        pr_body="",
        pr_labels=[],
        changed_files=[".github/workflows/plugin-framework-review.yml"],
    )
    assert decision.in_scope is True
    assert decision.run_python is True


def test_boundary_and_contract_rules_catch_real_violations(tmp_path: Path) -> None:
    files = {
        "app/utils/bad_helper.py": (
            "def f():\n"
            "    from app.models.config.plugin import PluginConfig\n"
            "    return PluginConfig\n"
        ),
        "app/api/plugin.py": (
            "from app.api.core import _require_local_change_client\n"
            "def handler():\n"
            "    try:\n"
            "        return {'ok': True}\n"
            "    except Exception as e:\n"
            "        return {'error': str(e)}\n"
        ),
        "app/plugin/runtime/solver_input.py": (
            "def f():\n    raise SolverInputError('QUERY_INCOMPLETE', 'bad')\n"
        ),
        "app/plugin/uv/ops.py": (
            "def f():\n"
            "    mode = market_compliance_mode\n"
            "    try:\n"
            "        return mode\n"
            "    except Exception:\n"
            "        continue\n"
        ),
        "app/plugin/runtime/loader.py": (
            "if PLUGIN_API_VERSION != 2:\n    raise RuntimeError('old')\n"
        ),
        ".github/workflows/sample.yml": (
            "steps:\n  - uses: actions/checkout@v4\n  - uses: ./.github/actions/local\n"
        ),
    }
    for rel, content in files.items():
        full = tmp_path / rel
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text(content, encoding="utf-8")

    rule_ids = {
        finding.rule_id
        for rel in files
        for finding in checker.check_file(tmp_path, rel, changed_lines=None)
    }
    assert {
        "FW-BOUNDARY-01",
        "FW-BOUNDARY-02",
        "FW-API-01",
        "FW-CONTRACT-01",
        "FW-COMPLIANCE-01",
        "FW-DEFENSIVE-01",
        "FW-COMPLIANCE-02",
        "FW-CI-01",
    }.issubset(rule_ids)


def test_diff_scoped_rules_ignore_untouched_legacy_lines(tmp_path: Path) -> None:
    sdk_file = tmp_path / "plugins/auto_mas_core/src/auto_mas_core/host/legacy.py"
    sdk_file.parent.mkdir(parents=True, exist_ok=True)
    sdk_file.write_text(
        "from app.utils import *\n"
        "def __getattr__(name: str):\n"
        "    raise AttributeError(name)\n"
        "VALUE = 1\n",
        encoding="utf-8",
    )

    # 仅改动第 4 行常量时，不误伤原有第 1–3 行存量转发
    assert (
        checker.check_file(
            tmp_path, "plugins/auto_mas_core/src/auto_mas_core/host/legacy.py", {4}
        )
        == []
    )

    # 新增第 1 行 import * 时准确拦截
    findings = checker.check_file(
        tmp_path, "plugins/auto_mas_core/src/auto_mas_core/host/legacy.py", {1}
    )
    assert [f.rule_id for f in findings] == ["FW-BOUNDARY-03"]


def test_real_framework_review_workflow_pins_all_actions() -> None:
    findings = checker.check_file(
        REPO_ROOT,
        ".github/workflows/plugin-framework-review.yml",
        changed_lines=None,
    )
    assert findings == []


def test_incomplete_project_query_fails_closed_unless_explicitly_matched(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        checker,
        "fetch_sub_issue_numbers",
        lambda repo, parent_issue, token: (
            set(),
            "拉取 #2435 子任务列表失败：HTTP 503",
        ),
    )
    monkeypatch.setattr(
        checker,
        "fetch_pr_closing_issues",
        lambda repo, pr_number, token: (set(), None),
    )

    summary = tmp_path / "summary.md"
    # 只引用子任务 #2444，但子任务清单查询失败：不能误判跳过报绿，必须非零退出提示重试
    rc_unknown = checker.main(
        [
            "scope",
            "--repo",
            "AUTO-MAS-Project/AUTO-MAS",
            "--parent-issue",
            "2435",
            "--pr-number",
            "2501",
            "--pr-title",
            "feat(runtime): 接入插件冲突报告",
            "--pr-body",
            "Refs #2444",
            "--changed-files",
            "app/plugin/runtime/solver_input.py",
            "--summary-file",
            str(summary),
        ]
    )
    assert rc_unknown == 1
    assert "无法确认" in summary.read_text(encoding="utf-8")

    # 即使 API 查询失败，若 PR 已有明确命中（例如引用 #2435 或带 project-6 标签），仍照常放行执行审查
    rc_matched = checker.main(
        [
            "scope",
            "--repo",
            "AUTO-MAS-Project/AUTO-MAS",
            "--parent-issue",
            "2435",
            "--pr-number",
            "2528",
            "--pr-title",
            "feat(plugin): 合规收口",
            "--pr-body",
            "Refs #2435",
            "--changed-files",
            "app/plugin/compliance/models.py",
        ]
    )
    assert rc_matched == 0
