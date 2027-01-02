"""CI 检查表（.github/ci-checks.toml）与 scripts/ci_checks.py 双向契约测试。"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest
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
    ("vp lint", re.compile(r"\bvp\s+(?:run\s+)?lint(?::md)?\b")),
    ("vp format:check", re.compile(r"\bvp\s+(?:run\s+)?format:check\b")),
    ("vp fmt --check", re.compile(r"\bvp\s+fmt\b.*--check\b")),
    ("vp check", re.compile(r"\bvp\s+check\b")),
    ("vp build:main", re.compile(r"\bvp\s+run\s+build:main\b")),
    ("vp typecheck", re.compile(r"\bvp\s+run\s+typecheck\b")),
    ("vp test", re.compile(r"\bvp\s+(?:run\s+)?test\b")),
    ("vp audit:i18n", re.compile(r"\bvp\s+run\s+audit:i18n\b")),
    ("e2e/harness.check.mjs", re.compile(r"e2e/harness\.check\.mjs")),
    ("sdk_version.py check-pr", re.compile(r"scripts/sdk_version\.py\s+check-pr\b")),
    ("changelog.py check", re.compile(r"scripts/changelog\.py\s+check\b")),
    ("check_skills.py", re.compile(r"scripts/check_skills\.py\b")),
    ("check_migrations.py", re.compile(r"scripts/check_migrations\.py\b")),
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
        for gate in ci_checks.plan_gates(
            ["app/plugin/openapi.py", "frontend/src/App.vue"], repo_root=tmp_path
        )
    }
    assert "--ignore=tests/plugin_acceptance" in gates["BACKEND-TEST"]
    assert gates["I18N-AUDIT"] == ("vp", "run", "audit:i18n", "--check")
    assert "PLUGIN-COMPLIANCE" not in gates


def test_resolve_executable_guides_missing_vp(monkeypatch) -> None:
    """缺少全局 vp 时，应直接给出明确的 Vite+ 安装提示而非静默回退。"""
    monkeypatch.setattr(ci_checks.shutil, "which", lambda _name: None)
    with pytest.raises(FileNotFoundError, match=r"viteplus\.dev"):
        ci_checks.resolve_executable(("vp", "run", "typecheck"))


def test_ruff_format_only_checks_existing_changed_python_paths(tmp_path: Path) -> None:
    for name in ("changed file.py", "unchanged.py"):
        (tmp_path / name).touch()

    def format_commands(paths: list[str]) -> list[tuple[str, ...]]:
        return [
            gate.command
            for gate in ci_checks.plan_gates(paths, repo_root=tmp_path)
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


def test_ci_checks_triggers_tiers_and_flags(tmp_path: Path) -> None:
    """ci_checks.plan_gates 按检查表触发规则精确选择门禁、支持 --fast 分档并透传开关。"""
    test_only_frontend = {
        gate.id
        for gate in ci_checks.plan_gates(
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
        for gate in ci_checks.plan_gates([".github/ci-checks.toml"], repo_root=tmp_path)
    }
    manifest = ci_checks.load_manifest()
    expected_workflow_ids = {
        check.id for check in manifest.checks if check.workflow and check.local
    }
    assert expected_workflow_ids.issubset(manifest_edit)

    flagged = {
        gate.id: gate.command
        for gate in ci_checks.plan_gates(
            ["plugins/auto_mas_core/pyproject.toml", "app/main.py"],
            skip_changelog=True,
            sdk_change=True,
            repo_root=tmp_path,
        )
    }
    assert "--skip-changelog" in flagged["CHANGELOG"]
    assert "--sdk-change" in flagged["SDK-CONTRACT"]

    rollback = {
        gate.id: gate.command
        for gate in ci_checks.plan_gates(
            ["plugins/auto_mas_core/pyproject.toml", "app/main.py"],
            sdk_rollback=True,
            changelog_maintenance=True,
            repo_root=tmp_path,
        )
    }
    assert "--sdk-rollback" in rollback["SDK-CONTRACT"]
    assert "--sdk-change" not in rollback["SDK-CONTRACT"]
    assert "--maintenance" in rollback["CHANGELOG"]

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


def test_ci_checks_reuses_common_venv_without_creating_worktree_venv(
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

    sub_env, err = ci_checks._resolve_python_subprocess_env(wt_root)
    assert err is None
    assert sub_env is not None
    assert sub_env["UV_PROJECT_ENVIRONMENT"] == str(main_root / ".venv")
    assert not (wt_root / ".venv").exists()


def test_ci_checks_cli_handles_cp1252_stdout() -> None:
    """英文 Windows runner 默认 cp1252 控制台下输出中文标题不得报 UnicodeEncodeError。"""
    import os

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


def test_moving_base_and_queue(tmp_path: Path) -> None:
    def git(*args: str) -> str:
        out = subprocess.check_output(
            ["git", "-c", "commit.gpgsign=false", *args], cwd=tmp_path
        )
        return out.decode("ascii").strip()

    git("init", "-q", "-b", "dev")
    git("config", "user.name", "Scope Test")
    git("config", "user.email", "test@example.invalid")
    git("remote", "add", "origin", tmp_path.as_uri())
    git("commit", "-qm", "base", "--allow-empty")
    old = git("rev-parse", "HEAD")
    git("switch", "-qc", "topic")
    (tmp_path / "AGENTS.md").write_text("skill", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "docs")
    topic = git("rev-parse", "HEAD")
    git("switch", "-q", "dev")
    (tmp_path / "frontend/src").mkdir(parents=True)
    (tmp_path / "frontend/src/main.vue").touch()
    git("add", ".")
    git("commit", "-qm", "base advances")
    git("merge", "-q", "--no-ff", "-m", "merge", "topic")

    paths = ci_checks.workflow_paths("pull_request", topic, old, tmp_path)
    assert paths == ["AGENTS.md"]
    assert not any(ci_checks.workflow_scope(paths, ci_checks.load_manifest()).values())
    assert ci_checks.workflow_paths("pull_request", old, old, tmp_path) == []
    merge = git("rev-parse", "HEAD")
    for head in ("", topic):
        assert ci_checks.workflow_paths("merge_group", head, old, tmp_path) == []
    assert ci_checks.workflow_paths("merge_group", merge, old, tmp_path) == [
        "AGENTS.md",
        "frontend/src/main.vue",
    ]
    git("switch", "-qc", "move")
    git("mv", "frontend/src/main.vue", "notes.md")
    git("commit", "-qm", "move out of frontend")
    moved = git("rev-parse", "HEAD")
    git("switch", "-q", "dev")
    git("merge", "-q", "--no-ff", "-m", "merge move", "move")
    assert ci_checks.workflow_paths("pull_request", moved, old, tmp_path) == [
        "frontend/src/main.vue",
        "notes.md",
    ]


def test_scope_boundaries() -> None:
    manifest = ci_checks.load_manifest()

    def enabled(*paths: str) -> set[str]:
        flags = ci_checks.workflow_scope(list(paths), manifest)
        return {name for name, value in flags.items() if value}

    assert enabled() == {
        "run_python",
        "run_frontend",
        "run_vue_typecheck",
        "run_backend",
    }
    assert enabled("frontend/src/plugin-panel/foo.test.ts") == {"run_frontend"}
    assert enabled("frontend/src/plugin-panel/目录/foo.ts") == {
        "run_frontend",
        "run_vue_typecheck",
        "run_backend",
    }
    assert enabled("app/a.py") == {"run_python", "run_backend"}
    assert enabled("unknown.file") == {"run_backend"}
    assert enabled("scripts/ci_checks.py") == enabled()


def test_format_workflow_still_runs_manifest_contract_tests() -> None:
    # 清单与工作流的双向契约由本文件校验，单独修改格式工作流也必须收集本文件。
    paths = [".github/workflows/format-check.yml"]
    assert "BACKEND-TEST" in {gate.id for gate in ci_checks.plan_gates(paths)}
    assert ci_checks.workflow_scope(paths, ci_checks.load_manifest())["run_backend"]


def test_markdown_in_backend_directories() -> None:
    manifest = ci_checks.load_manifest()
    docs = ["plugins/auto_mas_core/notes.md", "app/README.md", "tests/AGENTS.md"]
    assert not any(ci_checks.workflow_scope(docs, manifest).values())
    with_ui_test = docs + ["frontend/src/plugin-panel/a.test.ts"]
    assert not ci_checks.workflow_scope(with_ui_test, manifest)["run_backend"]
    assert ci_checks.workflow_scope(docs + ["app/a.py"], manifest)["run_backend"]


def test_manifest_controls_local_and_workflow_selection() -> None:
    manifest = ci_checks.load_manifest()
    cases = {
        "app/README.md": False,
        "plugins/auto_mas_core/README.md": True,
        "plugins/auto_mas_core/docs/README.md": False,
        "tests/platform/README.md": False,
        "frontend/src/plugin-panel/foo.test.ts": False,
        "frontend/src/plugin-panel/README.md": True,
        "app/foo.py": True,
        "unclassified.txt": True,
    }
    for path, expected in cases.items():
        gates = {g.id for g in ci_checks.plan_gates([path])}
        assert ("BACKEND-TEST" in gates) == expected, path
        flags = ci_checks.workflow_scope([path], manifest)
        assert flags["run_backend"] == expected, path


def test_scope_includes_all_checks_in_each_suite() -> None:
    manifest = ci_checks.load_manifest()
    cases = (("I18N-AUDIT", "run_frontend"), ("MYPY-LINUX", "run_backend"))
    for name, flag in cases:
        member = replace(manifest.get(name), globs=("docs/extra.txt",))
        checks = tuple(member if c.id == name else c for c in manifest.checks)
        flags = ci_checks.workflow_scope(
            ["docs/extra.txt"], replace(manifest, checks=checks)
        )
        assert {key for key, value in flags.items() if value} == {flag}


def test_other_checks_cannot_enable_backend_fallback(tmp_path: Path) -> None:
    bad = tmp_path / "checks.toml"
    content = ci_checks.MANIFEST_PATH.read_text(encoding="utf-8")
    bad.write_text(content.replace('"BACKEND-TEST"', '"OTHER"'), encoding="utf-8")
    with pytest.raises(ValueError, match="fallback_exclude_globs"):
        ci_checks.load_manifest(bad)
