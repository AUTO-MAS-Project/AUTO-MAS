#!/usr/bin/env python3
"""AUTO-MAS CI 检查真源（.github/ci-checks.toml）统一执行脚本。

仅使用 Python 3.11+ 标准库，同时服务两条链路：
- GitHub Actions：`python scripts/ci_checks.py run <ID>` / `run --suite <suite>`
- 本地检查：`python scripts/ci_checks.py check [--fast] [--all]`
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATH = REPO_ROOT / ".github" / "ci-checks.toml"

VALID_ENVS = frozenset({"git", "stdlib", "uv", "python", "frontend", "frontend+python"})
VALID_TIERS = frozenset({"fast", "full"})


@dataclass(frozen=True)
class CheckSpec:
    """单条 CI/本地检查定义。"""

    id: str
    title: str
    cwd: str
    command: tuple[str, ...]
    env: str
    tier: str = "full"
    workflow: str | None = None
    suite: str | None = None
    local: bool = True
    always: bool = False
    pass_changed_files: bool = False
    globs: tuple[str, ...] = ()
    exclude_globs: tuple[str, ...] = ()
    fallback_exclude_globs: tuple[str, ...] = ()
    local_args: tuple[str, ...] = ()
    forbid: str = ""
    fix: str = ""


@dataclass(frozen=True)
class Gate:
    """解析后的本地可执行门禁。"""

    id: str
    title: str
    command: tuple[str, ...]
    cwd: Path
    forbid: str
    fix: str
    env: str = "stdlib"
    tier: str = "full"


@dataclass(frozen=True)
class Manifest:
    """解析后的 .github/ci-checks.toml 清单。"""

    ci_only_workflows: tuple[str, ...]
    manifest_trigger_files: tuple[str, ...]
    checks: tuple[CheckSpec, ...]

    def get(self, check_id: str) -> CheckSpec:
        for check in self.checks:
            if check.id == check_id:
                return check
        raise KeyError(f"未在 .github/ci-checks.toml 中找到检查项：{check_id}")

    def by_suite(self, suite: str) -> list[CheckSpec]:
        matched = [check for check in self.checks if check.suite == suite]
        if not matched:
            raise KeyError(f"未在 .github/ci-checks.toml 中找到 suite：{suite}")
        return matched


def _as_str_tuple(raw: object, *, field: str, check_id: str) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        raise ValueError(f"{check_id}.{field} 必须是字符串列表")
    return tuple(raw)


def load_manifest(manifest_path: Path = MANIFEST_PATH) -> Manifest:
    """读取并校验 CI 检查表。"""
    data = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
    meta = data.get("meta", {})
    if not isinstance(meta, dict):
        raise ValueError("[meta] 必须是表结构")

    ci_only_workflows = _as_str_tuple(
        meta.get("ci_only_workflows", []), field="ci_only_workflows", check_id="meta"
    )
    manifest_trigger_files = _as_str_tuple(
        meta.get("manifest_trigger_files", []),
        field="manifest_trigger_files",
        check_id="meta",
    )

    raw_checks = data.get("checks", [])
    if not isinstance(raw_checks, list) or not raw_checks:
        raise ValueError("[[checks]] 不能为空")

    seen_ids: set[str] = set()
    checks: list[CheckSpec] = []
    for entry in raw_checks:
        if not isinstance(entry, dict):
            raise ValueError("[[checks]] 元素必须是表结构")
        check_id = entry.get("id")
        if not isinstance(check_id, str) or not check_id.strip():
            raise ValueError("检查项缺少有效 id")
        if check_id in seen_ids:
            raise ValueError(f"检查项 id 重复：{check_id}")
        if "fallback_exclude_globs" in entry and check_id != "BACKEND-TEST":
            raise ValueError(f"{check_id} 不支持 fallback_exclude_globs")
        seen_ids.add(check_id)

        title = entry.get("title")
        cwd = entry.get("cwd", ".")
        env = entry.get("env")
        tier = entry.get("tier", "full")
        command = _as_str_tuple(
            entry.get("command"), field="command", check_id=check_id
        )
        if not isinstance(title, str) or not title.strip():
            raise ValueError(f"{check_id} 缺少有效 title")
        if not isinstance(cwd, str) or not cwd.strip():
            raise ValueError(f"{check_id} 缺少有效 cwd")
        if not command:
            raise ValueError(f"{check_id} 缺少有效 command")
        if not isinstance(env, str) or env not in VALID_ENVS:
            raise ValueError(f"{check_id}.env 非法：{env!r}")
        if not isinstance(tier, str) or tier not in VALID_TIERS:
            raise ValueError(f"{check_id}.tier 非法：{tier!r}")

        workflow = entry.get("workflow")
        if workflow is not None and not isinstance(workflow, str):
            raise ValueError(f"{check_id}.workflow 必须是字符串")
        suite = entry.get("suite")
        if suite is not None and not isinstance(suite, str):
            raise ValueError(f"{check_id}.suite 必须是字符串")

        checks.append(
            CheckSpec(
                id=check_id,
                title=title,
                cwd=cwd,
                command=command,
                env=env,
                tier=tier,
                workflow=workflow,
                suite=suite,
                local=bool(entry.get("local", True)),
                always=bool(entry.get("always", False)),
                pass_changed_files=bool(entry.get("pass_changed_files", False)),
                globs=_as_str_tuple(
                    entry.get("globs"), field="globs", check_id=check_id
                ),
                exclude_globs=_as_str_tuple(
                    entry.get("exclude_globs"), field="exclude_globs", check_id=check_id
                ),
                fallback_exclude_globs=_as_str_tuple(
                    entry.get("fallback_exclude_globs"),
                    field="fallback_exclude_globs",
                    check_id=check_id,
                ),
                local_args=_as_str_tuple(
                    entry.get("local_args"), field="local_args", check_id=check_id
                ),
                forbid=str(entry.get("forbid", "")),
                fix=str(entry.get("fix", "")),
            )
        )

    return Manifest(
        ci_only_workflows=ci_only_workflows,
        manifest_trigger_files=manifest_trigger_files,
        checks=tuple(checks),
    )


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    """将 POSIX 风格 glob（支持 **）转为整串匹配正则，兼容 Python 3.11+。"""
    norm = pattern.replace("\\", "/")
    out: list[str] = ["^"]
    i = 0
    length = len(norm)
    while i < length:
        if norm[i : i + 3] == "**/":
            out.append("(?:.+/)?")
            i += 3
        elif norm[i : i + 2] == "**":
            out.append(".*")
            i += 2
        elif norm[i] == "*":
            out.append("[^/]*")
            i += 1
        elif norm[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(norm[i]))
            i += 1
    out.append("$")
    return re.compile("".join(out))


def match_glob(path: str, pattern: str) -> bool:
    norm = path.strip().replace("\\", "/")
    return _glob_to_regex(pattern).match(norm) is not None


def _matching_paths(check: CheckSpec, changed_files: list[str]) -> list[str]:
    def matches(path: str) -> bool:
        if any(match_glob(path, pattern) for pattern in check.exclude_globs):
            return False
        if any(match_glob(path, pattern) for pattern in check.globs):
            return True
        # 显式启用保守兜底的检查还覆盖未命中排除列表的其余文件。
        return bool(check.fallback_exclude_globs) and not any(
            match_glob(path, pattern) for pattern in check.fallback_exclude_globs
        )

    return [path for path in changed_files if matches(path)]


def matches_check(
    check: CheckSpec,
    changed_files: list[str],
    *,
    manifest_trigger_files: tuple[str, ...] = (),
) -> bool:
    """判断给定改动文件列表是否命中该检查项的触发条件。"""
    if check.always:
        return True
    if check.workflow and any(
        any(match_glob(path, trigger) for trigger in manifest_trigger_files)
        for path in changed_files
    ):
        return True
    return bool(_matching_paths(check, changed_files))


def workflow_paths(
    event: str, head: str, base: str, repo_root: Path = REPO_ROOT
) -> list[str]:
    """按实际合并结果计算差异。基线不可靠时返回空列表，让调用方全量检查。"""

    def git(*args: str) -> bytes:
        return subprocess.check_output(["git", *args], cwd=repo_root)

    try:
        if event == "pull_request":
            # 排队期间目标分支可能前进。确认合并提交的第二父节点属于本次 PR。
            parents = git("show", "-s", "--format=%P", "HEAD").decode("ascii").split()
            if len(parents) != 2 or parents[1] != head:
                return []
            base = parents[0]
        elif event == "merge_group" and re.fullmatch(r"[a-f0-9]{40}", base):
            if git("rev-parse", "HEAD").decode("ascii").strip() != head:
                return []
            # 队列可能包含多个 PR，必须覆盖整个队列的差异。
            git("fetch", "--no-tags", "--depth=1", "origin", base)
        else:
            return []

        raw = git("diff", "--name-only", "--no-renames", "-z", base, "HEAD", "--")
        paths = raw.decode("utf-8").split("\0")
        if paths.pop() or any(
            not p or p != p.strip() or "\n" in p or "\r" in p or "\\" in p
            for p in paths
        ):
            return []
        return paths
    except (OSError, subprocess.CalledProcessError, UnicodeError):
        return []


def workflow_scope(paths: list[str], manifest: Manifest) -> dict[str, bool]:
    """按本地预检的同一份清单选择整组检查，空差异保留完整验证。"""

    def selected(check: CheckSpec) -> bool:
        return not paths or matches_check(
            check, paths, manifest_trigger_files=manifest.manifest_trigger_files
        )

    return {
        "run_python": any(map(selected, manifest.by_suite("format-python"))),
        "run_frontend": any(
            selected(check)
            for check in manifest.by_suite("frontend")
            if check.id != "VUE-TYPECHECK"
        ),
        "run_vue_typecheck": selected(manifest.get("VUE-TYPECHECK")),
        "run_backend": any(map(selected, manifest.by_suite("backend"))),
    }


def resolve_executable(command: tuple[str, ...]) -> tuple[str, ...]:
    """解析首个可执行文件；`python` 复用当前解释器以抹平 python/python3 差异。"""
    exe = command[0]
    if exe == "python":
        return (sys.executable, *command[1:])
    resolved = shutil.which(exe)
    if resolved is None:
        if exe == "vp":
            raise FileNotFoundError(
                "未找到全局 'vp' 命令。请安装 Vite+（https://viteplus.dev/）并确认已加入 PATH。"
            )
        raise FileNotFoundError(
            f"未找到可执行命令 '{exe}'，请确认对应工具链已安装并加入 PATH。"
        )
    return (resolved, *command[1:])


def run_check(
    check: CheckSpec,
    *,
    repo_root: Path = REPO_ROOT,
    extra_args: list[str] | None = None,
) -> int:
    """以透传输出方式运行单条检查，供 GitHub Actions 直接调用。"""
    full_cmd = (*check.command, *(extra_args or ()))
    resolved = resolve_executable(full_cmd)
    work_dir = repo_root if check.cwd == "." else repo_root / check.cwd
    print(f"==> [{check.id}] {check.title}: {' '.join(full_cmd)}", flush=True)
    proc = subprocess.run(resolved, cwd=work_dir, check=False)
    return proc.returncode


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


def detect_pr_labels(repo_root: Path = REPO_ROOT) -> set[str]:
    """尝试通过 gh CLI 读取当前分支关联 PR 的标签（离线或无 PR 时返回空集）。"""
    gh_bin = shutil.which("gh")
    if gh_bin is None:
        return set()
    try:
        proc = subprocess.run(
            (gh_bin, "pr", "view", "--json", "labels"),
            cwd=repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return set()
    if proc.returncode != 0:
        return set()
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return set()
    labels = payload.get("labels")
    if not isinstance(labels, list):
        return set()
    return {
        item["name"]
        for item in labels
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    }


def _expand_local_args(args: tuple[str, ...], *, base_ref: str) -> list[str]:
    return [arg.replace("{base_ref}", base_ref) for arg in args]


def plan_gates(
    changed_files: list[str],
    *,
    base_ref: str = "origin/dev",
    run_all: bool = False,
    fast_only: bool = False,
    skip_changelog: bool = False,
    sdk_change: bool = False,
    sdk_rollback: bool = False,
    changelog_maintenance: bool = False,
    repo_root: Path = REPO_ROOT,
    manifest_path: Path = MANIFEST_PATH,
) -> list[Gate]:
    """根据 .github/ci-checks.toml 与改动文件列表规划最小必要门禁集合。"""
    manifest = load_manifest(manifest_path)
    gates: list[Gate] = []

    for check in manifest.checks:
        if not check.local:
            continue
        if fast_only and check.tier != "fast":
            continue

        cmd = [*check.command, *_expand_local_args(check.local_args, base_ref=base_ref)]
        if check.pass_changed_files:
            if run_all:
                cmd.append(".")
            else:
                existing = [
                    path
                    for path in _matching_paths(check, changed_files)
                    if (repo_root / path).is_file()
                ]
                if not existing:
                    continue
                cmd.extend(existing)
        elif not run_all and not matches_check(
            check,
            changed_files,
            manifest_trigger_files=manifest.manifest_trigger_files,
        ):
            continue

        if check.id == "CHANGELOG" and skip_changelog:
            cmd.append("--skip-changelog")
        if check.id == "SDK-CONTRACT" and sdk_change:
            cmd.append("--sdk-change")
        if check.id == "SDK-CONTRACT" and sdk_rollback:
            cmd.append("--sdk-rollback")
        if check.id == "CHANGELOG" and changelog_maintenance:
            cmd.append("--maintenance")

        work_dir = repo_root if check.cwd == "." else repo_root / check.cwd
        gates.append(
            Gate(
                id=check.id,
                title=check.title,
                command=tuple(cmd),
                cwd=work_dir,
                forbid=check.forbid,
                fix=check.fix,
                env=check.env,
                tier=check.tier,
            )
        )

    return gates


def _find_git_common_root(repo_root: Path) -> Path | None:
    proc = subprocess.run(
        ("git", "rev-parse", "--git-common-dir"),
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        return None
    raw = proc.stdout.strip()
    if not raw:
        return None
    common_dir = Path(raw)
    if not common_dir.is_absolute():
        common_dir = (repo_root / common_dir).resolve()
    return common_dir.parent


def _resolve_python_subprocess_env(
    repo_root: Path,
) -> tuple[dict[str, str] | None, str | None]:
    """为 uv run --no-sync 解析已有虚拟环境，避免在精简 worktree 中自动建出空 .venv。"""
    base_env = os.environ.copy()
    for var in ("UV_PROJECT_ENVIRONMENT", "VIRTUAL_ENV"):
        existing = base_env.get(var)
        if existing and Path(existing).exists():
            return base_env, None

    if (repo_root / ".venv").exists():
        return base_env, None

    common_root = _find_git_common_root(repo_root)
    if common_root is not None:
        shared_venv = common_root / ".venv"
        if shared_venv.exists():
            base_env["UV_PROJECT_ENVIRONMENT"] = str(shared_venv)
            return base_env, None

    return (
        None,
        "当前目录与主检出均未检测到可用 .venv（且未设置 UV_PROJECT_ENVIRONMENT / VIRTUAL_ENV）；"
        "为避免自动创建空 .venv，已跳过 uv run --no-sync 执行。请先确认现有共享环境后再运行。",
    )


def _check_gate_environment(
    gate: Gate, repo_root: Path
) -> tuple[dict[str, str] | None, str | None]:
    sub_env = os.environ.copy()
    if gate.env in ("frontend", "frontend+python"):
        node_modules = repo_root / "frontend" / "node_modules"
        if not node_modules.exists():
            return (
                None,
                f"未检测到 {node_modules}（精简 worktree 通常不自带前端依赖）；"
                "请在已有前端依赖的检出中运行该检查，或按需准备依赖。",
            )
    if gate.env in ("python", "frontend+python"):
        py_env, py_err = _resolve_python_subprocess_env(repo_root)
        if py_err is not None:
            return None, py_err
        assert py_env is not None
        sub_env = py_env
    return sub_env, None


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


def _summarize_process_output(stdout: str, stderr: str) -> str:
    out_lines = stdout.strip().splitlines()
    err_lines = stderr.strip().splitlines()
    if out_lines and err_lines:
        # 同时有 stdout/stderr 时分别保留尾部，避免退出清理日志淹没真实失败摘要。
        return "\n".join([*out_lines[-12:], *err_lines[-8:]])
    return "\n".join((out_lines or err_lines)[-20:])


def run_gates(
    gates: list[Gate],
    *,
    dry_run: bool = False,
    repo_root: Path = REPO_ROOT,
) -> int:
    """依次执行门禁并返回退出码（0 表示全通过）。"""
    if dry_run:
        print(f"将执行 {len(gates)} 项本地预检门禁（dry-run）：")
        for gate in gates:
            print(
                f"  - [{gate.id}][{gate.tier}] {gate.title}: {' '.join(gate.command)}"
            )
        return 0

    failures: list[str] = []
    for gate in gates:
        print(f"==> [{gate.id}] {gate.title} ...", flush=True)
        sub_env, env_err = _check_gate_environment(gate, repo_root)
        if env_err is not None:
            failures.append(format_failure(gate, env_err))
            print(f"    FAIL [{gate.id}] (environment not ready)")
            continue

        try:
            resolved_cmd = resolve_executable(gate.command)
        except FileNotFoundError as exc:
            failures.append(format_failure(gate, str(exc)))
            print(f"    FAIL [{gate.id}] (missing executable: {gate.command[0]})")
            continue

        proc = subprocess.run(
            resolved_cmd,
            cwd=gate.cwd,
            env=sub_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if proc.returncode == 0:
            print(f"    PASS [{gate.id}]")
            continue
        summary = _summarize_process_output(proc.stdout, proc.stderr)
        failures.append(format_failure(gate, summary))
        print(f"    FAIL [{gate.id}] (exit={proc.returncode})")

    if failures:
        print("\n" + "=" * 60)
        print(f"本地预检未通过：{len(failures)}/{len(gates)} 项失败\n")
        print("\n\n".join(failures))
        return 1

    print(f"\n本地预检全部通过：{len(gates)}/{len(gates)} 项 PASS。")
    return 0


def _add_check_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--base",
        default="origin/dev",
        help="对比基线分支（默认 origin/dev）",
    )
    parser.add_argument(
        "--fast",
        action="store_true",
        dest="fast_only",
        help="仅执行 tier = fast 的秒级检查（用于快速复核）",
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
        "--sdk-change",
        action="store_true",
        help="本次 PR 带有 sdk-change 标签时传入该开关",
    )
    parser.add_argument(
        "--sdk-rollback",
        action="store_true",
        help="按 sdk-rollback 标签校验上一开发修订",
    )
    parser.add_argument(
        "--changelog-maintenance",
        action="store_true",
        help="按 changelog-maintenance 标签检查更新日志",
    )
    parser.add_argument(
        "--detect-pr-labels",
        action="store_true",
        help="自动通过 gh 读取当前分支关联 PR 的更新日志和 SDK 标签",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="仅列出将要执行的门禁，不实际运行",
    )


def _execute_check_args(args: argparse.Namespace) -> int:
    skip_changelog = args.skip_changelog
    sdk_change = args.sdk_change
    sdk_rollback = args.sdk_rollback
    changelog_maintenance = args.changelog_maintenance
    if args.detect_pr_labels:
        labels = detect_pr_labels(REPO_ROOT)
        matched: list[str] = []
        if not skip_changelog and "skip-changelog" in labels:
            skip_changelog = True
            matched.append("skip-changelog")
        if not sdk_change and "sdk-change" in labels:
            sdk_change = True
            matched.append("sdk-change")
        if not sdk_rollback and "sdk-rollback" in labels:
            sdk_rollback = True
            matched.append("sdk-rollback")
        if not changelog_maintenance and "changelog-maintenance" in labels:
            changelog_maintenance = True
            matched.append("changelog-maintenance")
        if matched:
            print(f"[ci_checks] 已从关联 PR 读取标签：{', '.join(matched)}")

    changed = [] if args.run_all else collect_changed_files(args.base)
    if not args.run_all:
        mode = "fast" if args.fast_only else "full"
        print(f"检测到 {len(changed)} 个改动文件（基线：{args.base}，档位：{mode}）。")

    gates = plan_gates(
        changed,
        base_ref=args.base,
        run_all=args.run_all,
        fast_only=args.fast_only,
        skip_changelog=skip_changelog,
        sdk_change=sdk_change,
        sdk_rollback=sdk_rollback,
        changelog_maintenance=changelog_maintenance,
    )
    return run_gates(gates, dry_run=args.dry_run)


def _configure_utf8_stdio() -> None:
    """在英文 Windows runner（cp1252）等非 UTF-8 控制台下安全输出中文日志。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def check_main(argv: list[str] | None = None) -> int:
    """本地 PR 预检独立入口（对应 `scripts/ci_checks.py check`）。"""
    _configure_utf8_stdio()
    parser = argparse.ArgumentParser(
        description="AUTO-MAS 本地 PR 一键预检：读取 .github/ci-checks.toml 按改动路径运行对应 CI 门禁。"
    )
    _add_check_arguments(parser)
    return _execute_check_args(parser.parse_args(argv))


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_stdio()
    parser = argparse.ArgumentParser(
        description="AUTO-MAS CI 检查真源统一入口（.github/ci-checks.toml）。"
    )
    sub = parser.add_subparsers(dest="action", required=True)

    run_parser = sub.add_parser("run", help="执行单个检查 ID 或 --suite 套件（CI 用）")
    run_parser.add_argument("target", nargs="?", help="检查项 ID（如 RUFF-F821）")
    run_parser.add_argument("--suite", help="按 suite 顺序执行全部检查项")
    run_parser.add_argument(
        "extra_args",
        nargs=argparse.REMAINDER,
        help="附加给单条检查命令的额外参数（放在 -- 之后）",
    )

    check_parser = sub.add_parser(
        "check", help="按本地改动自动运行对应检查（本地/钩子用）"
    )
    _add_check_arguments(check_parser)

    sub.add_parser("scope", help="计算 PR 或合并队列的检查范围")
    sub.add_parser("list", help="列出 .github/ci-checks.toml 中所有检查项")

    args = parser.parse_args(argv)

    if args.action == "check":
        return _execute_check_args(args)

    manifest = load_manifest()

    if args.action == "scope":
        paths = workflow_paths(
            os.environ["GITHUB_EVENT_NAME"],
            os.environ.get("EXPECTED_HEAD_SHA", ""),
            os.environ.get("QUEUE_BASE_SHA", ""),
        )
        if not paths:
            print("无法确认非空差异，运行完整检查。")
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as out:
            for key, enabled in workflow_scope(paths, manifest).items():
                line = f"{key}={str(enabled).lower()}"
                print(line)
                print(line, file=out)
        return 0

    if args.action == "list":
        for check in manifest.checks:
            wf = check.workflow or "local-only"
            print(f"{check.id:20s} [{check.tier:4s}] [{wf}] {' '.join(check.command)}")
        return 0

    extra = list(args.extra_args or [])
    if extra and extra[0] == "--":
        extra = extra[1:]

    if args.suite:
        if extra:
            parser.error("--suite 模式不支持透传额外参数")
        for check in manifest.by_suite(args.suite):
            rc = run_check(check)
            if rc != 0:
                return rc
        return 0

    if not args.target:
        parser.error("请指定检查项 ID 或 --suite")
    check = manifest.get(args.target)
    return run_check(check, extra_args=extra)


if __name__ == "__main__":
    sys.exit(main())
