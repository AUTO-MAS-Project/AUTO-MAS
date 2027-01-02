"""声明式版本迁移流水线、数据清单与架构护栏回归测试。"""

from __future__ import annotations

import ast
import copy
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from app.core.config.migrations.pipeline import (
    KNOWN_DATA_VERSIONS,
    LATEST_DATA_VERSION,
    DocumentPipeline,
    MigrationError,
    UnsupportedFutureVersionError,
    VersionPipeline,
    build_data_version_pipeline,
)
from app.core.config.migrations.registry import (
    DATA_REGISTRY,
    backup_paths,
    get_data_spec,
    unregistered_paths,
)
from app.core.config.upgrade import (
    CONFIG_FILES,
)
from app.core.config.upgrade import (
    LATEST_DATA_VERSION as FACADE_LATEST_DATA_VERSION,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS_DIR = REPO_ROOT / "app" / "core" / "config" / "migrations"
FIXTURES_DIR = Path(__file__).parent / "fixtures" / "migrations"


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
    # v1.11 → v2.0 已成功提交，失败的 v2.0 → v2.1 不得推进检查点。
    assert _read_version_db(db_path) == "v2.0"

    # 修复后重试从 v2.0 续跑直至 v2.5。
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

    # 首次从 v1 → v3：写入备份并原子替换。
    assert pipeline.migrate_file(cfg, backup_dir=backup_dir) is True
    assert (backup_dir / "demo.json").read_text(encoding="utf-8") == raw_v1
    expected = json.loads(
        (FIXTURES_DIR / "expected_v3_demo.json").read_text(encoding="utf-8")
    )
    assert json.loads(cfg.read_text(encoding="utf-8")) == expected

    # 已是 v3：零写入、不改字节与 mtime。
    before_bytes = cfg.read_bytes()
    before_mtime = cfg.stat().st_mtime_ns
    assert pipeline.migrate_file(cfg, backup_dir=backup_dir) is False
    assert cfg.read_bytes() == before_bytes
    assert cfg.stat().st_mtime_ns == before_mtime

    # 未来版本或失败步骤：拒绝覆盖并保留原件。
    future = json.dumps({"schema_version": 9, "data": {"keep": 1}})
    cfg.write_text(future, encoding="utf-8")
    with pytest.raises(UnsupportedFutureVersionError):
        pipeline.migrate_file(cfg, backup_dir=backup_dir)
    assert cfg.read_text(encoding="utf-8") == future
    assert not list(tmp_path.glob(".*.tmp"))

    # 不存在的文件安全跳过。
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
    ]
    assert unregistered_paths(expected_paths) == []
    assert len({spec.key for spec in DATA_REGISTRY}) == len(DATA_REGISTRY)
    assert get_data_spec("setting").category == "host_single"
    assert "config/plugin_catalog.yaml" not in backup_paths()
    assert "config/plugins" not in backup_paths(include_private=False)


def test_pipeline_and_registry_stay_free_of_host_model_and_plugin_imports():
    """架构红线：新接力引擎只允许依赖标准库与本包纯模块，防止未来重构弄坏旧迁移。"""
    forbidden_prefixes = ("app.models", "app.plugin", "app.config", "app.core")
    for rel in ("pipeline.py", "registry.py", "__init__.py"):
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
