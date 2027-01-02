"""声明式版本迁移流水线、versions/ 单链执行器、数据清单与门禁回归测试。"""

from __future__ import annotations

import ast
import copy
import importlib.util
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest

from app.core.config.upgrade import (
    CONFIG_FILES,
)
from app.core.config.upgrade import (
    LATEST_DATA_VERSION as FACADE_LATEST_DATA_VERSION,
)
from app.migrations.context import MigrationContext
from app.migrations.pipeline import (
    KNOWN_DATA_VERSIONS,
    LATEST_DATA_VERSION,
    DocumentPipeline,
    MigrationError,
    UnsupportedFutureVersionError,
    VersionPipeline,
    build_data_version_pipeline,
)
from app.migrations.registry import (
    DATA_DIRECTORIES,
    DATA_REGISTRY,
    backup_paths,
    get_data_spec,
    unregistered_paths,
)
from app.migrations.runner import (
    SQLiteRevisionStore,
    discover_versions,
    run_migrations,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS_DIR = REPO_ROOT / "app" / "migrations"
FIXTURES_DIR = Path(__file__).parent / "fixtures" / "migrations"


def _load_check_migrations():
    module_path = REPO_ROOT / "scripts" / "check_migrations.py"
    spec = importlib.util.spec_from_file_location("check_migrations", module_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_migrations"] = module
    spec.loader.exec_module(module)
    return module


def _init_version_db(path: Path, version: str) -> None:
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE version (v TEXT NOT NULL)")
        db.execute("INSERT INTO version (v) VALUES (?)", (version,))
        db.commit()


def _read_version_db(path: Path) -> str:
    with closing(sqlite3.connect(path)) as db:
        return db.execute("SELECT v FROM version").fetchone()[0]


def _build_demo_document_pipeline() -> DocumentPipeline:
    pipeline = DocumentPipeline()

    @pipeline.add_step
    def v1_to_v2(doc: dict) -> dict:
        data = doc["data"]
        data["name"] = data.pop("legacy_name")
        return doc

    @pipeline.add_step
    def v2_to_v3(doc: dict) -> dict:
        nested = doc["data"].pop("nested")
        doc["data"]["retry"] = {
            "enabled": nested["enabled"],
            "max_attempts": nested["retry_count"],
        }
        return doc

    return pipeline


def _write_version_file(directory: Path, filename: str, content: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / filename
    path.write_text(content, encoding="utf-8")
    return path


def test_data_version_pipeline_plan_covers_full_linear_chain():
    pipeline = build_data_version_pipeline()
    steps = pipeline.plan("v1.11")
    assert [(s.from_version, s.to_version) for s in steps] == [
        ("v1.11", "v2.0"),
        ("v2.0", "v2.1"),
        ("v2.1", "v2.2"),
        ("v2.2", "v2.3"),
        ("v2.3", "v2.4"),
        ("v2.4", "v2.5"),
    ]
    assert pipeline.plan(LATEST_DATA_VERSION) == []
    assert FACADE_LATEST_DATA_VERSION == LATEST_DATA_VERSION
    assert KNOWN_DATA_VERSIONS[-1] == "v2.5"


def test_version_pipeline_rejects_duplicate_backward_and_gap_edges():
    pipeline = VersionPipeline(target="v3", known_versions=("v1", "v2", "v3"))
    pipeline.register("v1", "v2", name="step_1_2")

    with pytest.raises(MigrationError, match="已登记出边"):
        pipeline.register("v1", "v3", name="dup_edge")

    with pytest.raises(MigrationError, match="必须向前推进"):
        pipeline.register("v2", "v1", name="backward_edge")

    with pytest.raises(MigrationError, match="缺少从 'v2' 到 'v3'"):
        pipeline.plan("v1")


def test_version_pipeline_refuses_future_version():
    pipeline = VersionPipeline(target="v2", known_versions=("v1", "v2", "v3"))
    pipeline.register("v1", "v2", name="step_1_2")

    with pytest.raises(UnsupportedFutureVersionError) as exc_info:
        pipeline.plan("v3")
    assert exc_info.value.current == "v3"
    assert exc_info.value.target == "v2"


@pytest.mark.asyncio
async def test_run_checkpoints_stops_at_last_successful_version_on_failure(tmp_path):
    db_path = tmp_path / "data.db"
    _init_version_db(db_path, "v1.11")
    visited: list[str] = []

    def fail_history(_ctx):
        visited.append("clear_legacy_history")
        raise RuntimeError("disk busy")

    pipeline = build_data_version_pipeline(clear_legacy_history=fail_history)
    with pytest.raises(RuntimeError, match="disk busy"):
        await pipeline.run_checkpoints(current="v1.11", database_path=db_path)

    assert visited == ["clear_legacy_history"]
    assert _read_version_db(db_path) == "v2.0"

    final = await pipeline.run_checkpoints(
        current=_read_version_db(db_path),
        database_path=db_path,
        action_overrides={"clear_legacy_history": lambda _ctx: visited.append("ok")},
    )
    assert final == "v2.5"
    assert _read_version_db(db_path) == "v2.5"
    assert visited == ["clear_legacy_history", "ok"]


@pytest.mark.parametrize("fixture_name", ["v1_demo.json", "v2_demo.json"])
def test_document_pipeline_matches_golden_snapshots_without_mutating_input(
    fixture_name: str,
):
    pipeline = _build_demo_document_pipeline()
    raw = json.loads((FIXTURES_DIR / fixture_name).read_text(encoding="utf-8"))
    original = copy.deepcopy(raw)
    expected = json.loads(
        (FIXTURES_DIR / "expected_v3_demo.json").read_text(encoding="utf-8")
    )

    migrated = pipeline.migrate(raw)

    assert migrated == expected
    assert raw == original


def test_document_pipeline_preserves_zero_and_refuses_future_or_invalid_version():
    pipeline = _build_demo_document_pipeline()
    assert pipeline.target == 3
    assert DocumentPipeline().target == 1
    assert get_data_spec("setting").current_version == 1

    with pytest.raises(UnsupportedFutureVersionError):
        pipeline.migrate({"schema_version": 4, "data": {}})

    with pytest.raises(MigrationError, match="必须为整数"):
        pipeline.migrate({"schema_version": True, "data": {}})

    with pytest.raises(MigrationError, match="必须为整数"):
        pipeline.migrate({"schema_version": "2", "data": {}})


def test_migrate_file_is_atomic_skips_current_version_and_preserves_on_failure(
    tmp_path: Path,
):
    pipeline = _build_demo_document_pipeline()
    cfg = tmp_path / "demo.json"
    backup_dir = tmp_path / "backup"
    raw_v1 = (FIXTURES_DIR / "v1_demo.json").read_text(encoding="utf-8")
    cfg.write_text(raw_v1, encoding="utf-8")

    assert pipeline.migrate_file(cfg, backup_dir=backup_dir) is True
    assert (backup_dir / "demo.json").read_text(encoding="utf-8") == raw_v1
    expected = json.loads(
        (FIXTURES_DIR / "expected_v3_demo.json").read_text(encoding="utf-8")
    )
    assert json.loads(cfg.read_text(encoding="utf-8")) == expected

    before_bytes = cfg.read_bytes()
    before_mtime = cfg.stat().st_mtime_ns
    assert pipeline.migrate_file(cfg, backup_dir=backup_dir) is False
    assert cfg.read_bytes() == before_bytes
    assert cfg.stat().st_mtime_ns == before_mtime

    future = json.dumps({"schema_version": 9, "data": {"keep": 1}})
    cfg.write_text(future, encoding="utf-8")
    with pytest.raises(UnsupportedFutureVersionError):
        pipeline.migrate_file(cfg, backup_dir=backup_dir)
    assert cfg.read_text(encoding="utf-8") == future
    assert not list(tmp_path.glob(".*.tmp"))
    assert pipeline.migrate_file(tmp_path / "missing.json") is False


def test_data_registry_covers_all_legacy_config_files_and_core_stores():
    expected_paths = [f"config/{yaml_name}" for _, yaml_name, _ in CONFIG_FILES] + [
        "config/plugin_registry.yaml",
        "config/plugin_catalog.yaml",
        "config/plugin_tools.yaml",
        "config/games.yaml",
        "config/plugins",
        "data",
        "data/data.db",
        "data/history.db",
        "history",
    ]
    assert DATA_DIRECTORIES == ("config", "data", "history")
    assert unregistered_paths(expected_paths) == []
    assert len({spec.key for spec in DATA_REGISTRY}) == len(DATA_REGISTRY)
    assert get_data_spec("setting").category == "host_single"
    assert "config/plugin_catalog.yaml" not in backup_paths()
    assert "config/plugins" not in backup_paths(include_private=False)


def test_real_versions_dir_forms_valid_single_chain():
    chain = discover_versions()
    assert chain[0].revision == 1
    assert chain[0].down_revision is None
    assert chain[0].name == "0001_baseline"


def test_discover_versions_rejects_downgrade_forbidden_imports_and_forks(
    tmp_path: Path,
):
    bad_name = tmp_path / "bad"
    _write_version_file(
        bad_name,
        "v1.py",
        "REVISION = 1\nDOWN_REVISION = None\ndef upgrade(ctx): pass\n",
    )
    with pytest.raises(MigrationError, match="命名不合规"):
        discover_versions(bad_name)

    with_downgrade = tmp_path / "down"
    _write_version_file(
        with_downgrade,
        "0001_init.py",
        "REVISION = 1\nDOWN_REVISION = None\ndef upgrade(ctx): pass\ndef downgrade(ctx): pass\n",
    )
    with pytest.raises(MigrationError, match="禁止定义 downgrade"):
        discover_versions(with_downgrade)

    bad_import = tmp_path / "imp"
    _write_version_file(
        bad_import,
        "0001_init.py",
        "import shutil\nREVISION = 1\nDOWN_REVISION = None\ndef upgrade(ctx): pass\n",
    )
    with pytest.raises(MigrationError, match="禁止导入 shutil"):
        discover_versions(bad_import)

    forked = tmp_path / "fork"
    _write_version_file(
        forked,
        "0001_init.py",
        "REVISION = 1\nDOWN_REVISION = None\ndef upgrade(ctx): pass\n",
    )
    _write_version_file(
        forked,
        "0002_second.py",
        "REVISION = 2\nDOWN_REVISION = 1\ndef upgrade(ctx): pass\n",
    )
    _write_version_file(
        forked,
        "0003_fork.py",
        "REVISION = 3\nDOWN_REVISION = 1\ndef upgrade(ctx): pass\n",
    )
    with pytest.raises(MigrationError, match="断链或分叉"):
        discover_versions(forked)

    mismatch = tmp_path / "mismatch"
    _write_version_file(
        mismatch,
        "0001_init.py",
        "REVISION = 2\nDOWN_REVISION = None\ndef upgrade(ctx): pass\n",
    )
    with pytest.raises(MigrationError, match="不一致"):
        discover_versions(mismatch)


def test_migration_context_sandbox_and_cross_format_transactions(tmp_path: Path):
    ctx = MigrationContext(
        tmp_path,
        yaml_loader=json.loads,
        yaml_dumper=lambda d: json.dumps(d, ensure_ascii=False, sort_keys=True),
    )

    for bad in ("../escape.yaml", "/etc/passwd", "logs/app.log", "config\\a.yaml"):
        with pytest.raises(MigrationError):
            ctx.resolve_path(bad)

    assert ctx.read_doc("setting") is None
    assert ctx.write_doc("setting", {"timeout": 10}) is True
    assert ctx.write_doc("setting", {"timeout": 10}) is False
    assert ctx.read_doc("setting") == {"timeout": 10}

    with ctx.sqlite("history_database") as conn:
        conn.execute("CREATE TABLE t (v INTEGER)")
        conn.execute("INSERT INTO t (v) VALUES (1)")
    with pytest.raises(RuntimeError, match="boom"):
        with ctx.sqlite("history_database") as conn:
            conn.execute("INSERT INTO t (v) VALUES (2)")
            raise RuntimeError("boom")
    with ctx.sqlite("history_database") as conn:
        assert conn.execute("SELECT v FROM t").fetchall() == [(1,)]

    src = tmp_path / "history" / "old.txt"
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_text("ok", encoding="utf-8")
    assert ctx.move_path("history/old.txt", "history/new/moved.txt") is True
    assert not src.exists()
    assert (tmp_path / "history" / "new" / "moved.txt").read_text(
        encoding="utf-8"
    ) == "ok"


def test_run_migrations_covers_fresh_legacy_hot_update_and_future_guard(tmp_path: Path):
    versions_dir = tmp_path / "versions"
    _write_version_file(
        versions_dir,
        "0001_baseline.py",
        "REVISION = 1\nDOWN_REVISION = None\nFROM_RELEASE = 'v5.10.0-beta.5'\ndef upgrade(ctx): pass\n",
    )
    _write_version_file(
        versions_dir,
        "0002_rename_timeout.py",
        (
            "REVISION = 2\n"
            "DOWN_REVISION = 1\n"
            "def upgrade(ctx):\n"
            "    doc = ctx.read_doc('setting') or {}\n"
            "    if 'timeout' in doc:\n"
            "        doc['retry'] = {'timeout_sec': doc.pop('timeout')}\n"
            "        ctx.write_doc('setting', doc)\n"
        ),
    )
    _write_version_file(
        versions_dir,
        "0003_copy_to_sqlite.py",
        (
            "REVISION = 3\n"
            "DOWN_REVISION = 2\n"
            "def upgrade(ctx):\n"
            "    doc = ctx.read_doc('setting') or {}\n"
            "    with ctx.sqlite('history_database') as conn:\n"
            "        conn.execute('CREATE TABLE IF NOT EXISTS migrated_meta (timeout_sec INTEGER)')\n"
            "        conn.execute('INSERT INTO migrated_meta VALUES (?)', (doc.get('retry', {}).get('timeout_sec', 0),))\n"
        ),
    )
    chain = discover_versions(versions_dir)
    yaml_loader = json.loads
    yaml_dumper = lambda d: json.dumps(d, ensure_ascii=False, sort_keys=True)

    # 1. 全新安装：直接置为 latest，0 步跳过。
    fresh_root = tmp_path / "fresh"
    fresh_store = SQLiteRevisionStore(fresh_root / "data" / "data.db")
    assert run_migrations(data_root=fresh_root, store=fresh_store, versions=chain) == 3
    assert fresh_store.read() == 3

    # 2. 旧版 <= v2.5 用户：先执行 legacy，再依次跑 0002 → 0003（跨 YAML → SQLite）。
    legacy_root = tmp_path / "legacy_user"
    legacy_db = legacy_root / "data" / "data.db"
    legacy_db.parent.mkdir(parents=True)
    _init_version_db(legacy_db, "v2.5")
    (legacy_root / "config").mkdir(parents=True)
    (legacy_root / "config" / "setting.yaml").write_text(
        json.dumps({"timeout": 42}), encoding="utf-8"
    )
    events: list[str] = []
    legacy_store = SQLiteRevisionStore(legacy_db)
    final = run_migrations(
        data_root=legacy_root,
        store=legacy_store,
        versions=chain,
        has_legacy_data=True,
        run_legacy=lambda: events.append("legacy"),
        backup_fn=lambda src, dst: events.append(f"backup:{src}->{dst}"),
        yaml_loader=yaml_loader,
        yaml_dumper=yaml_dumper,
    )
    assert final == 3
    assert events == ["legacy", "backup:1->3"]
    assert _read_version_db(legacy_db) == "v2.5"
    assert json.loads((legacy_root / "config" / "setting.yaml").read_text("utf-8")) == {
        "retry": {"timeout_sec": 42}
    }
    with closing(sqlite3.connect(legacy_root / "data" / "history.db")) as conn:
        assert conn.execute("SELECT timeout_sec FROM migrated_meta").fetchall() == [
            (42,)
        ]

    # 3. 热更中间态用户（已在 rev=2）升到 rev=3：只跑 0003，不重跑 0002。
    hot_root = tmp_path / "hot_user"
    hot_store = SQLiteRevisionStore(hot_root / "data" / "data.db")
    hot_store.write(2)
    (hot_root / "config").mkdir(parents=True)
    (hot_root / "config" / "setting.yaml").write_text(
        json.dumps({"retry": {"timeout_sec": 9}}), encoding="utf-8"
    )
    assert (
        run_migrations(
            data_root=hot_root,
            store=hot_store,
            versions=chain,
            yaml_loader=yaml_loader,
            yaml_dumper=yaml_dumper,
        )
        == 3
    )
    with closing(sqlite3.connect(hot_root / "data" / "history.db")) as conn:
        assert conn.execute("SELECT timeout_sec FROM migrated_meta").fetchall() == [
            (9,)
        ]

    # 4. 未来版本拒启。
    future_store = SQLiteRevisionStore(tmp_path / "future" / "data.db")
    future_store.write(99)
    with pytest.raises(UnsupportedFutureVersionError):
        run_migrations(
            data_root=tmp_path / "future", store=future_store, versions=chain
        )


def test_check_migrations_guard_rules(tmp_path: Path):
    cm = _load_check_migrations()

    assert (
        cm.check_migration_diff(
            [("A", "app/migrations/versions/0001_baseline.py")],
            repo_root=tmp_path,
            has_data_migration_label=False,
        )
        == []
    )

    probs_mod = cm.check_migration_diff(
        [("M", "app/migrations/versions/0001_baseline.py")],
        repo_root=tmp_path,
    )
    assert any("禁止修改或删除" in p for p in probs_mod)

    probs_add = cm.check_migration_diff(
        [("A", "app/migrations/versions/0002_rename.py")],
        repo_root=tmp_path,
        has_data_migration_label=False,
    )
    assert any("data-migration" in p for p in probs_add)
    assert any("0001.frozen.json" in p for p in probs_add)

    fixture = tmp_path / "tests/core/fixtures/migrations/versions/0001.frozen.json"
    fixture.parent.mkdir(parents=True)
    fixture.write_text("{}", encoding="utf-8")
    assert (
        cm.check_migration_diff(
            [("A", "app/migrations/versions/0002_rename.py")],
            repo_root=tmp_path,
            has_data_migration_label=True,
        )
        == []
    )


def test_migration_engine_stays_free_of_host_model_and_plugin_imports():
    """架构红线：迁移引擎内核不得导入业务模型、插件或运行时单例。"""
    forbidden_prefixes = ("app.models", "app.plugin", "app.config", "app.core")
    for rel in ("pipeline.py", "registry.py", "context.py", "runner.py", "__init__.py"):
        tree = ast.parse((MIGRATIONS_DIR / rel).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                assert not node.module.startswith(forbidden_prefixes), (
                    f"{rel} 禁止导入宿主模块: {node.module}"
                )
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(forbidden_prefixes), (
                        f"{rel} 禁止导入宿主模块: {alias.name}"
                    )
