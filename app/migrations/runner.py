"""线性版本目录（``app/migrations/versions/``）扫描、校验与原子执行器。

本模块仅依赖 Python 标准库，确保新迁移体系不绑定具体存储后端或业务模型。
"""

from __future__ import annotations

import ast
import importlib.util
import re
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from .context import DocDumper, DocLoader, MigrationContext
from .pipeline import MigrationError, UnsupportedFutureVersionError

VERSIONS_DIR = Path(__file__).resolve().parent / "versions"
VERSION_FILENAME_RE = re.compile(r"^(\d{4})_([a-z0-9_]+)\.py$")
FORBIDDEN_IMPORT_PREFIXES = ("app.models", "app.plugin", "app.config", "os", "shutil")


class RevisionStore(Protocol):
    """当前数据版本编号账本协议（与具体存储介质解耦）。"""

    def read(self) -> int | None: ...

    def write(self, revision: int) -> None: ...


class SQLiteRevisionStore:
    """默认账本：在 ``data/data.db`` 中维护独立 ``schema_revision`` 整型表。

    与旧版 ``version(v TEXT)`` 表互不干扰，便于平滑衔接冻结的 ``legacy/``。
    """

    def __init__(self, database_path: Path) -> None:
        self.database_path = database_path

    def read(self) -> int | None:
        if not self.database_path.is_file():
            return None
        with closing(sqlite3.connect(self.database_path)) as conn:
            row = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_revision'"
            ).fetchone()
            if row is None:
                return None
            value = conn.execute("SELECT rev FROM schema_revision LIMIT 1").fetchone()
            if value is None:
                return None
            rev = value[0]
            if not isinstance(rev, int) or isinstance(rev, bool):
                raise MigrationError(f"schema_revision 必须为整数，收到 {rev!r}")
            return rev

    def write(self, revision: int) -> None:
        if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
            raise MigrationError(f"非法 schema_revision 值: {revision!r}")
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.database_path)) as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_revision (rev INTEGER NOT NULL)"
            )
            conn.execute("DELETE FROM schema_revision")
            conn.execute("INSERT INTO schema_revision (rev) VALUES (?)", (revision,))
            conn.commit()


@dataclass(frozen=True)
class VersionSpec:
    """一个经过静态与链完整性校验的版本迁移脚本。"""

    revision: int
    down_revision: int | None
    name: str
    path: Path
    from_release: str | None
    upgrade: Callable[[MigrationContext], None]


def validate_version_ast(path: Path) -> None:
    """静态校验版本脚本：只允许 ``upgrade``、禁 ``downgrade``、禁宿主模型及直接文件操作导入。"""
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))
    has_upgrade = False

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name == "downgrade":
                raise MigrationError(
                    f"{path.name}: 禁止定义 downgrade()（只向前不回退）"
                )
            if node.name == "upgrade" and isinstance(node, ast.FunctionDef):
                has_upgrade = True
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if node.module.startswith(FORBIDDEN_IMPORT_PREFIXES):
                raise MigrationError(f"{path.name}: 禁止导入 {node.module}")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith(FORBIDDEN_IMPORT_PREFIXES):
                    raise MigrationError(f"{path.name}: 禁止导入 {alias.name}")

    if not has_upgrade:
        raise MigrationError(f"{path.name}: 必须定义 upgrade(ctx) 函数")


