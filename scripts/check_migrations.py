#!/usr/bin/env python3
"""AUTO-MAS Alembic 迁移门禁。

仅检查 Alembic 自身不提供的 3 件事：
1. ``alembic heads`` / ``bases`` 唯一（严格单链无分叉）、命名匹配 ``000N_slug.py``、禁导入宿主模型、``downgrade()`` 只许 ``raise NotImplementedError``。
2. 相对于冻结基线（默认最新 ``v*`` 发行 tag，无 tag 时回退 ``--base``），禁止修改/删除已发版的 ``versions/*.py``、``legacy/**`` 与 ``*.frozen.json``，且禁止向 ``legacy/`` 追加新文件；尚未发版的在途脚本允许在 ``dev`` 上调整合并。
3. 新增非基线迁移（``revision != "0001"``）时，PR 必须带 ``data-migration`` 标签且配套前驱冻结样本 ``000{N-1}.frozen.json``。
"""

from __future__ import annotations

import argparse
import ast
import re
import subprocess
import sys
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

REPO_ROOT = Path(__file__).resolve().parents[1]
ALEMBIC_INI = REPO_ROOT / "app" / "migrations" / "alembic.ini"
VERSIONS_PREFIX = "app/migrations/versions/"
LEGACY_PREFIX = "app/migrations/legacy/"
FIXTURES_PREFIX = "tests/core/fixtures/migrations/versions/"
FROZEN_SUFFIX = ".frozen.json"
VERSION_FILENAME_RE = re.compile(r"^(\d{4})_([a-z0-9_]+)\.py$")
FORBIDDEN_IMPORT_PREFIXES = ("app.models", "app.plugin", "app.config")


def _is_frozen_path(rel_path: str) -> bool:
    if rel_path.startswith(LEGACY_PREFIX):
        return True
    if rel_path.startswith(VERSIONS_PREFIX) and rel_path.endswith(".py"):
        return rel_path != f"{VERSIONS_PREFIX}__init__.py"
    if rel_path.startswith(FIXTURES_PREFIX) and rel_path.endswith(FROZEN_SUFFIX):
        return True
    return False


