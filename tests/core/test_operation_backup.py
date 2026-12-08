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
        assert db_path.with_suffix(".db-wal").stat().st_size > 0
        result = publish(root, manifest)
        assert db_path.with_suffix(".db-wal").stat().st_size == 0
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


def test_restore_accepts_an_absolute_alias_of_the_active_manifest(
    operation, monkeypatch
):
    root, manifest = operation
    setting = root / "config/setting.yaml"
    setting.write_text("before")
    publish(root, manifest)
    # A hard link exercises the same file-identity check as a Windows 8.3 alias.
    alias = manifest.with_name("alias.json")
    os.link(manifest, alias)
    monkeypatch.setenv("AUTO_MAS_RESTORE_MANIFEST", str(alias))

    setting.write_text("after")
    restore_before_config(root)

    assert setting.read_text() == "before"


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


def _write_fake_plugin_dist(
    site_dir: Path, pkg_name: str, plugin_id: str, version: str
) -> None:
    pkg_dir = site_dir / pkg_name
    pkg_dir.mkdir(parents=True, exist_ok=True)
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    info = site_dir / f"automas_{pkg_name}-{version}.dist-info"
    info.mkdir(parents=True, exist_ok=True)
    (info / "METADATA").write_text(
        "Metadata-Version: 2.1\n"
        f"Name: automas-{pkg_name}\n"
        f"Version: {version}\n"
        f"Keywords: auto-mas-plugin,auto-mas-id:{plugin_id}\n"
        "Requires-Python: >=3.12\n"
        "Requires-Dist: auto-mas-core>=0.1.0\n\n"
        '<!-- auto-mas:i18n {"display_name_i18n":{"zh-CN":"Demo"},"description_i18n":{"zh-CN":"Desc"},"tags_i18n":{"zh-CN":["T"]}} -->\n',
        encoding="utf-8",
    )
    (info / "top_level.txt").write_text(f"{pkg_name}\n", encoding="utf-8")
    (info / "RECORD").write_text(f"{pkg_name}/__init__.py,,\n", encoding="utf-8")


@pytest.mark.asyncio
async def test_managed_venv_discovery_ignores_legacy_site_after_archive(
    tmp_path, monkeypatch
):
    import site as site_mod

    from app.core.config import Config
    from app.models.config import PluginRecord
    from app.models.config.plugin import PluginRegistryCollection
    from app.plugin.runtime import discover
    from app.plugin.uv.environment import active_plugin_discovery_mode

    app_root = tmp_path / "app"
    venv_dir = app_root / "runtime" / "environment" / "venv"
    managed_site = venv_dir / "site-packages"
    legacy_site = tmp_path / "data" / "plugins" / "pypi" / "site-packages"
    _write_fake_plugin_dist(legacy_site, "demo_swap", "demo_swap", "1.0.0")
    _write_fake_plugin_dist(managed_site, "demo_swap", "demo_swap", "2.0.0")

    env_state = app_root / "runtime-state" / "environment.json"
    env_state.parent.mkdir(parents=True, exist_ok=True)
    env_state.write_text(json.dumps({"status": "ready_to_start"}), encoding="utf-8")

    monkeypatch.delenv("AUTO_MAS_OPERATION_ID", raising=False)
    monkeypatch.delenv("AUTO_MAS_APP_ROOT", raising=False)
    monkeypatch.setattr(sys, "prefix", str(venv_dir))
    monkeypatch.setattr(site_mod, "getsitepackages", lambda: [str(managed_site)])
    monkeypatch.setattr(discover, "_source_projects", lambda: [])

    registry = PluginRegistryCollection.build([PluginRecord])
    await registry.activate()
    seeded_uid = registry.add(
        PluginRecord,
        payload={
            "info": {
                "plugin_name": "demo_swap",
                "package_name": "automas-demo_swap",
                "import_name": "demo_swap",
                "version": "1.0.0",
                "source": "installed",
                "enabled": True,
            }
        },
    )
    await registry.commit()
    monkeypatch.setattr(Config, "plugin_registry", registry)

    # A normal restart needs only Runtime's current environment and state.
    assert active_plugin_discovery_mode() == "managed_venv"
    await discover.refresh(installed_path=legacy_site)

    rec = registry.by_name("demo_swap")
    assert rec is not None
    assert rec.uid == seeded_uid
    assert rec.info.enabled is True
    assert rec.info.version == "2.0.0"


