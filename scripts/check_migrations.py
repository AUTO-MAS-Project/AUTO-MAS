#!/usr/bin/env python3
"""AUTO-MAS 数据迁移门禁（纯标准库）。

检查项：
1. ``app/migrations/versions/`` 必须满足严格 1 对 1 单链、禁 ``downgrade``、AST 沙箱。
2. 相对于基线提交，禁止修改/删除/重命名已存在的 ``versions/*.py``、``legacy/**`` 与 ``*.frozen.json``。
3. 新增 ``REVISION >= 2`` 的迁移脚本时，PR 必须带 ``data-migration`` 标签且配套前驱冻结样本 ``000{N-1}.frozen.json``。
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.migrations.pipeline import MigrationError
from app.migrations.runner import VERSION_FILENAME_RE, discover_versions

VERSIONS_PREFIX = "app/migrations/versions/"
LEGACY_PREFIX = "app/migrations/legacy/"
FIXTURES_PREFIX = "tests/core/fixtures/migrations/versions/"
FROZEN_SUFFIX = ".frozen.json"


def _is_frozen_path(rel_path: str) -> bool:
    if rel_path.startswith(LEGACY_PREFIX):
        return True
    if rel_path.startswith(VERSIONS_PREFIX) and rel_path.endswith(".py"):
        return rel_path != f"{VERSIONS_PREFIX}__init__.py"
    if rel_path.startswith(FIXTURES_PREFIX) and rel_path.endswith(FROZEN_SUFFIX):
        return True
    return False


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
        raise MigrationError(
            f"git diff 失败（base={base}, head={head}）: {proc.stderr.strip()}"
        )
    entries: list[tuple[str, str]] = []
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        status, rel_path = line.split("\t", 1)
        entries.append((status.strip(), rel_path.strip().replace("\\", "/")))
    return entries


def check_migration_diff(
    entries: list[tuple[str, str]],
    *,
    repo_root: Path = REPO_ROOT,
    has_data_migration_label: bool = False,
) -> list[str]:
    """根据 git 差分列表检查冻结红线、标签门禁与冻结样本配套。"""
    problems: list[str] = []
    added_non_baseline: list[tuple[str, int]] = []

    for status, rel_path in entries:
        code = status[:1]
        if code in ("M", "D") and _is_frozen_path(rel_path):
            problems.append(
                f"禁止修改或删除已冻结的迁移/样本文件（{status}）: {rel_path}"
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
    """若基线已包含 ``legacy/``，则禁止在后续 PR 中继续往 ``legacy/`` 新增文件。"""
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
    parser = argparse.ArgumentParser(
        description="检查 app/migrations 线性单链与冻结红线"
    )
    parser.add_argument("--base", default=None, help="基线 git ref，如 origin/dev")
    parser.add_argument("--head", default="HEAD", help="待检查 git ref，默认 HEAD")
    parser.add_argument(
        "--data-migration",
        action="store_true",
        help="PR 已带有 data-migration 标签",
    )
    args = parser.parse_args(argv)

    try:
        chain = discover_versions(REPO_ROOT / "app" / "migrations" / "versions")
    except MigrationError as exc:
        print(f"MIGRATION-GUARD 失败: {exc}", file=sys.stderr)
        return 1

    problems: list[str] = []
    if args.base:
        try:
            entries = _git_name_status(args.base, args.head, REPO_ROOT)
        except MigrationError as exc:
            print(f"MIGRATION-GUARD 失败: {exc}", file=sys.stderr)
            return 1
        problems.extend(
            check_migration_diff(
                entries,
                repo_root=REPO_ROOT,
                has_data_migration_label=args.data_migration,
            )
        )
        problems.extend(
            check_legacy_no_new_files(entries, base=args.base, repo_root=REPO_ROOT)
        )

    if problems:
        for item in problems:
            print(f"MIGRATION-GUARD 失败: {item}", file=sys.stderr)
        return 1

    print(
        f"MIGRATION-GUARD 通过：共 {len(chain)} 个迁移版本"
        f"（0001..{chain[-1].revision:04d}）。"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
