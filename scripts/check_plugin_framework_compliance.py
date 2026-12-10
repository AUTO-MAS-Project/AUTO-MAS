#!/usr/bin/env python3
"""Project #6 插件框架 PR 合规审查脚本。

提供两个子命令：
1. ``scope``：判断当前 PR 是否属于 GitHub Project #6（跟踪 Issue #2435 及其子任务），
   并输出受影响的校验通道（Python / Electron）。非 Project #6 PR 正常跳过。
2. ``check``：仅针对本次 PR 改动的路径执行确定性框架代码合规检查，不误伤未开工的
   重构任务（如 T09–T21）或无关存量文件。
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PARENT_ISSUE = 2435
PROJECT_SCOPE_LABELS = frozenset({"project-6", "plugin-framework"})
SELF_CHECK_FILES = frozenset(
    {
        ".github/workflows/plugin-framework-review.yml",
        "scripts/check_plugin_framework_compliance.py",
        "tests/scripts/test_plugin_framework_compliance.py",
    }
)
PYTHON_FRAMEWORK_PREFIXES = (
    "app/plugin/",
    "app/core/plugin/",
    "plugins/auto_mas_core/",
)
PYTHON_FRAMEWORK_FILES = frozenset(
    {
        "app/core/operation_restore.py",
        "app/api/plugin.py",
        "app/api/update.py",
        "scripts/plugin_compliance_check.py",
        "scripts/check_plugin_framework_compliance.py",
        "tests/scripts/test_plugin_framework_compliance.py",
        "tests/scripts/test_plugin_compliance_cli.py",
    }
)
ELECTRON_FRAMEWORK_PREFIXES = ("frontend/electron/services/runtime/",)
ELECTRON_FRAMEWORK_FILES = frozenset(
    {
        "frontend/electron/services/operationHandoffService.ts",
        "frontend/electron/services/appUpdateService.ts",
        "frontend/electron/services/backendService.ts",
    }
)

UTILS_FORBIDDEN_PREFIXES = (
    "app.core",
    "app.models",
    "app.services",
    "app.tools",
    "app.task",
    "app.api",
    "app.config",
    "app.plugin",
)
CLIENT_COMPLIANCE_GUARD_PREFIXES = (
    "app/core/plugin/",
    "app/plugin/runtime/",
    "app/plugin/uv/",
    "app/api/",
)
FORBIDDEN_CLIENT_COMPLIANCE_TOKENS = (
    "market_compliance_mode",
    "AUTO_MAS_PLUGIN_MARKET_COMPLIANCE",
)
REMOVED_PROTOCOL_GUARD_PREFIXES = ("app/plugin/compliance/",)
REMOVED_PROTOCOL_GUARD_FILES = frozenset({"app/plugin/runtime/loader.py"})

ISSUE_REF_RE = re.compile(
    r"(?:(?<![A-Za-z0-9_])#(?P<short>\d+)\b|/issues/(?P<url>\d+)\b)"
)
PROJECT_URL_RE = re.compile(r"github\.com/orgs/AUTO-MAS-Project/projects/6\b", re.I)
HUNK_HEADER_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
WORKFLOW_USES_RE = re.compile(r"^\s*(?:-\s*)?uses\s*:\s*['\"]?([^\s'\"#]+)['\"]?")
PINNED_SHA_RE = re.compile(r"^[^@]+@[0-9a-f]{40}$")
RAW_EXCEPTION_NAMES = frozenset({"e", "err", "exc", "error", "exception"})


@dataclass(frozen=True)
class Finding:
    """单条框架合规问题记录。"""

    rule_id: str
    path: str
    line: int
    message: str
    suggestion: str


@dataclass(frozen=True)
class ScopeDecision:
    """PR 是否属于 Project #6 审查范围的判定结果。"""

    in_scope: bool
    reason: str
    matched_issues: tuple[int, ...]
    run_python: bool
    run_electron: bool
    scope_unknown: bool = False
    api_warning: str | None = None


def _normalize_path(raw: str) -> str:
    path = raw.strip().replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return path.lstrip("/")


def extract_issue_refs(text: str) -> set[int]:
    """从 PR 标题或正文提取所有引用的 Issue 编号。"""
    refs: set[int] = set()
    for match in ISSUE_REF_RE.finditer(text):
        num = match.group("short") or match.group("url")
        if num:
            refs.add(int(num))
    return refs