@pytest.mark.asyncio
async def test_first_migration_rollback_keeps_legacy_site_discovery(
    tmp_path, monkeypatch
):
    import site as site_mod

    from app.core.config import Config
    from app.models.config import PluginRecord
    from app.models.config.plugin import PluginRegistryCollection
    from app.plugin.runtime import discover
    from app.plugin.uv.environment import active_plugin_discovery_mode

    app_root = tmp_path / "app"
    venv_dir = app_root / ".venv"
    managed_site = venv_dir / "site-packages"
    managed_site.mkdir(parents=True, exist_ok=True)
    legacy_site = tmp_path / "data" / "plugins" / "pypi" / "site-packages"
    _write_fake_plugin_dist(legacy_site, "demo_legacy", "demo_legacy", "1.0.0")

    env_state = app_root / "runtime-state" / "environment.json"
    env_state.parent.mkdir(parents=True, exist_ok=True)
    env_state.write_text(json.dumps({"status": "ready_to_start"}), encoding="utf-8")

    # 首次迁移失败回退：恢复启动仍带 AUTO_MAS_OPERATION_ID 与 AUTO_MAS_RESTORE_MANIFEST
    monkeypatch.setenv("AUTO_MAS_OPERATION_ID", "01K9T1B000A1B2C3D4E5F6G7H8")
    monkeypatch.setenv("AUTO_MAS_APP_ROOT", str(app_root))
    monkeypatch.setenv(
        "AUTO_MAS_RESTORE_MANIFEST",
        str(app_root / "runtime-state" / "operations" / "active.json"),
    )
    monkeypatch.setattr(sys, "prefix", str(venv_dir))
    monkeypatch.setattr(site_mod, "getsitepackages", lambda: [str(managed_site)])
    monkeypatch.setattr(discover, "_source_projects", lambda: [])

    registry = PluginRegistryCollection.build([PluginRecord])
    await registry.activate()
    seeded_uid = registry.add(
        PluginRecord,
        payload={
            "info": {
                "plugin_name": "demo_legacy",
                "package_name": "automas-demo_legacy",
                "import_name": "demo_legacy",
                "version": "1.0.0",
                "source": "installed",
                "enabled": True,
            }
        },
    )
    await registry.commit()
    monkeypatch.setattr(Config, "plugin_registry", registry)

    assert active_plugin_discovery_mode() == "legacy_site"
    await discover.refresh(installed_path=legacy_site)
    rec = registry.by_name("demo_legacy")
    assert rec is not None
    assert rec.uid == seeded_uid
    assert rec.info.enabled is True
    assert rec.info.version == "1.0.0"


@pytest.mark.parametrize(
    ("operation", "restoring", "managed_prefix", "env_status", "record", "mode"),
    [
        pytest.param(False, False, True, None, None, "legacy_site", id="legacy"),
        pytest.param(
            True,
            False,
            True,
            "ready_to_start",
            None,
            "managed_venv",
            id="first-verification",
        ),
        pytest.param(
            True,
            True,
            True,
            None,
            "rolled_back",
            "legacy_site",
            id="first-rollback",
        ),
        pytest.param(
            False,
            False,
            True,
            "ready_to_start",
            "ready",
            "managed_venv",
            id="archived-restart",
        ),
        pytest.param(
            True,
            False,
            True,
            "ready_to_start",
            "ready",
            "managed_venv",
            id="second-verification",
        ),
        pytest.param(
            True,
            True,
            True,
            "ready_to_start",
            "ready",
            "managed_venv",
            id="second-rollback",
        ),
        pytest.param(
            False,
            False,
            False,
            "ready_to_start",
            "ready",
            "legacy_site",
            id="development",
        ),
    ],
)
def test_plugin_discovery_mode_matrix(
    tmp_path,
    monkeypatch,
    operation,
    restoring,
    managed_prefix,
    env_status,
    record,
    mode,
):
    from app.core.config import Config
    from app.plugin.uv.environment import (
        active_plugin_discovery_mode,
        in_managed_operation,
    )
    from app.plugin.uv.ops import site_dir

    app_root = tmp_path / "app"
    prefix = (
        app_root / "runtime" / "environment" / "venv"
        if managed_prefix
        else tmp_path / ".venv"
    )
    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setenv("AUTO_MAS_APP_ROOT", str(app_root))
    monkeypatch.delenv("AUTO_MAS_OPERATION_ID", raising=False)
    monkeypatch.delenv("AUTO_MAS_RESTORE_MANIFEST", raising=False)
    if operation:
        monkeypatch.setenv("AUTO_MAS_OPERATION_ID", ID)
    if restoring:
        monkeypatch.setenv(
            "AUTO_MAS_RESTORE_MANIFEST",
            str(app_root / "runtime-state" / "operations" / "active.json"),
        )
    if env_status:
        env_state = app_root / "runtime-state" / "environment.json"
        env_state.parent.mkdir(parents=True)
        env_state.write_text(json.dumps({"status": env_status}), encoding="utf-8")
    if record:
        history = app_root / "runtime-state" / "operations" / "history" / f"{ID}.json"
        history.parent.mkdir(parents=True)
        history.write_text(
            json.dumps({"stage": "completed", "status": record}), encoding="utf-8"
        )
    plugins = tmp_path / "user" / "plugins"
    monkeypatch.setattr(Config, "plugins_path", plugins)
    legacy = plugins / "pypi" / "site-packages"
    previous = legacy.with_suffix(".previous")
    previous.mkdir(parents=True)
    (previous / "marker").touch()

    assert in_managed_operation() is operation
    assert active_plugin_discovery_mode() == mode
    if mode == "managed_venv":
        assert site_dir() != legacy
    else:
        assert site_dir() == legacy
    assert (str(legacy.resolve()) in sys.path) is (mode == "legacy_site")
    legacy_recovered = mode == "legacy_site" and not operation
    assert (legacy / "marker").exists() is legacy_recovered
    assert (previous / "marker").exists() is not legacy_recovered
