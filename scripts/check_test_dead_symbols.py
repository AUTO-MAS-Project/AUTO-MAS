#!/usr/bin/env python3
"""检查新增/改动的测试是否调用了 0 生产引用的 app/ 死函数（仅使用标准库）。

用法：
  python scripts/check_test_dead_symbols.py --base origin/dev
  python scripts/check_test_dead_symbols.py --all
"""

from __future__ import annotations

import argparse
import ast
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PROD_DIRS = ("app", "scripts", "plugins")
ROUTE_DECORATOR_HINTS = (
    "router.",
    "app.",
    ".get(",
    ".post(",
    ".put(",
    ".delete(",
    ".patch(",
    "websocket",
    "command",
    "register",
    "callback",
    "validator",
    "serializer",
    "computed_field",
    "cached_property",
    "property",
)


def _is_registered_func(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for dec in node.decorator_list:
        text = ast.unparse(dec)
        if any(hint in text for hint in ROUTE_DECORATOR_HINTS):
            return True
    return False


def _module_of(rel_posix: str) -> str:
    stem = rel_posix[:-3] if rel_posix.endswith(".py") else rel_posix
    if stem.endswith("/__init__"):
        stem = stem[: -len("/__init__")]
    return stem.replace("/", ".")


def index_production(
    root: Path,
) -> tuple[dict[str, tuple[str, int, str]], Counter[str]]:
    """返回 ({'pkg.mod.func': (rel, lineno, name)}, 全仓生产代码标识符引用计数)。"""
    defs: dict[str, tuple[str, int, str]] = {}
    all_names: set[str] = set()

    app_dir = root / "app"
    if app_dir.is_dir():
        for path in sorted(app_dir.rglob("*.py")):
            rel = path.relative_to(root).as_posix()
            try:
                tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
            except SyntaxError:
                continue
            mod = _module_of(rel)
            for node in tree.body:
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                if node.name.startswith("_") or _is_registered_func(node):
                    continue
                defs[f"{mod}.{node.name}"] = (rel, node.lineno, node.name)
                all_names.add(node.name)

    refs: Counter[str] = Counter()
    prod_files: list[Path] = []
    for name in PROD_DIRS:
        base = root / name
        if base.is_dir():
            prod_files.extend(base.rglob("*.py"))
    main_py = root / "main.py"
    if main_py.is_file():
        prod_files.append(main_py)

    for path in prod_files:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
        except SyntaxError:
            continue
        is_init = path.name == "__init__.py"
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                if node.id in all_names:
                    refs[node.id] += 1
            elif isinstance(node, ast.Attribute):
                if node.attr in all_names:
                    refs[node.attr] += 1
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name in all_names and (is_init or alias.asname):
                        refs[alias.name] += 1
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                if node.value in all_names:
                    refs[node.value] += 1

    return defs, refs


def _added_lines_by_file(root: Path, base_ref: str) -> dict[str, set[int]]:
    proc = subprocess.run(
        [
            "git",
            "diff",
            "--unified=0",
            "--diff-filter=AM",
            f"{base_ref}...HEAD",
            "--",
            "tests/",
        ],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    added: dict[str, set[int]] = {}
    current: str | None = None
    line_no = 0
    for line in proc.stdout.splitlines():
        if line.startswith("+++ b/"):
            current = line[6:].strip()
            added.setdefault(current, set())
        elif line.startswith("@@ ") and current is not None:
            match = re.search(r"\+(\d+)", line)
            line_no = int(match.group(1)) if match else 0
        elif (
            line.startswith("+") and not line.startswith("+++") and current is not None
        ):
            added[current].add(line_no)
            line_no += 1
    return added


def _changed_prod_files(root: Path, base_ref: str) -> set[str]:
    proc = subprocess.run(
        [
            "git",
            "diff",
            "--name-only",
            "--diff-filter=AM",
            f"{base_ref}...HEAD",
            "--",
            "app/",
        ],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    return {line.strip() for line in proc.stdout.splitlines() if line.strip()}


def _find_test_refs(
    test_path: Path, defs: dict[str, tuple[str, int, str]]
) -> list[tuple[int, str]]:
    """返回测试文件内引用的 (lineno, 'pkg.mod.func') 列表。"""
    try:
        tree = ast.parse(test_path.read_text(encoding="utf-8", errors="ignore"))
    except SyntaxError:
        return []

    found: list[tuple[int, str]] = []
    module_aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.ImportFrom)
            and node.module
            and (node.module == "app" or node.module.startswith("app."))
        ):
            for alias in node.names:
                fq_func = f"{node.module}.{alias.name}"
                if fq_func in defs:
                    found.append((node.lineno, fq_func))
                else:
                    module_aliases[alias.asname or alias.name] = fq_func
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("app."):
                    module_aliases[alias.asname or alias.name] = alias.name

    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            mod = module_aliases.get(node.value.id)
            if mod:
                fq_func = f"{mod}.{node.attr}"
                if fq_func in defs:
                    found.append((node.lineno, fq_func))
    return found


def find_dead_tested_functions(
    root: Path = REPO_ROOT, *, base_ref: str | None = None
) -> list[str]:
    defs, refs = index_production(root)
    dead = {fq: info for fq, info in defs.items() if refs[info[2]] == 0}
    if not dead:
        return []

    if base_ref is not None:
        added_lines = _added_lines_by_file(root, base_ref)
        changed_prod = _changed_prod_files(root, base_ref)
        targets = [root / rel for rel in sorted(added_lines) if rel.endswith(".py")]
        # 若改动了 app/ 函数，也扫描现有测试是否新增了只被测试调用的死函数
        if changed_prod:
            existing = set(targets)
            for p in sorted((root / "tests").rglob("*.py")):
                if p not in existing and (
                    p.name.startswith("test_") or p.name.endswith("_test.py")
                ):
                    targets.append(p)
    else:
        added_lines = {}
        changed_prod = set()
        targets = [
            p
            for p in sorted((root / "tests").rglob("*.py"))
            if p.name.startswith("test_") or p.name.endswith("_test.py")
        ]

    hits: list[str] = []
    seen: set[tuple[str, str]] = set()
    for test_path in targets:
        if not test_path.is_file():
            continue
        rel_test = test_path.relative_to(root).as_posix()
        touched_lines = added_lines.get(rel_test)
        for lineno, fq in _find_test_refs(test_path, dead):
            def_file, def_line, name = dead[fq]
            if base_ref is not None:
                in_added_test_line = (
                    touched_lines is not None and lineno in touched_lines
                )
                in_changed_prod_file = def_file in changed_prod
                if not (in_added_test_line or in_changed_prod_file):
                    continue
            key = (rel_test, fq)
            if key in seen:
                continue
            seen.add(key)
            hits.append(
                f"{rel_test}:{lineno} 调用了 0 生产引用的函数 `{name}`（定义于 {def_file}:{def_line}）"
            )
    return hits


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass

    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--base", default="origin/dev", help="对比基线分支（默认 origin/dev）"
    )
    mode.add_argument("--all", action="store_true", help="扫描全仓所有测试")
    args = parser.parse_args(argv)

    hits = find_dead_tested_functions(base_ref=None if args.all else args.base)
    if not hits:
        print("DEAD-TESTED-FUNCS: OK")
        return 0
    print("发现测试调用了 0 生产引用的 app/ 函数：")
    for line in hits:
        print(f"  - {line}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
