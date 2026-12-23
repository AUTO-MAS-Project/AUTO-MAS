"""用本地 Git 合并提交验证 PR 和合并队列取差异的边界。"""

import runpy
import subprocess
import tempfile
import unittest
from pathlib import Path

# Windows 上依赖也可能提供同名 scripts 包，直接加载当前工作树里的脚本。
ci = runpy.run_path(str(Path(__file__).resolve().parents[2] / "scripts/ci_checks.py"))
load_manifest = ci["load_manifest"]
workflow_paths = ci["workflow_paths"]
workflow_scope = ci["workflow_scope"]


class TestWorkflowScope(unittest.TestCase):
    def test_moving_base_and_queue(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            def git(*args):
                return subprocess.check_output(
                    ["git", "-c", "commit.gpgsign=false", *args], cwd=root
                ).decode("ascii").strip()

            git("init", "-q", "-b", "dev")
            git("config", "user.name", "Scope Test")
            git("config", "user.email", "test@example.invalid")
            git("remote", "add", "origin", root.as_uri())
            git("commit", "-qm", "base", "--allow-empty")
            old = git("rev-parse", "HEAD")
            git("switch", "-qc", "topic")
            (root / "AGENTS.md").write_text("skill", encoding="utf-8")
            git("add", ".")
            git("commit", "-qm", "docs")
            topic = git("rev-parse", "HEAD")
            git("switch", "-q", "dev")
            (root / "frontend/src").mkdir(parents=True)
            (root / "frontend/src/main.vue").touch()
            git("add", ".")
            git("commit", "-qm", "base advances")
            git("merge", "-q", "--no-ff", "-m", "merge", "topic")

            paths = workflow_paths("pull_request", topic, old, root)
            self.assertEqual(paths, ["AGENTS.md"])
            self.assertFalse(any(workflow_scope(paths, load_manifest()).values()))
            self.assertEqual(workflow_paths("pull_request", old, old, root), [])
            self.assertEqual(
                workflow_paths("merge_group", "", old, root),
                ["AGENTS.md", "frontend/src/main.vue"],
            )
            git("switch", "-qc", "move")
            git("mv", "frontend/src/main.vue", "notes.md")
            git("commit", "-qm", "move out of frontend")
            moved = git("rev-parse", "HEAD")
            git("switch", "-q", "dev")
            git("merge", "-q", "--no-ff", "-m", "merge move", "move")
            self.assertEqual(
                workflow_paths("pull_request", moved, old, root),
                ["frontend/src/main.vue", "notes.md"],
            )

    def test_scope_boundaries(self):
        def enabled(*paths):
            flags = workflow_scope(list(paths), load_manifest())
            return {name for name, value in flags.items() if value}

        self.assertEqual(
            enabled(),
            {"run_python", "run_frontend", "run_vue_typecheck", "run_backend"},
        )
        self.assertEqual(enabled("frontend/src/host/foo.test.ts"), {"run_frontend"})
        self.assertEqual(
            enabled("frontend/src/host/目录/foo.ts"),
            {"run_frontend", "run_vue_typecheck", "run_backend"},
        )
        self.assertEqual(enabled("app/a.py"), {"run_python", "run_backend"})
        self.assertEqual(enabled("unknown.file"), {"run_backend"})
        self.assertEqual(enabled("scripts/ci_checks.py"), enabled())

    def test_markdown_in_backend_directories(self):
        manifest = load_manifest()
        docs = ["plugins/auto_mas_core/README.md", "app/README.md", "tests/AGENTS.md"]
        self.assertFalse(any(workflow_scope(docs, manifest).values()))
        with_ui_test = docs + ["frontend/src/host/a.test.ts"]
        self.assertFalse(workflow_scope(with_ui_test, manifest)["run_backend"])
        self.assertTrue(workflow_scope(docs + ["app/a.py"], manifest)["run_backend"])
        host_doc = ["frontend/src/host/README.md"]
        self.assertTrue(workflow_scope(host_doc, manifest)["run_backend"])
