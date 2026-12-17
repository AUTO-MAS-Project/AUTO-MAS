#!/usr/bin/env python3
"""AUTO-MAS 本地 PR 一键预检脚本。

按当前分支相对目标分支（默认 origin/dev）及工作区的改动路径，自动串联对应 CI 门禁，
并在失败时输出统一的「违反规则 / 禁止绕过 / 精确修复命令」三段式指引。
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
FRONTEND_DIR = REPO_ROOT / "frontend"

CHANGELOG_TRIGGER_PREFIXES = ("app/", "frontend/src/", "frontend/electron/")
CHANGELOG_TRIGGER_FILES = ("main.py", "CHANGELOG.md", "res/version.json")
VUE_TYPECHECK_CONFIG = (
    "frontend/vite.config.ts",
    "frontend/tsconfig.app.json",
    "frontend/package.json",
    "frontend/yarn.lock",
    "frontend/.yarnrc.yml",
    ".github/workflows/format-check.yml",
)


@dataclass(frozen=True)
class Gate:
    """单个本地预检门禁定义。"""

    id: str
    title: str
    command: tuple[str, ...]
    cwd: Path
    forbid: str
    fix: str


def _normalize_path(raw: str) -> str:
    return raw.strip().replace("\\", "/")


def collect_changed_files(base_ref: str, repo_root: Path = REPO_ROOT) -> list[str]:
    """收集相对 base_ref 的已提交改动、工作区改动与未跟踪文件。"""
    files: set[str] = set()
    commands = (
        ("git", "diff", "--name-only", "--no-renames", f"{base_ref}...HEAD"),
        ("git", "diff", "--name-only", "--no-renames"),
        ("git", "diff", "--name-only", "--no-renames", "--cached"),
        ("git", "ls-files", "--others", "--exclude-standard"),
    )
    for cmd in commands:
        proc = subprocess.run(
            cmd,
            cwd=repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if proc.returncode != 0:
            continue
        for line in proc.stdout.splitlines():
            norm = _normalize_path(line)
            if norm:
                files.add(norm)
    return sorted(files)


def _any_match(files: list[str], predicate) -> bool:
    return any(predicate(path) for path in files)


def plan_gates(
    changed_files: list[str],
    *,
    base_ref: str = "origin/dev",
    run_all: bool = False,
    skip_changelog: bool = False,
    repo_root: Path = REPO_ROOT,
) -> list[Gate]:
    """根据改动文件列表规划需要执行的最小必要门禁集合。"""
    frontend_dir = repo_root / "frontend"
    gates: list[Gate] = [
        Gate(
            id="GIT-DIFF",
            title="Git 空白与冲突标记检查",
            command=("git", "diff", "--check"),
            cwd=repo_root,
            forbid="禁止带着冲突标记或异常尾随空白提交 PR。",
            fix="清理报错行中的尾随空白或冲突标记后重跑。",
        ),
    ]

    if run_all or _any_match(
        changed_files,
        lambda path: (
            path.endswith(".py")
            or path
            in ("pyproject.toml", "uv.lock", ".github/workflows/format-check.yml")
        ),
    ):
        gates.append(
            Gate(
                id="RUFF-F821",
                title="Python 未定义名称检查",
                command=(
                    "uv",
                    "run",
                    "--no-sync",
                    "ruff",
                    "check",
                    "--select",
                    "F821",
                    ".",
                ),
                cwd=repo_root,
                forbid="禁止通过忽略 F821 绕过未定义名称检查。",
                fix="修正报错处的名称引用或缺失导入后重跑。",
            )
        )

    format_paths = (
        ["."]
        if run_all
        else [
            path
            for path in changed_files
            if path.endswith(".py") and (repo_root / path).is_file()
        ]
    )
    if format_paths:
        gates.append(
            Gate(
                id="RUFF-FORMAT",
                title="Python 格式检查",
                command=(
                    "uv",
                    "run",
                    "--no-sync",
                    "ruff",
                    "format",
                    "--check",
                    "--",
                    *format_paths,
                ),
                cwd=repo_root,
                forbid="禁止通过跳过 Ruff 格式检查来通过预检。",
                fix="对日志列出的 Python 文件运行 uv run --no-sync ruff format <文件> 后重跑。",
            )
        )

    need_uv_lock = run_all or _any_match(
        changed_files,
        lambda p: p in ("pyproject.toml", "uv.lock", "requirements.txt"),
    )
    if need_uv_lock:
        gates.append(
            Gate(
                id="UV-LOCK",
                title="uv.lock 与依赖清单一致性检查",
                command=("uv", "lock", "--check"),
                cwd=repo_root,
                forbid="禁止手改 uv.lock，禁止只改 pyproject.toml 不更新锁文件。",
                fix="运行 uv lock 并同步更新 requirements.txt 后一并提交。",
            )
        )

    need_electron_tc = run_all or _any_match(
        changed_files,
        lambda p: p.startswith("frontend/electron/"),
    )
    if need_electron_tc:
        gates.append(
            Gate(
                id="ELECTRON-TYPECHECK",
                title="Electron 主进程 / preload 类型检查",
                command=(
                    "node",
                    "node_modules/typescript/bin/tsc",
                    "-p",
                    "tsconfig.electron.json",
                    "--noEmit",
                ),
                cwd=frontend_dir,
                forbid="yarn typecheck 不覆盖 frontend/electron/，禁止跳过主进程类型检查。",
                fix="修复 frontend/electron/ 类型诊断后在 frontend/ 下重跑上述 tsc 命令。",
            )
        )

    need_vue_tc = run_all or _any_match(
        changed_files,
        lambda p: (
            p in VUE_TYPECHECK_CONFIG
            or (
                p.startswith("frontend/src/")
                and p.endswith((".ts", ".tsx", ".vue"))
                and not Path(p).stem.endswith((".test", ".spec"))
            )
        ),
    )
    if need_vue_tc:
        gates.append(
            Gate(
                id="VUE-TYPECHECK",
                title="Vue 应用与生成 API 的类型检查",
                command=("yarn", "typecheck"),
                cwd=frontend_dir,
                forbid="禁止通过强制类型转换掩盖生成 API 与调用方的类型不一致。",
                fix="修正调用方的类型处理或从后端模型重新生成 API，再于 frontend/ 下运行 yarn typecheck。",
            )
        )

    need_i18n = run_all or _any_match(
        changed_files,
        lambda p: (
            p.startswith(("frontend/src/", "res/i18n/"))
            or p == "frontend/scripts/i18n-audit.mjs"
        ),
    )
    if need_i18n:
        gates.append(
            Gate(
                id="I18N-AUDIT",
                title="多语言词表完整性检查",
                command=("yarn", "audit:i18n", "--check"),
                cwd=frontend_dir,
                forbid="禁止只改中文漏翻 en-US/ja-JP，也禁止翻译驱动逻辑的中文字面量（如 '运行'）。",
                fix="同步补齐三语词条后，在 frontend/ 下重跑 yarn audit:i18n --check。",
            )
        )

    need_fe_test = run_all or _any_match(
        changed_files,
        lambda p: p.startswith(
            ("frontend/src/", "frontend/electron/", "frontend/scripts/")
        ),
    )
    if need_fe_test:
        gates.append(
            Gate(
                id="FRONTEND-TEST",
                title="前端单元测试",
                command=("yarn", "test"),
                cwd=frontend_dir,
                forbid="禁止为了通过测试删掉断言或跳过用例；失败先确认是本次改动引入还是既有偶发。",
                fix="按失败用例修复实现或补正期望值后在 frontend/ 下重跑 yarn test；既有偶发单跑该文件复核。",
            )
        )

    need_plugin_compliance = run_all or _any_match(
        changed_files,
        lambda p: (
            (
                p.startswith(("app/plugin/", "plugins/", "frontend/src/host/"))
                and not p.endswith(".test.ts")
            )
            or p == "scripts/plugin_compliance_check.py"
        ),
    )
    if need_plugin_compliance:
        gates.append(
            Gate(
                id="PLUGIN-COMPLIANCE",
                title="插件契约与调用/输出合规检查（一期：基础 + 游戏 + UI）",
                command=(
                    "uv",
                    "run",
                    "--no-sync",
                    "python",
                    "scripts/plugin_compliance_check.py",
                    "--dev",
                    "--mode",
                    "dev-preflight",
                ),
                cwd=repo_root,
                forbid="禁止绕过插件合规检查，禁止在插件源码中直接导入 app.* 或污染宿主全局样式。",
                fix="根据输出的规则编号、文件行号与标准规范修复插件后重跑。",
            )
        )

    need_backend_test = run_all or _any_match(
        changed_files,
        lambda p: p.startswith(("app/", "tests/")),
    )
    if need_backend_test:
        gates.append(
            Gate(
                id="BACKEND-TEST",
                title="后端单元测试",
                command=(
                    "uv",
                    "run",
                    "--no-sync",
                    "python",
                    "-m",
                    "pytest",
                    "-q",
                    "tests",
                    "--ignore=tests/plugin_acceptance",
                ),
                cwd=repo_root,
                forbid="禁止用 -k 只跑自己关心的用例充当全量结论，也不要改动无关测试来消错。",
                fix="按失败用例修复实现后在仓库根目录重跑上述命令。",
            )
        )

    need_e2e_harness = run_all or _any_match(
        changed_files,
        lambda p: p.startswith("frontend/e2e/"),
    )
    if need_e2e_harness:
        gates.append(
            Gate(
                id="E2E-HARNESS",
                title="E2E 基础设施契约自检",
                command=("node", "--test", "e2e/harness.check.mjs"),
                cwd=frontend_dir,
                forbid="禁止绕过 frontend/e2e/run.mjs 或破坏数据根隔离与真实运行锁。",
                fix="按失败输出修复 frontend/e2e/ 契约后在 frontend/ 下重跑 yarn e2e:check。",
            )
        )

    need_changelog = run_all or _any_match(
        changed_files,
        lambda p: (
            p.startswith(CHANGELOG_TRIGGER_PREFIXES)
            or p.startswith("changelog.d/")
            or p in CHANGELOG_TRIGGER_FILES
        ),
    )
    if need_changelog:
        cmd = [
            "uv",
            "run",
            "--no-sync",
            "python",
            "scripts/changelog.py",
            "check",
            "--pr-base",
            base_ref,
            "--pr-kind",
            "normal",
        ]
        if skip_changelog:
            cmd.append("--skip-changelog")
        gates.append(
            Gate(
                id="CHANGELOG",
                title="更新日志碎片与版本号检查",
                command=tuple(cmd),
                cwd=repo_root,
                forbid="普通 PR 禁止手改 CHANGELOG.md、res/version.json 或版本号；用户可见改动禁止滥用 skip-changelog。",
                fix='用户可见改动运行 uv run --no-sync python scripts/changelog.py add <分类> <项目键> "<不超过50字>"；纯文档/测试/CI 给 PR 打 skip-changelog 标签并加 --skip-changelog 重跑。',
            )
        )

    return gates


def format_failure(gate: Gate, output: str) -> str:
    """展示失败命令、修复指引与日志摘要。"""
    tail = "\n".join(output.strip().splitlines()[-20:])
    lines = [
        f"[FAIL][{gate.id}] {gate.title}",
        f"  命令：{' '.join(gate.command)}",
        f"  禁止：{gate.forbid}",
        f"  修复：{gate.fix}",
    ]
    if tail:
        lines.append("  输出摘要：")
        for line in tail.splitlines():
            lines.append(f"    {line}")
    return "\n".join(lines)


def run_gates(gates: list[Gate], *, dry_run: bool = False) -> int:
    """依次执行门禁并返回退出码（0 表示全通过）。"""
    if dry_run:
        print(f"将执行 {len(gates)} 项本地预检门禁（dry-run）：")
        for gate in gates:
            print(f"  - [{gate.id}] {gate.title}: {' '.join(gate.command)}")
        return 0

    failures: list[str] = []
    for gate in gates:
        print(f"==> [{gate.id}] {gate.title} ...", flush=True)
        resolved = shutil.which(gate.command[0])
        if resolved is None:
            failures.append(
                format_failure(
                    gate,
                    f"未找到可执行命令 '{gate.command[0]}'，请确认对应工具链已安装并加入 PATH。",
                )
            )
            print(f"    FAIL [{gate.id}] (missing executable: {gate.command[0]})")
            continue
        proc = subprocess.run(
            (resolved, *gate.command[1:]),
            cwd=gate.cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if proc.returncode == 0:
            print(f"    PASS [{gate.id}]")
            continue
        combined = "\n".join(
            part for part in (proc.stdout, proc.stderr) if part.strip()
        )
        failures.append(format_failure(gate, combined))
        print(f"    FAIL [{gate.id}] (exit={proc.returncode})")

    if failures:
        print("\n" + "=" * 60)
        print(f"本地预检未通过：{len(failures)}/{len(gates)} 项失败\n")
        print("\n\n".join(failures))
        return 1

    print(f"\n本地预检全部通过：{len(gates)}/{len(gates)} 项 PASS。")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="AUTO-MAS 本地 PR 一键预检：按改动路径自动运行对应 CI 门禁。"
    )
    parser.add_argument(
        "--base",
        default="origin/dev",
        help="对比基线分支（默认 origin/dev）",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        dest="run_all",
        help="忽略 diff 过滤，执行全部本地门禁",
    )
    parser.add_argument(
        "--skip-changelog",
        action="store_true",
        help="纯文档/测试/CI 改动时跳过更新日志碎片要求",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="仅列出将要执行的门禁，不实际运行",
    )
    args = parser.parse_args(argv)

    changed = [] if args.run_all else collect_changed_files(args.base)
    if not args.run_all:
        print(f"检测到 {len(changed)} 个改动文件（基线：{args.base}）。")

    gates = plan_gates(
        changed,
        base_ref=args.base,
        run_all=args.run_all,
        skip_changelog=args.skip_changelog,
    )
    return run_gates(gates, dry_run=args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
