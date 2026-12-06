"""热更 SDK 门禁的 Git 差异和命令行退出状态。"""

import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_hotupdate_sdk.py"
SDK_SOURCE = "plugins/auto_mas_core/src/auto_mas_core/__init__.py"


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()


def commit_file(repo: Path, path: str, content: str) -> str:
    file = repo / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(content, encoding="utf-8")
    git(repo, "add", "--", path)
    git(repo, "commit", "-qm", "Fixture")
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.name", "SDK guard test")
    git(tmp_path, "config", "user.email", "sdk-guard@example.invalid")
    git(tmp_path, "config", "commit.gpgsign", "false")
    return tmp_path


def run_guard(repo: Path, branch: str, base: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-X", "utf8", str(SCRIPT), "--branch", branch, "--base", base],
        cwd=repo,
        capture_output=True,
        encoding="utf-8",
        check=False,
    )


@pytest.mark.parametrize(
    ("branch", "path", "blocked"),
    [
        ("release/v5.9.0", SDK_SOURCE, True),
        (
            "release/v5.10.0-beta.1",
            "plugins/auto_mas_core/src/auto_mas_core/_version.py",
            True,
        ),
        ("release/v5.10.0-beta.1", "plugins/auto_mas_core/host-dependencies.txt", True),
        ("release/v5.9.0", "app/plugin/base/script.py", True),
        ("release/v5.9.0", "app/plugin/types.py", True),
        ("release/v5.9.0", "docs/plugin/panel-sdk.d.ts", True),
        ("release/v5.9.0", "res/version.json", True),
        ("release/v5.9.0", "app/task/general/worker.py", False),
        ("release/v5.9.0", "plugins/auto_mas_core_example/plugin.py", False),
        ("release/v5.9-stable", SDK_SOURCE, False),
        ("dev", SDK_SOURCE, False),
        ("main", SDK_SOURCE, False),
    ],
)
def test_hotupdate_sdk_policy(
    repo: Path, branch: str, path: str, blocked: bool
) -> None:
    base = commit_file(repo, path, "Before\n")
    commit_file(repo, path, "After\n")

    result = run_guard(repo, branch, base)

    assert result.returncode == int(blocked), result.stderr
    if blocked:
        assert "整包发布" in result.stderr
        assert path in result.stderr


def test_hotupdate_cannot_move_sdk_file_outside_sdk(repo: Path) -> None:
    base = commit_file(repo, SDK_SOURCE, "SDK source\n")
    git(repo, "mv", SDK_SOURCE, "moved_sdk.py")
    git(repo, "commit", "-qm", "Move SDK")

    result = run_guard(repo, "release/v5.9.0", base)

    assert result.returncode == 1
    assert SDK_SOURCE in result.stderr


def test_hotupdate_compares_only_the_pr_delta(repo: Path) -> None:
    commit_file(repo, "README.md", "Release\n")
    base = commit_file(repo, SDK_SOURCE, "SDK already present on target\n")
    commit_file(repo, "app/task/general/worker.py", "Hotupdate fix\n")

    result = run_guard(repo, "release/v5.9.0", base)

    assert result.returncode == 0, result.stderr


def test_hotupdate_rejects_a_missing_base(repo: Path) -> None:
    commit_file(repo, SDK_SOURCE, "SDK source\n")

    result = run_guard(repo, "release/v5.9.0", "missing-base")

    assert result.returncode == 2
    assert "无法比较热更提交" in result.stderr


@pytest.mark.parametrize(
    ("branch", "blocked"),
    [("release/v5.9.0", True), ("release/v5.9-stable", False), ("dev", False)],
)
def test_full_release_preparation_requires_a_separate_branch(
    branch: str, blocked: bool
) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8",
            str(SCRIPT),
            "--branch",
            branch,
            "--prepare-release",
        ],
        capture_output=True,
        encoding="utf-8",
        check=False,
    )

    assert result.returncode == int(blocked), result.stderr
    if blocked:
        assert "独立准备分支" in result.stderr
