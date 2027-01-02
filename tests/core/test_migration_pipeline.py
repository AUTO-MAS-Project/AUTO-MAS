"""Alembic 迁移体系、legacy 流水线与 MIGRATION-GUARD 门禁测试。"""

from __future__ import annotations

import ast
import importlib.util
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from alembic.util.exc import CommandError

from app.core.config.upgrade import (
    CONFIG_FILES,
)
from app.core.config.upgrade import (
    LATEST_DATA_VERSION as FACADE_LATEST_DATA_VERSION,
)
from app.migrations.legacy.pipeline import (
    KNOWN_DATA_VERSIONS,
    LATEST_DATA_VERSION,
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

REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS_DIR = REPO_ROOT / "app" / "migrations"
ALEMBIC_INI = MIGRATIONS_DIR / "alembic.ini"


def _load_check_migrations():
    module_path = REPO_ROOT / "scripts" / "check_migrations.py"
    spec = importlib.util.spec_from_file_location("check_migrations", module_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_migrations"] = module
    spec.loader.exec_module(module)
    return module


def _make_alembic_config(ini_path: Path, db_path: Path, data_root: Path) -> Config:
    cfg = Config(str(ini_path))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path.as_posix()}")
    cfg.attributes["data_root"] = data_root
    return cfg


def _copy_alembic_env(target_dir: Path) -> Path:
    target_dir.mkdir(parents=True, exist_ok=True)
    versions = target_dir / "versions"
    versions.mkdir(parents=True, exist_ok=True)
    for name in ("alembic.ini", "env.py", "script.py.mako"):
        (target_dir / name).write_text(
            (MIGRATIONS_DIR / name).read_text(encoding="utf-8"), encoding="utf-8"
        )
    return target_dir / "alembic.ini"


def _read_alembic_version(db_path: Path) -> str:
    with closing(sqlite3.connect(db_path)) as db:
        return db.execute("SELECT version_num FROM alembic_version").fetchone()[0]


def test_real_alembic_chain_is_valid_single_head():
    cm = _load_check_migrations()
    problems, count = cm.check_alembic_chain(ALEMBIC_INI)
    assert problems == []
    assert count >= 1

    script = ScriptDirectory.from_config(Config(str(ALEMBIC_INI)))
    assert script.get_heads() == ["0001"]
    assert script.get_bases() == ["0001"]


def test_alembic_upgrade_executes_baseline_and_refuses_unknown_future_revision(
    tmp_path: Path,
):
    data_root = tmp_path / "user_data"
    db_path = data_root / "data" / "data.db"
    db_path.parent.mkdir(parents=True)

    # 模拟 <= v2.5 已存在 legacy version 表，互不干扰。
    with closing(sqlite3.connect(db_path)) as db:
        db.execute("CREATE TABLE version (v TEXT NOT NULL)")
        db.execute("INSERT INTO version (v) VALUES ('v2.5')")
        db.commit()

    cfg = _make_alembic_config(ALEMBIC_INI, db_path, data_root)
    command.upgrade(cfg, "head")
    assert _read_alembic_version(db_path) == "0001"
    with closing(sqlite3.connect(db_path)) as db:
        assert db.execute("SELECT v FROM version").fetchone()[0] == "v2.5"

    # 重复执行幂等跳过。
    command.upgrade(cfg, "head")
    assert _read_alembic_version(db_path) == "0001"

    # 未来未知版本：Alembic 原生报错拒启且保留原件。
    with closing(sqlite3.connect(db_path)) as db:
        db.execute("UPDATE alembic_version SET version_num = '9999'")
        db.commit()
    with pytest.raises(CommandError):
        command.upgrade(cfg, "head")
    assert _read_alembic_version(db_path) == "9999"


def test_alembic_supports_cross_format_yaml_and_sqlite_upgrade(tmp_path: Path):
    ini_path = _copy_alembic_env(tmp_path / "mig")
    versions = tmp_path / "mig" / "versions"
    (versions / "0001_baseline.py").write_text(
        (MIGRATIONS_DIR / "versions" / "0001_baseline.py").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (versions / "0002_rename_and_record.py").write_text(
        (
            "import json\n"
            "from pathlib import Path\n"
            "from alembic import context, op\n"
            "revision = '0002'\n"
            "down_revision = '0001'\n"
            "branch_labels = None\n"
            "depends_on = None\n"
            "def upgrade() -> None:\n"
            "    root = Path(context.config.attributes['data_root'])\n"
            "    cfg_file = root / 'config' / 'setting.yaml'\n"
            "    doc = json.loads(cfg_file.read_text(encoding='utf-8'))\n"
            "    timeout = doc.pop('timeout')\n"
            "    doc['retry'] = {'timeout_sec': timeout}\n"
            "    cfg_file.write_text(json.dumps(doc), encoding='utf-8')\n"
            "    op.execute('CREATE TABLE IF NOT EXISTS migrated_meta (timeout_sec INTEGER)')\n"
            "    op.execute(f'INSERT INTO migrated_meta VALUES ({int(timeout)})')\n"
            "def downgrade() -> None:\n"
            "    raise NotImplementedError('只向前不回退')\n"
        ),
        encoding="utf-8",
    )

    data_root = tmp_path / "data_root"
    db_path = data_root / "data" / "data.db"
    (data_root / "config").mkdir(parents=True)
    db_path.parent.mkdir(parents=True)
    (data_root / "config" / "setting.yaml").write_text(
        json.dumps({"timeout": 42}), encoding="utf-8"
    )

    cfg = _make_alembic_config(ini_path, db_path, data_root)
    command.upgrade(cfg, "head")
    assert _read_alembic_version(db_path) == "0002"
    assert json.loads((data_root / "config" / "setting.yaml").read_text("utf-8")) == {
        "retry": {"timeout_sec": 42}
    }
    with closing(sqlite3.connect(db_path)) as db:
        assert db.execute("SELECT timeout_sec FROM migrated_meta").fetchall() == [(42,)]


def test_check_migrations_rejects_fork_downgrade_forbidden_import_and_unlabeled_add(
    tmp_path: Path,
):
    cm = _load_check_migrations()

    # 多头分叉 + 真实 downgrade + 禁导入。
    ini_path = _copy_alembic_env(tmp_path / "bad_mig")
    versions = tmp_path / "bad_mig" / "versions"
    (versions / "0001_baseline.py").write_text(
        "revision = '0001'\ndown_revision = None\ndef upgrade(): pass\ndef downgrade(): pass\n",
        encoding="utf-8",
    )
    (versions / "0002_a.py").write_text(
        "import app.models.config\nrevision = '0002'\ndown_revision = '0001'\ndef upgrade(): pass\ndef downgrade(): raise NotImplementedError\n",
        encoding="utf-8",
    )
    (versions / "0003_b.py").write_text(
        "revision = '0003'\ndown_revision = '0001'\ndef upgrade(): pass\ndef downgrade(): raise NotImplementedError\n",
        encoding="utf-8",
    )
    problems, _ = cm.check_alembic_chain(ini_path)
    assert any("只有一个 head" in p for p in problems)
    assert any("downgrade() 仅允许" in p for p in problems)
    assert any("禁止导入宿主模块 app.models.config" in p for p in problems)

    # 差分红线。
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
    # 在途未发版脚本（check_frozen=False）允许在 dev 上调整合并。
    assert (
        cm.check_migration_diff(
            [("M", "app/migrations/versions/0002_rename.py")],
            repo_root=tmp_path,
            check_frozen=False,
        )
        == []
    )
    probs_add = cm.check_migration_diff(
        [("A", "app/migrations/versions/0002_rename.py")],
        repo_root=tmp_path,
        has_data_migration_label=False,
    )
    assert any("data-migration" in p for p in probs_add)
    assert any("0001.frozen.json" in p for p in probs_add)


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


def test_legacy_data_version_pipeline_remains_intact():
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
    assert FACADE_LATEST_DATA_VERSION == LATEST_DATA_VERSION
    assert KNOWN_DATA_VERSIONS[-1] == "v2.5"

    small = VersionPipeline(target="v2", known_versions=("v1", "v2", "v3"))
    small.register("v1", "v2", name="step")
    with pytest.raises(UnsupportedFutureVersionError):
        small.plan("v3")
    with pytest.raises(MigrationError, match="已登记出边"):
        small.register("v1", "v3", name="dup")


def test_registry_stays_pure_stdlib():
    forbidden_prefixes = ("app.models", "app.plugin", "app.config", "app.core")
    tree = ast.parse((MIGRATIONS_DIR / "registry.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            assert not node.module.startswith(forbidden_prefixes)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(forbidden_prefixes)