def _is_not_implemented_downgrade(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    body = node.body
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        body = body[1:]
    if len(body) != 1 or not isinstance(body[0], ast.Raise):
        return False
    exc = body[0].exc
    if isinstance(exc, ast.Name):
        return exc.id == "NotImplementedError"
    if isinstance(exc, ast.Call) and isinstance(exc.func, ast.Name):
        return exc.func.id == "NotImplementedError"
    return False


def validate_alembic_script(path: Path, expected_rev: str) -> list[str]:
    problems: list[str] = []
    match = VERSION_FILENAME_RE.fullmatch(path.name)
    if not match:
        problems.append(f"迁移脚本命名不合规（须匹配 000N_snake_case.py）: {path.name}")
    elif match.group(1) != expected_rev:
        problems.append(
            f"{path.name}: 文件名前缀 {match.group(1)} 与 revision={expected_rev!r} 不一致"
        )

    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name == "downgrade" and not _is_not_implemented_downgrade(node):
                problems.append(
                    f"{path.name}: downgrade() 仅允许 raise NotImplementedError（只向前不回退）"
                )
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if node.module.startswith(FORBIDDEN_IMPORT_PREFIXES):
                problems.append(f"{path.name}: 禁止导入宿主模块 {node.module}")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith(FORBIDDEN_IMPORT_PREFIXES):
                    problems.append(f"{path.name}: 禁止导入宿主模块 {alias.name}")
    return problems


def check_alembic_chain(alembic_ini: Path = ALEMBIC_INI) -> tuple[list[str], int]:
    """借助官方 Alembic ``ScriptDirectory`` 校验单头、单根与脚本红线。"""
    cfg = Config(str(alembic_ini))
    script = ScriptDirectory.from_config(cfg)
    problems: list[str] = []

    heads = script.get_heads()
    bases = script.get_bases()
    if len(heads) != 1:
        problems.append(f"Alembic 必须只有一个 head（禁止分叉），当前: {heads}")
    if len(bases) != 1:
        problems.append(f"Alembic 必须只有一个 base，当前: {bases}")

    revs = list(script.walk_revisions())
    for rev in revs:
        if isinstance(rev.down_revision, tuple) and len(rev.down_revision) > 1:
            problems.append(
                f"禁止多前驱合并迁移: {rev.revision} <- {rev.down_revision}"
            )
        problems.extend(validate_alembic_script(Path(rev.path), rev.revision))

    return problems, len(revs)


def _git_name_status(base: str, head: str, repo_root: Path) -> list[tuple[str, str]]:
    proc = subprocess.run(
        ["git", "diff", "--name-status", "--no-renames", f"{base}...{head}"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"git diff 失败（base={base}, head={head}）: {proc.stderr.strip()}"
        )
    entries: list[tuple[str, str]] = []
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        status, rel_path = line.split("\t", 1)
        entries.append((status.strip(), rel_path.strip().replace("\\", "/")))
    return entries


def _latest_release_tag(repo_root: Path, ref: str) -> str | None:
    proc = subprocess.run(
        ["git", "describe", "--tags", "--abbrev=0", "--match", "v*", ref],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if proc.returncode != 0:
        return None
    tag = proc.stdout.strip()
    return tag or None


def check_migration_diff(
    entries: list[tuple[str, str]],
    *,
    repo_root: Path = REPO_ROOT,
    has_data_migration_label: bool = False,
    check_frozen: bool = True,
) -> list[str]:
    problems: list[str] = []
    added_non_baseline: list[tuple[str, int]] = []

    for status, rel_path in entries:
        code = status[:1]
        if check_frozen and code in ("M", "D") and _is_frozen_path(rel_path):
            problems.append(
                f"禁止修改或删除已发版冻结的迁移/样本文件（{status}）: {rel_path}"
            )
            continue
        if code == "A" and rel_path.startswith(VERSIONS_PREFIX):
            name = rel_path[len(VERSIONS_PREFIX) :]
            if name == "__init__.py":
                continue
            match = VERSION_FILENAME_RE.fullmatch(name)
            if not match:
                problems.append(f"新增迁移脚本命名不合规: {rel_path}")
                continue
            rev = int(match.group(1))
            if rev >= 2:
                added_non_baseline.append((rel_path, rev))

    if added_non_baseline and not has_data_migration_label:
        joined = ", ".join(path for path, _ in added_non_baseline)
        problems.append(f"新增数据迁移脚本必须给 PR 添加 data-migration 标签: {joined}")

    for rel_path, rev in added_non_baseline:
        expected_fixture = f"{FIXTURES_PREFIX}{rev - 1:04d}{FROZEN_SUFFIX}"
        if not (repo_root / expected_fixture).is_file():
            problems.append(f"新增迁移 {rel_path} 缺少前驱冻结样本: {expected_fixture}")

    return problems


def check_legacy_no_new_files(
    entries: list[tuple[str, str]], *, base: str, repo_root: Path
) -> list[str]:
    probe = subprocess.run(
        ["git", "cat-file", "-e", f"{base}:{LEGACY_PREFIX}__init__.py"],
        cwd=repo_root,
        capture_output=True,
        check=False,
    )
    if probe.returncode != 0:
        return []
    return [
        f"禁止向已冻结的 legacy/ 追加新文件: {rel_path}"
        for status, rel_path in entries
        if status.startswith("A") and rel_path.startswith(LEGACY_PREFIX)
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="检查 Alembic 单链与发版冻结红线")
    parser.add_argument("--base", default=None, help="PR 基线 git ref，如 origin/dev")
    parser.add_argument(
        "--frozen-base",
        default=None,
        help="发版冻结基线 tag/ref；省略时自动取最新 v* tag，无 tag 时回退 --base",
    )
    parser.add_argument("--head", default="HEAD", help="待检查 git ref，默认 HEAD")
    parser.add_argument(
        "--data-migration",
        action="store_true",
        help="PR 已带有 data-migration 标签",
    )
    args = parser.parse_args(argv)

    problems, count = check_alembic_chain()
    if args.base:
        pr_entries = _git_name_status(args.base, args.head, REPO_ROOT)
        frozen_base = (
            args.frozen_base or _latest_release_tag(REPO_ROOT, args.base) or args.base
        )
        frozen_entries = (
            pr_entries
            if frozen_base == args.base
            else _git_name_status(frozen_base, args.head, REPO_ROOT)
        )
        # 已发版冻结红线对照发行 tag；在途未发版脚本允许在 dev 上调整。
        problems.extend(
            check_migration_diff(
                frozen_entries,
                repo_root=REPO_ROOT,
                has_data_migration_label=True,
                check_frozen=True,
            )
        )
        problems.extend(
            check_migration_diff(
                pr_entries,
                repo_root=REPO_ROOT,
                has_data_migration_label=args.data_migration,
                check_frozen=False,
            )
        )
        problems.extend(
            check_legacy_no_new_files(
                frozen_entries, base=frozen_base, repo_root=REPO_ROOT
            )
        )

    if problems:
        for item in problems:
            print(f"MIGRATION-GUARD 失败: {item}", file=sys.stderr)
        return 1

    print(f"MIGRATION-GUARD 通过：Alembic 单链有效，共 {count} 个版本。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
