import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import zipfile
from contextlib import closing
from pathlib import Path

import pytest

from app.core.operation_backup import publish_backup
from app.core.operation_restore import ROOTS, managed_startup, restore_before_config

ID = "01K9T1B000A1B2C3D4E5F6G7H8"


@pytest.fixture
def operation(tmp_path, monkeypatch):
    root = tmp_path / "user"
    app = tmp_path / "program"
    manifest = app / "runtime-state/operations/active.json"
    manifest.parent.mkdir(parents=True)
    for name in ROOTS:
        (root / name).mkdir(parents=True)
    monkeypatch.setenv("AUTO_MAS_APP_ROOT", str(app))
    monkeypatch.setenv("AUTO_MAS_OPERATION_ID", ID)
    monkeypatch.setenv("AUTO_MAS_RESTORE_MANIFEST", str(manifest))
    return root, manifest


def publish(root, manifest):
    result = publish_backup(root, ID)
    backup = result["backup"] | {"verifiedAtStop": "reused"}
    manifest.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "handoffProtocol": 1,
                "writer": "electron",
                "operationId": ID,
                "kind": "online_plugin_batch",
                "stage": "rolling_back",
                "backup": backup,
            }
        )
    )
    return result


def test_managed_start_skips_legacy_upgrade_backup(operation, monkeypatch):
    root, manifest = operation
    assert not managed_startup(root)
    publish(root, manifest)
    record = json.loads(manifest.read_text())
    record["status"] = "in_progress"
    manifest.write_text(json.dumps(record))
    monkeypatch.delenv("AUTO_MAS_OPERATION_ID")
    assert managed_startup(root)
    record["status"] = "cancelled"
    manifest.write_text(json.dumps(record))
    assert not managed_startup(root)


@pytest.mark.asyncio
async def test_managed_environment_keeps_previous_and_pending(operation, monkeypatch):
    root, _ = operation
    from app.core import Config
    from app.plugin.uv import environment, ops

    monkeypatch.setattr(Config, "plugins_path", root / "plugins")
    base = Config.plugins_path / "pypi"
    for suffix in (".pending", ".previous"):
        sibling = base / ("site-packages" + suffix)
        sibling.mkdir(parents=True)
        (sibling / "old").touch()
    assert not await environment.apply_pending()
    await ops.prepare_environment()
    environment.finish_installation()
    assert not (ops.site_dir(activate=False) / "old").exists()
    assert all(
        (base / f"site-packages{s}" / "old").exists() for s in (".pending", ".previous")
    )


def test_restore_committed_wal_pending_files_and_attachments(operation):
    root, manifest = operation
    (root / "history/empty").mkdir()
    (root / "history/attachment").write_text("previous")
    db_path = root / "data/history.db"
    with closing(sqlite3.connect(db_path)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE pending_files(name)")
        db.execute("INSERT INTO pending_files VALUES ('attachment')")
        db.commit()
        result = publish(root, manifest)
        assert db_path.with_suffix(".db-wal").stat().st_size > 0
    (root / "history/attachment").unlink()
    db_path.write_bytes(b"partial migration")
    (root / "config/partial").touch()
    restore_before_config(root)
    assert (root / "history/empty").is_dir()
    assert (root / "history/attachment").read_text() == "previous"
    assert not (root / "config/partial").exists()
    with closing(sqlite3.connect(db_path)) as restored:
        assert restored.execute("SELECT * FROM pending_files").fetchall() == [
            ("attachment",)
        ]
    assert result["backup"]["executor"] == "python_online"


@pytest.mark.parametrize(
    "damage", ["truncated", "wrong_sha", "traversal", "case", "repeat", "symlink"]
)
def test_invalid_archive_leaves_all_live_roots(operation, damage):
    root, manifest = operation
    publish(root, manifest)
    record = json.loads(manifest.read_text())
    archive = root / record["backup"]["archivePath"]
    if damage == "truncated":
        archive.write_bytes(archive.read_bytes()[:-15])
    elif damage != "wrong_sha":
        with zipfile.ZipFile(archive, "a") as writer:
            if damage == "symlink":
                link = zipfile.ZipInfo("config/link")
                link.external_attr = 0o120777 << 16
                writer.writestr(link, "../../outside")
            elif damage == "traversal":
                writer.writestr("config/../../outside", "unsafe")
            else:
                writer.writestr("config/entry", "first")
                writer.writestr(
                    "config/ENTRY" if damage == "case" else "config/entry", "second"
                )
    record["backup"]["archiveSha256"] = "sha256:" + (
        "0" * 64
        if damage == "wrong_sha"
        else hashlib.sha256(archive.read_bytes()).hexdigest()
    )
    manifest.write_text(json.dumps(record))
    for name in ROOTS:
        (root / name / "live").touch()
    with pytest.raises((ValueError, zipfile.BadZipFile)):
        restore_before_config(root)
    assert all((root / name / "live").exists() for name in ROOTS)


def test_retry_after_second_directory_rename_fails(operation, monkeypatch):
    root, manifest = operation
    for name in ROOTS:
        (root / name / "value").write_text("old")
    publish(root, manifest)
    for name in ROOTS:
        (root / name / "value").write_text("partial migration")
    original = Path.rename

    def fail_second(path, target):
        if target == root / "data":
            raise PermissionError("injected")
        return original(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", fail_second)
        with pytest.raises(PermissionError, match="injected"):
            restore_before_config(root)
    assert [(root / n / "value").read_text() for n in ROOTS] == [
        "partial migration"
    ] * 3
    restore_before_config(root)
    assert [(root / n / "value").read_text() for n in ROOTS] == ["old"] * 3


@pytest.mark.parametrize("bad", [False, True])
def test_real_main_restores_before_first_config_import(operation, bad):
    root, manifest = operation
    (root / "config/setting.yaml").write_text("old")
    publish(root, manifest)
    (root / "config/setting.yaml").write_text("broken")
    if bad:
        archive = root / json.loads(manifest.read_text())["backup"]["archivePath"]
        archive.write_bytes(b"damaged")
    code = """
import os, sys
from pathlib import Path
class ObserveConfig:
    def find_spec(self, fullname, path, target=None):
        if fullname == "app.core.config":
            Path("config-observed").write_text(Path("config/setting.yaml").read_text())
            raise SystemExit(42)
sys.meta_path.insert(0, ObserveConfig())
import main
main.main()
"""
    env = os.environ | {
        "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
        "AUTO_MAS_SUPERVISED": "1",
    }
    proc = subprocess.run(
        [sys.executable, "-c", code], cwd=root, env=env, capture_output=True, timeout=30
    )
    if bad:
        assert proc.returncode != 0
        assert b"SHA-256 mismatch" in proc.stderr
        assert not (root / "config-observed").exists()
    else:
        assert proc.returncode == 42, proc.stderr
        assert (root / "config-observed").read_text() == "old"