def _load_version_module(path: Path) -> Any:
    module_name = f"app_migration_version_{path.stem}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise MigrationError(f"无法加载迁移脚本: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def discover_versions(versions_dir: Path | None = None) -> tuple[VersionSpec, ...]:
    """扫描并校验 ``versions/000N_*.py``，返回严格 1 对 1 单链。"""
    directory = VERSIONS_DIR if versions_dir is None else versions_dir
    if not directory.is_dir():
        raise MigrationError(f"迁移版本目录不存在: {directory}")

    py_files = sorted(
        path for path in directory.glob("*.py") if path.name != "__init__.py"
    )
    specs: list[VersionSpec] = []
    seen_revisions: set[int] = set()

    for path in py_files:
        match = VERSION_FILENAME_RE.fullmatch(path.name)
        if not match:
            raise MigrationError(
                f"迁移脚本命名不合规（须匹配 000N_snake_case.py）: {path.name}"
            )
        file_rev = int(match.group(1))
        validate_version_ast(path)
        module = _load_version_module(path)

        revision = getattr(module, "REVISION", None)
        down_revision = getattr(module, "DOWN_REVISION", None)
        from_release = getattr(module, "FROM_RELEASE", None)
        upgrade_fn = getattr(module, "upgrade", None)

        if not isinstance(revision, int) or isinstance(revision, bool):
            raise MigrationError(f"{path.name}: REVISION 必须为整数")
        if revision != file_rev:
            raise MigrationError(
                f"{path.name}: 文件名前缀 {file_rev} 与 REVISION={revision} 不一致"
            )
        if revision in seen_revisions:
            raise MigrationError(f"{path.name}: 存在重复 REVISION={revision}")
        if down_revision is not None and (
            not isinstance(down_revision, int) or isinstance(down_revision, bool)
        ):
            raise MigrationError(f"{path.name}: DOWN_REVISION 必须为整数或 None")
        if from_release is not None and not isinstance(from_release, str):
            raise MigrationError(f"{path.name}: FROM_RELEASE 必须为字符串或 None")
        if not callable(upgrade_fn):
            raise MigrationError(f"{path.name}: upgrade 必须可调用")

        seen_revisions.add(revision)
        specs.append(
            VersionSpec(
                revision=revision,
                down_revision=down_revision,
                name=path.stem,
                path=path,
                from_release=from_release,
                upgrade=upgrade_fn,
            )
        )

    if not specs:
        raise MigrationError(f"迁移版本目录为空: {directory}")

    # 校验严格 1 对 1 连续单链（无分叉、无合并、无跳号）。
    first = specs[0]
    if first.revision != 1 or first.down_revision is not None:
        raise MigrationError(
            f"首条迁移须为 0001（REVISION=1, DOWN_REVISION=None），收到 {first.path.name}"
        )
    for prev, curr in zip(specs, specs[1:], strict=False):
        if curr.revision != prev.revision + 1:
            raise MigrationError(
                f"迁移编号不连续: {prev.path.name} ({prev.revision}) → {curr.path.name} ({curr.revision})"
            )
        if curr.down_revision != prev.revision:
            raise MigrationError(
                f"迁移链断链或分叉: {curr.path.name} 的 DOWN_REVISION={curr.down_revision}，"
                f"期望 {prev.revision}"
            )

    return tuple(specs)


def run_migrations(
    *,
    data_root: Path,
    store: RevisionStore,
    versions: tuple[VersionSpec, ...] | None = None,
    has_legacy_data: bool = False,
    run_legacy: Callable[[], None] | None = None,
    backup_fn: Callable[[int, int], None] | None = None,
    yaml_loader: DocLoader | None = None,
    yaml_dumper: DocDumper | None = None,
) -> int:
    """按单链原子执行待跑迁移并返回最终 ``schema_revision``。"""
    chain = discover_versions() if versions is None else versions
    latest = chain[-1].revision
    current = store.read()

    if current is None:
        if not has_legacy_data:
            store.write(latest)
            return latest
        if run_legacy is not None:
            run_legacy()
        store.write(chain[0].revision)
        current = chain[0].revision

    if current > latest:
        raise UnsupportedFutureVersionError(current, latest)
    if current == latest:
        return current

    pending = [spec for spec in chain if spec.revision > current]
    if backup_fn is not None:
        backup_fn(current, latest)

    ctx = MigrationContext(
        data_root,
        yaml_loader=yaml_loader,
        yaml_dumper=yaml_dumper,
    )
    for spec in pending:
        spec.upgrade(ctx)
        store.write(spec.revision)
        current = spec.revision
    return current