def fetch_sub_issue_numbers(
    repo: str,
    parent_issue: int,
    token: str | None,
    *,
    timeout: float = 15.0,
) -> tuple[set[int], str | None]:
    """通过 GitHub REST API 拉取父 Issue 下的全部子 Issue 编号。"""
    numbers: set[int] = set()
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "AUTO-MAS-plugin-framework-review",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    page = 1
    while page <= 20:
        url = (
            f"https://api.github.com/repos/{repo}/issues/{parent_issue}"
            f"/sub_issues?per_page=100&page={page}"
        )
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            return numbers, f"拉取 #{parent_issue} 子任务列表失败：{exc}"
        if not isinstance(payload, list):
            return numbers, f"#{parent_issue} 子任务响应格式异常"
        for item in payload:
            if isinstance(item, dict) and isinstance(item.get("number"), int):
                numbers.add(item["number"])
        if len(payload) < 100:
            return numbers, None
        page += 1
    return numbers, f"#{parent_issue} 子任务数量超过分页上限，清单可能不完整"


def fetch_pr_closing_issues(
    repo: str,
    pr_number: int,
    token: str | None,
    *,
    timeout: float = 15.0,
) -> tuple[set[int], str | None]:
    """通过 GitHub GraphQL 查询 PR Development 栏关联的 closing issues。"""
    if not token or "/" not in repo:
        return set(), None
    owner, name = repo.split("/", 1)
    query = """
    query($owner: String!, $name: String!, $number: Int!) {
      repository(owner: $owner, name: $name) {
        pullRequest(number: $number) {
          closingIssuesReferences(first: 50) {
            nodes { number }
          }
        }
      }
    }
    """
    body = json.dumps(
        {
            "query": query,
            "variables": {"owner": owner, "name": name, "number": pr_number},
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "AUTO-MAS-plugin-framework-review",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        return set(), f"查询 PR #{pr_number} Development 关联 Issue 失败：{exc}"
    if not isinstance(payload, dict) or payload.get("errors"):
        return set(), f"查询 PR #{pr_number} Development 关联 Issue 返回错误"
    pr_data = (payload.get("data") or {}).get("repository") or {}
    pull = pr_data.get("pullRequest")
    if not isinstance(pull, dict):
        return set(), f"查询 PR #{pr_number} Development 关联 Issue 响应缺失"
    nodes = (pull.get("closingIssuesReferences") or {}).get("nodes") or []
    return (
        {
            int(node["number"])
            for node in nodes
            if isinstance(node, dict) and isinstance(node.get("number"), int)
        },
        None,
    )


def _classify_changed_lanes(changed_files: Sequence[str]) -> tuple[bool, bool]:
    run_python = False
    run_electron = False
    for raw in changed_files:
        path = _normalize_path(raw)
        if (
            path in PYTHON_FRAMEWORK_FILES
            or path.startswith(PYTHON_FRAMEWORK_PREFIXES)
            or (
                path.startswith("tests/core/")
                and (
                    path.startswith("tests/core/test_plugin_")
                    or path.startswith("tests/core/test_operation_")
                    or path == "tests/core/test_runtime_operation_integration.py"
                )
            )
        ):
            run_python = True
        if path in ELECTRON_FRAMEWORK_FILES or path.startswith(
            ELECTRON_FRAMEWORK_PREFIXES
        ):
            run_electron = True
    return run_python, run_electron


def evaluate_pr_scope(
    *,
    parent_issue: int,
    sub_issues: Iterable[int],
    pr_title: str,
    pr_body: str,
    pr_labels: Iterable[str],
    closing_issues: Iterable[int] = (),
    changed_files: Sequence[str] = (),
    api_warning: str | None = None,
) -> ScopeDecision:
    """根据 Project #6 跟踪 Issue/子任务、标签和自检文件判定 PR 范围。"""
    normalized_files = [_normalize_path(p) for p in changed_files if p.strip()]
    run_python, run_electron = _classify_changed_lanes(normalized_files)

    tracked_issues = {parent_issue, *sub_issues}
    combined_text = f"{pr_title}\n{pr_body}"
    referenced = extract_issue_refs(combined_text) | set(closing_issues)
    matched = tuple(sorted(referenced & tracked_issues))

    normalized_labels = {label.strip().lower() for label in pr_labels if label.strip()}
    matched_labels = sorted(normalized_labels & PROJECT_SCOPE_LABELS)
    touched_self = sorted(set(normalized_files) & SELF_CHECK_FILES)

    if matched:
        issues_str = ", ".join(f"#{n}" for n in matched)
        return ScopeDecision(
            in_scope=True,
            reason=f"命中 Project #6 关联 Issue：{issues_str}",
            matched_issues=matched,
            run_python=run_python,
            run_electron=run_electron,
            api_warning=api_warning,
        )
    if matched_labels:
        return ScopeDecision(
            in_scope=True,
            reason=f"命中 Project #6 标签：{', '.join(matched_labels)}",
            matched_issues=(),
            run_python=run_python,
            run_electron=run_electron,
            api_warning=api_warning,
        )
    if PROJECT_URL_RE.search(combined_text):
        return ScopeDecision(
            in_scope=True,
            reason="PR 正文引用了 Project #6 看板链接",
            matched_issues=(),
            run_python=run_python,
            run_electron=run_electron,
            api_warning=api_warning,
        )
    if touched_self:
        return ScopeDecision(
            in_scope=True,
            reason=f"改动了框架审查 CI 自身：{', '.join(touched_self)}",
            matched_issues=(),
            run_python=True,
            run_electron=run_electron,
            api_warning=api_warning,
        )
    if api_warning:
        return ScopeDecision(
            in_scope=False,
            reason=f"无法确认 PR 是否属于 Project #6，请重试（{api_warning}）",
            matched_issues=(),
            run_python=False,
            run_electron=False,
            scope_unknown=True,
            api_warning=api_warning,
        )
    return ScopeDecision(
        in_scope=False,
        reason="未关联 Project #6 (#2435 及其子任务) 或对应标签，跳过框架专项审查",
        matched_issues=(),
        run_python=False,
        run_electron=False,
        scope_unknown=False,
        api_warning=None,
    )


def parse_changed_lines_by_file(diff_text: str) -> dict[str, set[int]]:
    """解析 unified=0 git diff，返回每个文件的新增/改动目标行号集合。"""
    changed: dict[str, set[int]] = {}
    current_file: str | None = None
    for line in diff_text.splitlines():
        if line.startswith("+++ b/"):
            current_file = _normalize_path(line[6:])
            changed.setdefault(current_file, set())
        elif line.startswith("+++ /dev/null"):
            current_file = None
        elif current_file is not None and line.startswith("@@ "):
            match = HUNK_HEADER_RE.match(line)
            if not match:
                continue
            start = int(match.group(1))
            count = int(match.group(2)) if match.group(2) is not None else 1
            if count > 0:
                changed[current_file].update(range(start, start + count))
    return changed


def collect_git_diff(
    repo_root: Path,
    base_sha: str,
    *,
    include_worktree: bool = False,
) -> dict[str, set[int]]:
    """收集相对 base_sha 的变更文件及新增/修改行号。"""
    cmd = ["git", "diff", "-U0", "--diff-filter=ACMR", base_sha]
    if not include_worktree:
        cmd.append("HEAD")
    proc = subprocess.run(
        cmd,
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    changed = parse_changed_lines_by_file(proc.stdout)
    if include_worktree:
        untracked = subprocess.run(
            ["git", "ls-files", "--others", "--exclude-standard"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=True,
        )
        for raw in untracked.stdout.splitlines():
            rel = _normalize_path(raw)
            if not rel:
                continue
            full = repo_root / rel
            if full.is_file():
                line_count = len(
                    full.read_text(encoding="utf-8", errors="replace").splitlines()
                )
                changed[rel] = set(range(1, line_count + 1))
    return changed


def _line_in_scope(lineno: int, changed_lines: set[int] | None) -> bool:
    return changed_lines is None or lineno in changed_lines


def _node_touches_changed_lines(node: ast.AST, changed_lines: set[int] | None) -> bool:
    if changed_lines is None:
        return True
    start = getattr(node, "lineno", None)
    if start is None:
        return False
    end = getattr(node, "end_lineno", start) or start
    return any(line in changed_lines for line in range(start, end + 1))


def _check_utils_boundary(path: str, tree: ast.AST) -> list[Finding]:
    findings: list[Finding] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith(UTILS_FORBIDDEN_PREFIXES):
                    findings.append(
                        Finding(
                            rule_id="FW-BOUNDARY-01",
                            path=path,
                            line=node.lineno,
                            message=f"app/utils 禁止反向导入应用层模块 `{alias.name}`",
                            suggestion="请由调用方显式传入数据/回调，或将业务策略迁移至 app/core。",
                        )
                    )
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module.startswith(UTILS_FORBIDDEN_PREFIXES):
                findings.append(
                    Finding(
                        rule_id="FW-BOUNDARY-01",
                        path=path,
                        line=node.lineno,
                        message=f"app/utils 禁止反向导入应用层模块 `{node.module}`",
                        suggestion="请由调用方显式传入数据/回调，或将业务策略迁移至 app/core。",
                    )
                )
    return findings


def _check_api_cross_private_import(path: str, tree: ast.AST) -> list[Finding]:
    findings: list[Finding] = []
    current_module = path[:-3].replace("/", ".")
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or not node.module:
            continue
        if not node.module.startswith("app.api.") or node.module == current_module:
            continue
        for alias in node.names:
            if alias.name.startswith("_"):
                findings.append(
                    Finding(
                        rule_id="FW-BOUNDARY-02",
                        path=path,
                        line=node.lineno,
                        message=(
                            f"路由模块禁止跨模块导入私有符号 `{node.module}.{alias.name}`"
                        ),
                        suggestion="将共享依赖提升为公开宿主依赖模块，不要在 app/api 路由间互导私有辅助函数。",
                    )
                )
    return findings


def _check_sdk_facade_exports(
    path: str, tree: ast.Module, changed_lines: set[int] | None
) -> list[Finding]:
    findings: list[Finding] = []
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and any(
            alias.name == "*" for alias in node.names
        ):
            if _line_in_scope(node.lineno, changed_lines):
                findings.append(
                    Finding(
                        rule_id="FW-BOUNDARY-03",
                        path=path,
                        line=node.lineno,
                        message="公开 SDK 模块禁止新增通配符导入 `import *`",
                        suggestion="改用显式具名导入与 `__all__`，避免把未承诺宿主内部符号泄露给插件。",
                    )
                )
        elif isinstance(node, ast.FunctionDef) and node.name == "__getattr__":
            if _line_in_scope(node.lineno, changed_lines):
                findings.append(
                    Finding(
                        rule_id="FW-BOUNDARY-03",
                        path=path,
                        line=node.lineno,
                        message="公开 SDK 模块禁止新增开放式 `__getattr__` 透传",
                        suggestion="按需显式声明公开符号，避免绕过 SDK 白名单。",
                    )
                )
    return findings


def _check_forbidden_tokens(
    path: str,
    text: str,
    tokens: tuple[str, ...],
    *,
    rule_id: str,
    reason: str,
    suggestion: str,
) -> list[Finding]:
    findings: list[Finding] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.lstrip()
        if stripped.startswith("#"):
            continue
        for token in tokens:
            if token in line:
                findings.append(
                    Finding(
                        rule_id=rule_id,
                        path=path,
                        line=lineno,
                        message=f"{reason}（命中 `{token}`）",
                        suggestion=suggestion,
                    )
                )
                break
    return findings


def _expr_contains_query_incomplete(node: ast.AST) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Constant) and sub.value == "QUERY_INCOMPLETE":
            return True
    return False


def _check_solver_query_incomplete(path: str, tree: ast.AST) -> list[Finding]:
    findings: list[Finding] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func_name = (
            node.func.id
            if isinstance(node.func, ast.Name)
            else node.func.attr
            if isinstance(node.func, ast.Attribute)
            else None
        )
        if func_name != "SolverInputError":
            continue
        code_arg: ast.AST | None = node.args[0] if node.args else None
        if code_arg is None:
            for kw in node.keywords:
                if kw.arg == "code":
                    code_arg = kw.value
                    break
        if code_arg is None or not _expr_contains_query_incomplete(code_arg):
            continue
        has_flag = any(
            kw.arg == "query_incomplete"
            and isinstance(kw.value, ast.Constant)
            and kw.value.value is True
            for kw in node.keywords
        )
        if not has_flag:
            findings.append(
                Finding(
                    rule_id="FW-CONTRACT-01",
                    path=path,
                    line=node.lineno,
                    message="构造 `SolverInputError('QUERY_INCOMPLETE', ...)` 漏传 `query_incomplete=True`",
                    suggestion="统一显式传入 `query_incomplete=True`，确保在线/离线输出 `queryIncomplete/retryable`。",
                )
            )
    return findings


def _check_blind_exception_swallow(
    path: str, tree: ast.AST, changed_lines: set[int] | None
) -> list[Finding]:
    findings: list[Finding] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ExceptHandler):
            continue
        if not _node_touches_changed_lines(node, changed_lines):
            continue
        is_broad = node.type is None or (
            isinstance(node.type, ast.Name) and node.type.id == "Exception"
        )
        if not is_broad:
            continue
        if len(node.body) == 1 and isinstance(node.body[0], (ast.Continue, ast.Pass)):
            stmt_name = "continue" if isinstance(node.body[0], ast.Continue) else "pass"
            findings.append(
                Finding(
                    rule_id="FW-DEFENSIVE-01",
                    path=path,
                    line=node.lineno,
                    message=f"禁止新增盲吞宽泛异常的 `except ...: {stmt_name}`",
                    suggestion="请收窄异常类型并至少记录诊断日志或向上传播失败，避免静默漏项。",
                )
            )
    return findings


def _contains_raw_exception_leak(node: ast.AST) -> str | None:
    for sub in ast.walk(node):
        if (
            isinstance(sub, ast.Call)
            and isinstance(sub.func, ast.Name)
            and sub.func.id == "str"
            and len(sub.args) == 1
            and isinstance(sub.args[0], ast.Name)
            and sub.args[0].id in RAW_EXCEPTION_NAMES
        ):
            return f"str({sub.args[0].id})"
        if (
            isinstance(sub, ast.Attribute)
            and sub.attr == "__name__"
            and isinstance(sub.value, ast.Call)
            and isinstance(sub.value.func, ast.Name)
            and sub.value.func.id == "type"
            and len(sub.value.args) == 1
            and isinstance(sub.value.args[0], ast.Name)
            and sub.value.args[0].id in RAW_EXCEPTION_NAMES
        ):
            return f"type({sub.value.args[0].id}).__name__"
    return None


def _check_api_raw_exception_response(
    path: str, tree: ast.AST, changed_lines: set[int] | None
) -> list[Finding]:
    findings: list[Finding] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Return) or node.value is None:
            continue
        if not _node_touches_changed_lines(node, changed_lines):
            continue
        leaked = _contains_raw_exception_leak(node.value)
        if leaked:
            findings.append(
                Finding(
                    rule_id="FW-API-01",
                    path=path,
                    line=node.lineno,
                    message=f"API 响应禁止直出未脱敏异常原文 `{leaked}`",
                    suggestion="请返回稳定错误码与脱敏提示文案，将原始异常详情仅写入服务端日志。",
                )
            )
    return findings


def _check_workflow_pinned_sha(path: str, text: str) -> list[Finding]:
    findings: list[Finding] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("#"):
            continue
        match = WORKFLOW_USES_RE.match(line)
        if not match:
            continue
        target = match.group(1)
        if target.startswith("./") or target.startswith("docker://"):
            continue
        if not PINNED_SHA_RE.match(target):
            findings.append(
                Finding(
                    rule_id="FW-CI-01",
                    path=path,
                    line=lineno,
                    message=f"工作流外部 Action 未固定 40 位提交 SHA：`{target}`",
                    suggestion="请固定为 `owner/repo@<40位SHA> # <版本标签>`。",
                )
            )
    return findings


def check_file(
    repo_root: Path,
    rel_path: str,
    changed_lines: set[int] | None = None,
) -> list[Finding]:
    """对单个改动文件执行适用的框架合规规则。"""
    path = _normalize_path(rel_path)
    full_path = repo_root / path
    if not full_path.is_file():
        return []

    text = full_path.read_text(encoding="utf-8", errors="replace")
    findings: list[Finding] = []

    if path.startswith(".github/workflows/") and path.endswith((".yml", ".yaml")):
        findings.extend(_check_workflow_pinned_sha(path, text))
        return findings

    if not path.endswith(".py"):
        return findings

    if path.startswith(CLIENT_COMPLIANCE_GUARD_PREFIXES):
        findings.extend(
            _check_forbidden_tokens(
                path,
                text,
                FORBIDDEN_CLIENT_COMPLIANCE_TOKENS,
                rule_id="FW-COMPLIANCE-01",
                reason="发行版客户端禁止恢复合规门禁或重扫开关（已拍板方案 A）",
                suggestion="合规门禁仅留在市场侧与开发/CI 侧，客户端只保留版本、完整性、撤包与交接校验。",
            )
        )

    if path.startswith(REMOVED_PROTOCOL_GUARD_PREFIXES) or (
        path in REMOVED_PROTOCOL_GUARD_FILES
    ):
        findings.extend(
            _check_forbidden_tokens(
                path,
                text,
                ("PLUGIN_API_VERSION",),
                rule_id="FW-COMPLIANCE-02",
                reason="禁止恢复已退场的旧协议号 `PLUGIN_API_VERSION` 校验",
                suggestion="旧协议号已移除，请直接以真实 Core/SDK 版本与 PLUGIN 入口契约为准。",
            )
        )

    try:
        tree = ast.parse(text, filename=path)
    except SyntaxError as exc:
        findings.append(
            Finding(
                rule_id="FW-SYNTAX-01",
                path=path,
                line=exc.lineno or 1,
                message=f"Python 语法解析失败：{exc.msg}",
                suggestion="请先修复语法错误。",
            )
        )
        return findings

    if path.startswith("app/utils/"):
        findings.extend(_check_utils_boundary(path, tree))

    if path.startswith("app/api/"):
        findings.extend(_check_api_cross_private_import(path, tree))

    if path.startswith("plugins/auto_mas_core/"):
        findings.extend(_check_sdk_facade_exports(path, tree, changed_lines))

    if path == "app/plugin/runtime/solver_input.py":
        findings.extend(_check_solver_query_incomplete(path, tree))

    if path.startswith(("app/plugin/", "app/core/plugin/")):
        findings.extend(_check_blind_exception_swallow(path, tree, changed_lines))

    if path == "app/api/core.py" or (
        path.startswith("app/api/plugin") and path.endswith(".py")
    ):
        findings.extend(_check_api_raw_exception_response(path, tree, changed_lines))

    return findings


def render_markdown_summary(
    checked_files: Sequence[str],
    findings: Sequence[Finding],
    *,
    scope_reason: str | None = None,
) -> str:
    """渲染适用于 GitHub Step Summary 的中文 Markdown 报告。"""
    lines = ["## Project #6 插件框架代码合规审查", ""]
    if scope_reason:
        lines.append(f"- 触发依据：{scope_reason}")
    lines.append(
        f"- 审查文件数：{len(checked_files)}（仅检查本次 PR 改动路径，不误伤未开工任务）"
    )
    lines.append(f"- 命中问题数：{len(findings)}")
    lines.append("")
    if not findings:
        lines.append("✅ 本次 PR 改动路径全部通过框架合规静态审查。")
        return "\n".join(lines) + "\n"

    lines.extend(
        [
            "| 规则 | 位置 | 问题描述 | 建议改法 |",
            "| --- | --- | --- | --- |",
        ]
    )
    for item in findings:
        msg = item.message.replace("|", "\\|")
        sug = item.suggestion.replace("|", "\\|")
        lines.append(
            f"| `{item.rule_id}` | `{item.path}:{item.line}` | {msg} | {sug} |"
        )
    return "\n".join(lines) + "\n"


def _write_github_output(output_path: Path, values: dict[str, str]) -> None:
    with output_path.open("a", encoding="utf-8") as fh:
        for key, value in values.items():
            clean = value.replace("\r", " ").replace("\n", " ")
            fh.write(f"{key}={clean}\n")


def _cmd_scope(args: argparse.Namespace) -> int:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    sub_issues: set[int] = set()
    api_warnings: list[str] = []
    closing_issues: set[int] = set()

    if args.repo and not args.offline:
        sub_issues, sub_warning = fetch_sub_issue_numbers(
            args.repo, args.parent_issue, token
        )
        if sub_warning:
            api_warnings.append(sub_warning)
        if args.pr_number:
            closing_issues, closing_warning = fetch_pr_closing_issues(
                args.repo, args.pr_number, token
            )
            if closing_warning:
                api_warnings.append(closing_warning)

    api_warning = "；".join(api_warnings) if api_warnings else None

    changed_files: list[str] = list(args.changed_files or [])
    if args.base_sha:
        diff_map = collect_git_diff(
            Path(args.repo_root),
            args.base_sha,
            include_worktree=args.include_worktree,
        )
        changed_files.extend(diff_map.keys())

    labels = [item for item in (args.pr_labels or "").split(",") if item.strip()]
    decision = evaluate_pr_scope(
        parent_issue=args.parent_issue,
        sub_issues=sub_issues,
        pr_title=args.pr_title or "",
        pr_body=args.pr_body or "",
        pr_labels=labels,
        closing_issues=closing_issues,
        changed_files=changed_files,
        api_warning=api_warning,
    )

    in_gha = os.environ.get("GITHUB_ACTIONS") == "true"
    if decision.scope_unknown:
        if in_gha:
            print(f"::error::{decision.reason}")
        if args.summary_file:
            with Path(args.summary_file).open("a", encoding="utf-8") as fh:
                fh.write(
                    f"## Project #6 插件框架代码合规审查\n\n❌ {decision.reason}\n"
                )
    elif decision.api_warning and in_gha:
        print(f"::warning::{decision.api_warning}")

    outputs = {
        "in_scope": "true" if decision.in_scope else "false",
        "scope_unknown": "true" if decision.scope_unknown else "false",
        "reason": decision.reason,
        "matched_issues": ",".join(str(n) for n in decision.matched_issues),
        "run_python": "true" if decision.run_python else "false",
        "run_electron": "true" if decision.run_electron else "false",
    }
    if args.github_output:
        _write_github_output(Path(args.github_output), outputs)

    print(json.dumps(outputs, ensure_ascii=False))
    return 1 if decision.scope_unknown else 0


def _cmd_check(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root).resolve()
    file_line_map: dict[str, set[int] | None] = {}
    if args.base_sha:
        for rel, lines in collect_git_diff(
            repo_root, args.base_sha, include_worktree=args.include_worktree
        ).items():
            file_line_map[rel] = lines
    for raw in args.files or []:
        file_line_map[_normalize_path(raw)] = None

    checked_files = sorted(file_line_map.keys())
    findings: list[Finding] = []
    for rel in checked_files:
        findings.extend(check_file(repo_root, rel, file_line_map[rel]))

    summary = render_markdown_summary(
        checked_files, findings, scope_reason=args.scope_reason
    )
    if args.summary_file:
        with Path(args.summary_file).open("a", encoding="utf-8") as fh:
            fh.write(summary)

    in_gha = os.environ.get("GITHUB_ACTIONS") == "true"
    for item in findings:
        if in_gha:
            print(
                f"::error file={item.path},line={item.line}::"
                f"[{item.rule_id}] {item.message}（{item.suggestion}）"
            )
        else:
            print(
                f"[{item.rule_id}] {item.path}:{item.line}: "
                f"{item.message} -> {item.suggestion}"
            )

    if not findings:
        print(f"框架合规静态审查通过（共检查 {len(checked_files)} 个改动文件）。")
        return 0
    return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Project #6 插件框架 PR 合规审查工具")
    subparsers = parser.add_subparsers(dest="command", required=True)

    scope_parser = subparsers.add_parser(
        "scope", help="判断 PR 是否属于 Project #6 范围"
    )
    scope_parser.add_argument("--repo", default="")
    scope_parser.add_argument("--parent-issue", type=int, default=DEFAULT_PARENT_ISSUE)
    scope_parser.add_argument("--pr-number", type=int, default=0)
    scope_parser.add_argument("--pr-title", default="")
    scope_parser.add_argument("--pr-body", default="")
    scope_parser.add_argument("--pr-labels", default="")
    scope_parser.add_argument("--base-sha", default="")
    scope_parser.add_argument("--include-worktree", action="store_true")
    scope_parser.add_argument("--changed-files", nargs="*", default=[])
    scope_parser.add_argument("--repo-root", default=str(REPO_ROOT))
    scope_parser.add_argument("--github-output", default="")
    scope_parser.add_argument("--summary-file", default="")
    scope_parser.add_argument("--offline", action="store_true")
    scope_parser.set_defaults(func=_cmd_scope)

    check_parser = subparsers.add_parser("check", help="对改动文件执行框架合规静态检查")
    check_parser.add_argument("--base-sha", default="")
    check_parser.add_argument("--include-worktree", action="store_true")
    check_parser.add_argument("--files", nargs="*", default=[])
    check_parser.add_argument("--repo-root", default=str(REPO_ROOT))
    check_parser.add_argument("--summary-file", default="")
    check_parser.add_argument("--scope-reason", default="")
    check_parser.set_defaults(func=_cmd_check)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
