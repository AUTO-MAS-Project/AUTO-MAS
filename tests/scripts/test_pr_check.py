"""CI 检查表（.github/ci-checks.toml）与 scripts/pr_check.py 双向契约测试。"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"


def _load_script_module(name: str):
    module_path = REPO_ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, module_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


ci_checks = _load_script_module("ci_checks")
pr_check = _load_script_module("pr_check")

# 禁止在 PR 工作流 run 步骤里绕过 scripts/ci_checks.py 直接手写的检查命令
BYPASS_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("ruff check", re.compile(r"\bruff\s+check\b")),
    ("ruff format --check", re.compile(r"\bruff\s+format\s+--check\b")),
    ("mypy platform", re.compile(r"\bmypy\s+--config-file\s+mypy-platform\.ini\b")),
    ("pytest tests", re.compile(r"\bpytest\s+tests\b")),
    ("uv lock --check", re.compile(r"\buv\s+lock\s+--check\b")),
    ("yarn lint", re.compile(r"\byarn\s+lint(?::md)?\b")),
    ("yarn format:check", re.compile(r"\byarn\s+format:check\b")),
    ("yarn build:main", re.compile(r"\byarn\s+build:main\b")),
    ("yarn typecheck", re.compile(r"\byarn\s+typecheck\b")),
    ("yarn test", re.compile(r"\byarn\s+test\b")),
    ("yarn audit:i18n", re.compile(r"\byarn\s+audit:i18n\b")),
    ("e2e/harness.check.mjs", re.compile(r"e2e/harness\.check\.mjs")),
    ("sdk_version.py check-pr", re.compile(r"scripts/sdk_version\.py\s+check-pr\b")),
    ("changelog.py check", re.compile(r"scripts/changelog\.py\s+check\b")),
)


def _iter_workflow_run_blocks(workflow_path: Path) -> list[tuple[str, str]]:
    data = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return []
    blocks: list[tuple[str, str]] = []
    jobs = data.get("jobs", {})
    if not isinstance(jobs, dict):
        return blocks
    for job_name, job in jobs.items():
        if not isinstance(job, dict):
            continue
        for idx, step in enumerate(job.get("steps", []) or []):
            if isinstance(step, dict) and isinstance(step.get("run"), str):
                step_name = str(step.get("name") or f"step#{idx}")
                blocks.append((f"{job_name}/{step_name}", step["run"]))
    return blocks


def _triggers_pull_request(workflow_path: Path) -> bool:
    data = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return False
    # PyYAML 1.1 会把顶层键 `on` 解析为布尔 True。
    on_block = data.get("on", data.get(True))
    if isinstance(on_block, str):
        return on_block == "pull_request"
    if isinstance(on_block, list):
        return "pull_request" in on_block
    if isinstance(on_block, dict):
        return "pull_request" in on_block
    return False


def test_host_checks_do_not_require_adapter_packages(tmp_path: Path) -> None:
    """框架和词表检查不收集配套包，也不挂载已移除的插件合规门禁。"""
    gates = {
        gate.id: gate.command
        for gate in pr_check.plan_gates(
            ["app/plugin/openapi.py", "frontend/src/App.vue"], repo_root=tmp_path
        )
    }
    assert "--ignore=tests/plugin_acceptance" in gates["BACKEND-TEST"]
    assert gates["I18N-AUDIT"] == ("yarn", "audit:i18n", "--check")
    assert "PLUGIN-COMPLIANCE" not in gates


def test_ruff_format_only_checks_existing_changed_python_paths(tmp_path: Path) -> None:
    for name in ("changed file.py", "unchanged.py"):
        (tmp_path / name).touch()

    def format_commands(paths: list[str]) -> list[tuple[str, ...]]:
        return [
            gate.command
            for gate in pr_check.plan_gates(paths, repo_root=tmp_path)
            if gate.id == "RUFF-FORMAT"
        ]

    assert format_commands(["README.md", "deleted.py", "changed file.py"]) == [
        ("uv", "run", "--no-sync", "ruff", "format", "--check", "--", "changed file.py")
    ]
    assert format_commands(["README.md", "deleted.py"]) == []


def test_manifest_checks_are_referenced_by_declared_workflows() -> None:
    """检查表中每个绑定 workflow 的检查项，都必须在对应工作流中通过 ci_checks.py 调用。"""
    manifest = ci_checks.load_manifest()
    for check in manifest.checks:
        if not check.workflow:
            continue
        workflow_path = WORKFLOWS_DIR / check.workflow
        assert workflow_path.is_file(), (
            f"{check.id} 引用的工作流不存在：{workflow_path}"
        )
        content = workflow_path.read_text(encoding="utf-8")
        direct_ref = f"scripts/ci_checks.py run {check.id}"
        suite_ref = (
            f"scripts/ci_checks.py run --suite {check.suite}" if check.suite else None
        )
        assert direct_ref in content or (
            suite_ref is not None and suite_ref in content
        ), f"{check.workflow} 未调用 {direct_ref}"


def test_pr_workflows_do_not_bypass_ci_checks_manifest() -> None:
    """所有非白名单的 PR 工作流必须经由 scripts/ci_checks.py 执行检查，禁止私自手写绕过。"""
    manifest = ci_checks.load_manifest()
    ci_only = set(manifest.ci_only_workflows)

    pr_workflows = sorted(
        path for path in WORKFLOWS_DIR.glob("*.yml") if _triggers_pull_request(path)
    )
    assert pr_workflows, "未发现任何 pull_request 工作流"

    for workflow_path in pr_workflows:
        if workflow_path.name in ci_only:
            continue
        text = workflow_path.read_text(encoding="utf-8")
        assert "scripts/ci_checks.py" in text, (
            f"PR 工作流 {workflow_path.name} 既未调用 scripts/ci_checks.py，"
            "也未登记在 .github/ci-checks.toml [meta].ci_only_workflows"
        )
        for step_label, run_body in _iter_workflow_run_blocks(workflow_path):
            for cmd_name, pattern in BYPASS_PATTERNS:
                assert not pattern.search(run_body), (
                    f"{workflow_path.name} ({step_label}) 直接手写了 '{cmd_name}'，"
                    "请改为通过 .github/ci-checks.toml + scripts/ci_checks.py run <ID> 调用"
                )


def test_pr_check_triggers_tiers_and_flags(tmp_path: Path) -> None:
    """ci_checks.plan_gates 按检查表触发规则精确选择门禁、支持 --fast 分档并透传开关。"""
    test_only_frontend = {
        gate.id
        for gate in pr_check.plan_gates(
            ["frontend/src/components/ui/OptionCapsule.test.ts"], repo_root=tmp_path
        )
    }
    assert {
        "GIT-DIFF",
        "ELECTRON-BUILD-MAIN",
        "FRONTEND-TEST",
        "I18N-AUDIT",
        "E2E-HARNESS",
        "CHANGELOG",
    }.issubset(test_only_frontend)
    assert "VUE-TYPECHECK" not in test_only_frontend
    assert "BACKEND-TEST" not in test_only_frontend

    manifest_edit = {
        gate.id
        for gate in pr_check.plan_gates([".github/ci-checks.toml"], repo_root=tmp_path)
    }
    manifest = ci_checks.load_manifest()
    expected_workflow_ids = {
        check.id for check in manifest.checks if check.workflow and check.local
    }
    assert expected_workflow_ids.issubset(manifest_edit)

    flagged = {
        gate.id: gate.command
        for gate in pr_check.plan_gates(
            ["plugins/auto_mas_core/pyproject.toml", "app/main.py"],
            skip_changelog=True,
            sdk_change=True,
            repo_root=tmp_path,
        )
    }
    assert "--skip-changelog" in flagged["CHANGELOG"]
    assert "--sdk-change" in flagged["SDK-CONTRACT"]

    fast_ids = {
        gate.id
        for gate in ci_checks.plan_gates(
            ["app/main.py", "frontend/src/App.vue"],
            fast_only=True,
            repo_root=tmp_path,
        )
    }
    assert {
        "GIT-DIFF",
        "RUFF-F821",
        "VUE-TYPECHECK",
        "I18N-AUDIT",
        "MYPY-WIN32",
        "CHANGELOG",
    }.issubset(fast_ids)
    assert not (
        fast_ids
        & {"BACKEND-TEST", "FRONTEND-TEST", "ELECTRON-BUILD-MAIN", "E2E-HARNESS"}
    )


def test_pr_check_reuses_common_venv_without_creating_worktree_venv(
    tmp_path: Path, monkeypatch
) -> None:
    """精简 worktree 缺少本地 .venv 时，自动复用主检出 .venv 而不新建空环境。"""
    main_root = tmp_path / "main"
    wt_root = tmp_path / "wt"
    (main_root / ".venv").mkdir(parents=True)
    wt_root.mkdir(parents=True)

    monkeypatch.delenv("UV_PROJECT_ENVIRONMENT", raising=False)
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    monkeypatch.setattr(ci_checks, "_find_git_common_root", lambda _root: main_root)

    sub_env, err = pr_check._resolve_python_subprocess_env(wt_root)
    assert err is None
    assert sub_env is not None
    assert sub_env["UV_PROJECT_ENVIRONMENT"] == str(main_root / ".venv")
    assert not (wt_root / ".venv").exists()


def test_ci_checks_cli_handles_cp1252_stdout() -> None:
    """英文 Windows runner 默认 cp1252 控制台下输出中文标题不得报 UnicodeEncodeError。"""
    import os
    import subprocess

    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "cp1252"
    env.pop("PYTHONUTF8", None)
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "ci_checks.py"), "list"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")
    assert b"BACKEND-TEST" in proc.stdout
