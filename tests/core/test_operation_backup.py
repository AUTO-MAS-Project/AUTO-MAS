import hashlib
import json
import os
import random
import shutil
import sqlite3
import sys
import zipfile
from contextlib import closing, contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.operation_backup import inventory, publish_backup, source_digest
from app.core.operation_restore import (
    ROOTS,
    check_location,
    managed_startup,
    validate_entries,
)

ID = "01K9T1B000A1B2C3D4E5F6G7H8"


def test_inventory_tracks_contents_and_paths_with_missing_roots(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    file = data / "file"
    file.write_bytes(b"abc")
    original = inventory(tmp_path)
    assert original == {
        "config": None,
        "data": None,
        "data/file": "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
    }
    stamp = file.stat()
    file.write_bytes(b"xyz")
    os.utime(file, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert source_digest(inventory(tmp_path)) != source_digest(original)
    file.write_bytes(b"abc")
    file.rename(data / "renamed")
    assert source_digest(inventory(tmp_path)) != source_digest(original)


@pytest.mark.parametrize("relative", ["data", "data/assets/images"])
def test_inventory_rejects_redirected_parent_even_when_leaf_is_missing(
    tmp_path, relative
):
    target = tmp_path / "elsewhere"
    target.mkdir()
    link = tmp_path / relative
    link.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)
    with pytest.raises(ValueError, match="Redirected"):
        check_location(link / "missing")
    with pytest.raises(ValueError, match="Redirected"):
        inventory(tmp_path)


def test_inventory_combines_wide_and_nested_directories(tmp_path):
    expected: dict[str, str | None] = dict.fromkeys(ROOTS)
    # 子目录和文件各跨过一次扫描窗口，后续批次不能被截断。
    for index in range(525):
        directory = f"data/资源-{index}"
        (tmp_path / directory).mkdir(parents=True)
        expected[directory] = None
        name = f"{directory}/frame.png"
        content = str(index).encode()
        (tmp_path / name).write_bytes(content)
        expected[name] = hashlib.sha256(content).hexdigest()
    assert inventory(tmp_path) == expected


def test_inventory_hashes_only_bytes_read_across_files_and_blocks(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    files = {
        "large": b"abc" * 200_000,
        "small": b"x",
        "empty": b"",
        "exact": b"z" * 262_144,
    }
    for name, content in files.items():
        (data / name).write_bytes(content)
    actual = inventory(tmp_path)
    for name, content in files.items():
        assert actual[f"data/{name}"] == hashlib.sha256(content).hexdigest()


def test_inventory_rejects_directory_replaced_during_read(tmp_path, monkeypatch):
    from app.core import operation_backup

    directory = tmp_path / "data" / "assets"
    directory.mkdir(parents=True)
    if not directory.stat().st_ino:
        pytest.skip("File system does not expose directory identity")
    (directory / "frame.png").write_bytes(b"old")
    original = operation_backup.hexdigest

    def read(path, buffer):
        digest = original(path, buffer)
        directory.rename(tmp_path / "previous")
        directory.mkdir()
        (directory / "frame.png").write_bytes(b"new")
        return digest

    monkeypatch.setattr(operation_backup, "hexdigest", read)
    with pytest.raises(ValueError, match="changed"):
        inventory(tmp_path)


def test_backup_does_not_publish_partial_inventory(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    for index in range(100):
        (data / str(index)).touch()
    original = Path.open

    def read(path, *args, **kwargs):
        if path == data / "80":
            raise PermissionError(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", read)
    with pytest.raises(PermissionError):
        publish_backup(tmp_path, ID)
    assert not list((tmp_path / "backup").iterdir())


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


def test_written_paths_match_relative_root(operation, monkeypatch):
    from app.core.operation_backup import BackupSnapshot, batch_digest

    root, _ = operation
    path = root / "config/settings.yaml"
    path.write_bytes(b"one")
    os.utime(path, (1600000000, 1600000000))
    snapshot = BackupSnapshot()
    original = publish_backup(root, ID, snapshot=snapshot)["sourceDigest"]
    path.write_bytes(b"two")
    os.utime(path, (1600000000, 1600000000))
    monkeypatch.chdir(root)
    expected = source_digest(inventory(root))
    assert expected != original
    assert batch_digest(Path("."), snapshot, {path}) == expected
    assert (
        batch_digest(root, snapshot, {root / "data/../config/settings.yaml"})
        == expected
    )


def test_backup_checks_opened_file_identity(operation, monkeypatch):
    root, _ = operation
    path = root / "data/file"
    path.write_bytes(b"one")
    if not path.stat().st_ino:
        pytest.skip("File system does not expose file identity")
    original = Path.open

    def replace(path_to_open, mode="r", *args, **kwargs):
        if path_to_open == path and mode == "rb" and not (root / "old").exists():
            path.rename(root / "old")
            path.write_bytes(b"one")
        return original(path_to_open, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", replace)
    with pytest.raises(ValueError, match="changed"):
        publish_backup(root, ID)
    assert not list((root / "backup").iterdir())


def test_zip_writer_is_append_only(operation, monkeypatch):
    root, _ = operation
    original = zipfile.ZipFile.__init__

    def check_stream(self, file, mode="r", *args, **kwargs):
        if mode == "w":
            assert file.writable() and not file.seekable()
        original(self, file, mode, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "__init__", check_stream)
    publish_backup(root, ID)


def test_backup_reads_stable_source_once_and_hashes_final_zip(operation, monkeypatch):
    root, _ = operation
    source = root / "data/asset.png"
    source.write_bytes(b"image")
    os.utime(source, (1600000000, 1600000000))
    with closing(sqlite3.connect(root / "data/data.db")) as db:
        db.execute("CREATE TABLE example(id)")
        db.execute("INSERT INTO example VALUES (1)")
        db.commit()
    expected = source_digest(inventory(root))
    reads = []
    original = Path.open

    def observe(path, mode="r", *args, **kwargs):
        if mode == "rb" and (path == source or path.suffix == ".tmp"):
            reads.append(path)
        return original(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", observe)
    result = publish_backup(root, ID)
    assert set(result) == {"backup", "sourceDigest"}
    assert result["sourceDigest"] == expected
    archive = root / result["backup"]["archivePath"]
    assert (
        result["backup"]["archiveSha256"]
        == "sha256:" + hashlib.sha256(archive.read_bytes()).hexdigest()
    )
    # 只统计源文件和单独计算临时 ZIP 摘要的读取。testzip() 仍通过 io.open 解压校验。
    assert reads == [source]


@pytest.mark.parametrize(
    "change", ["same_tick", "add", "delete", "replace", "journal", "missing_root"]
)
def test_source_changed_during_pack(operation, monkeypatch, change):
    root, _ = operation
    directory = root / "data/assets"
    directory.mkdir()
    source = directory / "file"
    source.write_bytes(b"one")
    stamp = source.stat()
    from app.core import operation_backup

    original = operation_backup._pack_files

    def mutate(*args, **kwargs):
        result = original(*args, **kwargs)
        if change == "same_tick":
            source.write_bytes(b"two")
            os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        elif change == "add":
            (directory / "new").mkdir()
        elif change == "delete":
            source.unlink()
        elif change == "missing_root":
            (root / "config").rmdir()
        elif change == "replace":
            directory.rename(root / "old")
            directory.mkdir()
            source.write_bytes(b"one")
        else:
            (root / "data/data.db-journal").write_bytes(b"dirty")

        return result

    monkeypatch.setattr(operation_backup, "_pack_files", mutate)
    if change in {"replace", "missing_root"}:
        with pytest.raises(ValueError, match="changed"):
            publish_backup(root, ID)
    else:
        assert publish_backup(root, ID)["sourceDigest"] == ""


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


def test_online_backup_reserves_restore_space(operation, monkeypatch):
    root, _ = operation
    source = root / "data/mfw/abc/development-notes/runs/1/frame.png"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"x" * 1024**2)
    usage = shutil.disk_usage(root)
    with monkeypatch.context() as patch:
        patch.setattr(
            shutil, "disk_usage", lambda _: usage._replace(free=513 * 1024**2)
        )
        with pytest.raises(OSError, match="空间不足"):
            publish_backup(root, ID)
    assert not list((root / "backup").glob("*"))
    archive = publish_backup(root, ID)["backup"]
    with zipfile.ZipFile(root / archive["archivePath"]) as z:
        assert z.read(source.relative_to(root).as_posix()) == source.read_bytes()


def test_online_backup_skips_recompressing_assets(operation):
    root, manifest = operation
    assets = [
        "data/assets.zip",
        "data/client.APK",
        "data/frame.PnG",
        "data/replay.mp4",
    ]
    others = ["config/settings.yaml", "data/task.log", "data/unknown.bin"]
    for name in assets + others:
        (root / name).write_bytes(name.encode() * 100)
    result = publish(root, manifest)
    with zipfile.ZipFile(root / result["backup"]["archivePath"]) as archive:
        assert archive.comment == result["sourceDigest"].encode("ascii")
        for name in assets + others:
            assert archive.read(name) == (root / name).read_bytes()
            expected = zipfile.ZIP_STORED if name in assets else zipfile.ZIP_DEFLATED
            assert archive.getinfo(name).compress_type == expected


@pytest.mark.parametrize("available, workers", [(2, 1), (4, 2), (6, 3), (24, 4)])
def test_online_backup_round_trips_large_entries(
    operation, monkeypatch, available, workers
):
    from app.core import operation_backup

    # 模拟同一台机器上进程受限的情况，不能直接按整机逻辑处理器数开线程。
    monkeypatch.setattr(os, "cpu_count", lambda: 24)
    monkeypatch.setattr(
        operation_backup.psutil.Process,
        "cpu_affinity",
        lambda self: list(range(available)),
        raising=False,
    )
    assert operation_backup._worker_budget() == workers
    root, manifest = operation
    # 不可压缩数据、跨块重复数据、恰好整块和非整块结尾。
    block = random.Random(42).randbytes(256 * 1024)
    files = {
        "data/exact.bin": block * 4,
        "data/large.log": (block + block[-16384:]) * 8 + b"last",
        "data/later.json": b"{}",
    }
    for name, content in files.items():
        (root / name).write_bytes(content)
    result = publish(root, manifest)
    assert result["sourceDigest"] == source_digest(inventory(root))
    with zipfile.ZipFile(root / result["backup"]["archivePath"]) as archive:
        assert archive.testzip() is None
        for name, content in files.items():
            assert archive.getinfo(name).compress_type == zipfile.ZIP_DEFLATED
            assert archive.read(name) == content


def test_large_backup_works_with_public_zip_writer_only(operation, monkeypatch):
    from app.core import operation_backup

    root, manifest = operation
    payload = b"large file" * 120_000
    (root / "data/task.log").write_bytes(payload)
    original = zipfile.ZipFile.open

    @contextmanager
    def public_open(self, name, mode="r", *args, **kwargs):
        with original(self, name, mode, *args, **kwargs) as stream:
            # 继续使用真实的 ZIP 写入器，只暴露公开的流写入方法。
            yield SimpleNamespace(write=stream.write) if mode == "w" else stream

    with monkeypatch.context() as patch:
        patch.setattr(operation_backup, "_worker_budget", lambda: 2)
        patch.setattr(zipfile.ZipFile, "open", public_open)
        result = publish(root, manifest)
    with zipfile.ZipFile(root / result["backup"]["archivePath"]) as archive:
        assert archive.read("data/task.log") == payload


@pytest.mark.parametrize("reported, workers", [(None, 1), (4, 2)])
def test_backup_falls_back_when_affinity_unavailable(monkeypatch, reported, workers):
    from app.core import operation_backup

    def denied(self):
        raise operation_backup.psutil.AccessDenied()

    monkeypatch.setattr(os, "cpu_count", lambda: reported)
    monkeypatch.setattr(
        operation_backup.psutil.Process, "cpu_affinity", denied, raising=False
    )
    assert operation_backup._worker_budget() == workers


def test_failed_compression_preserves_previous_backup(operation, monkeypatch):
    from app.core import operation_backup

    # 单核环境默认走串行压缩，这里固定覆盖工作线程异常的清理路径。
    monkeypatch.setattr(operation_backup, "_worker_budget", lambda: 2)
    root, manifest = operation
    previous = root / publish(root, manifest)["backup"]["archivePath"]
    saved = previous.read_bytes()
    (root / "data/large.log").write_bytes(b"x" * (2 * 1024**2))

    def fail(data, dictionary):
        raise OSError("compression failed")

    monkeypatch.setattr(operation_backup, "_deflate_chunk", fail)
    with pytest.raises(OSError, match="compression failed"):
        publish_backup(root, ID)
    assert previous.read_bytes() == saved
    assert list(previous.parent.iterdir()) == [previous]


def test_online_backup_contains_committed_wal_without_attachments(operation):
    root, manifest = operation
    (root / "history/empty").mkdir(parents=True)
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
    with zipfile.ZipFile(root / result["backup"]["archivePath"]) as archive:
        assert result["backup"]["directories"] == ["config", "data"]
        assert not any(name.startswith("history/") for name in archive.namelist())
        assert archive.getinfo("data/history.db").compress_type == zipfile.ZIP_DEFLATED
        snapshot = root / "snapshot.db"
        snapshot.write_bytes(archive.read("data/history.db"))
        with closing(sqlite3.connect(snapshot)) as restored:
            assert restored.execute("SELECT * FROM pending_files").fetchall() == [
                ("attachment",)
            ]
    assert result["backup"]["executor"] == "python_online"


@pytest.mark.parametrize(
    "damage", ["truncated", "traversal", "case", "repeat", "symlink"]
)
def test_online_backup_rejects_invalid_entries(operation, damage):
    root, manifest = operation
    publish(root, manifest)
    record = json.loads(manifest.read_text())
    archive = root / record["backup"]["archivePath"]
    if damage == "truncated":
        archive.write_bytes(archive.read_bytes()[:-15])
    else:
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
    with pytest.raises((ValueError, zipfile.BadZipFile)):
        with zipfile.ZipFile(archive) as reader:
            validate_entries(reader)


def _write_rollback_record(app_root):
    path = app_root / "runtime-state/operations/active.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "handoffProtocol": 1,
                "writer": "electron",
                "operationId": ID,
                "status": "in_progress",
                "stage": "rolling_back",
            }
        )
    )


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
    (venv_dir / "auto-mas-managed-plugins.marker").touch()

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
    venv_dir = app_root / "runtime" / "environment" / "venv"
    managed_site = venv_dir / "site-packages"
    managed_site.mkdir(parents=True, exist_ok=True)
    legacy_site = tmp_path / "data" / "plugins" / "pypi" / "site-packages"
    _write_fake_plugin_dist(legacy_site, "demo_legacy", "demo_legacy", "1.0.0")

    env_state = app_root / "runtime-state" / "environment.json"
    env_state.parent.mkdir(parents=True, exist_ok=True)
    env_state.write_text(json.dumps({"status": "ready_to_start"}), encoding="utf-8")

    # 首次迁移回退后仍传同一操作编号。旧 venv 没有受管标记。
    monkeypatch.setenv("AUTO_MAS_OPERATION_ID", ID)
    monkeypatch.setenv("AUTO_MAS_APP_ROOT", str(app_root))
    _write_rollback_record(app_root)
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
    ("operation", "restoring", "marked", "mode"),
    [
        pytest.param(False, False, False, "legacy_site", id="m5"),
        pytest.param(True, False, False, "managed_venv", id="first-verification"),
        pytest.param(True, True, False, "legacy_site", id="first-rollback"),
        pytest.param(False, False, True, "managed_venv", id="managed-restart"),
        pytest.param(True, True, True, "managed_venv", id="second-rollback"),
    ],
)
def test_plugin_discovery_mode_matrix(
    tmp_path, monkeypatch, operation, restoring, marked, mode
):
    from app.core.config import Config
    from app.plugin.uv.environment import (
        active_plugin_discovery_mode,
        in_managed_operation,
    )
    from app.plugin.uv.ops import site_dir

    app_root = tmp_path / "app"
    prefix = app_root / "runtime" / "environment" / "venv"
    prefix.mkdir(parents=True)
    if marked:
        (prefix / "auto-mas-managed-plugins.marker").touch()
    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setenv("AUTO_MAS_APP_ROOT", str(app_root))
    monkeypatch.delenv("AUTO_MAS_OPERATION_ID", raising=False)
    if operation:
        monkeypatch.setenv("AUTO_MAS_OPERATION_ID", ID)
    if restoring:
        _write_rollback_record(app_root)
    env_state = app_root / "runtime-state" / "environment.json"
    env_state.parent.mkdir(parents=True, exist_ok=True)
    env_state.write_text(json.dumps({"status": "ready_to_start"}), encoding="utf-8")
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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("marked", "expected_version"),
    [
        pytest.param(True, "managed-2", id="managed"),
        pytest.param(False, "legacy-1", id="legacy"),
    ],
)
async def test_log_flow_worker_resolves_dependencies_from_active_layout(
    tmp_path, monkeypatch, marked, expected_version
):
    import sysconfig

    from auto_mas_core.log_flow import SubmitResult

    from app.core.config import Config
    from app.models.config import PluginRecord, PluginRegistryCollection
    from app.utils.common.log_flow.contracts import (
        FunctionRef,
        LineRule,
        PipelineSpec,
    )
    from app.utils.common.log_flow.declaration import SimpleFlowDeclaration
    from app.utils.common.log_flow.runtime_env import (
        host_catalog,
        referenced_packages,
        resolve_import_plan,
    )
    from app.utils.common.log_flow.session import LogFlowSession

    app_root = tmp_path / "app"
    prefix = app_root / "runtime" / "environment" / "venv"
    prefix.mkdir(parents=True)
    if marked:
        (prefix / "auto-mas-managed-plugins.marker").touch()
    env_state = app_root / "runtime-state" / "environment.json"
    env_state.parent.mkdir(parents=True, exist_ok=True)
    env_state.write_text(json.dumps({"status": "ready_to_start"}), encoding="utf-8")

    managed_site = tmp_path / "managed-site"
    managed_site.mkdir()
    (managed_site / "t08_shared_dep.py").write_text(
        'VERSION = "managed-2"\n', encoding="utf-8"
    )
    plugins_dir = tmp_path / "user" / "plugins"
    legacy_site = plugins_dir / "pypi" / "site-packages"
    legacy_site.mkdir(parents=True)
    (legacy_site / "t08_shared_dep.py").write_text(
        'VERSION = "legacy-1"\n', encoding="utf-8"
    )

    local_src = tmp_path / "local-plugin" / "src"
    plugin_pkg = local_src / "t08_local_log_plugin"
    plugin_pkg.mkdir(parents=True)
    (plugin_pkg / "__init__.py").write_text(
        "import t08_shared_dep\n"
        "def extract(text, _args): return f'{text}:{t08_shared_dep.VERSION}'\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.setenv("AUTO_MAS_APP_ROOT", str(app_root))
    monkeypatch.delenv("AUTO_MAS_OPERATION_ID", raising=False)
    monkeypatch.setattr(Config, "plugins_path", plugins_dir)
    real_get_path = sysconfig.get_path
    monkeypatch.setattr(
        sysconfig,
        "get_path",
        lambda name, *a, **kw: (
            str(managed_site) if name == "purelib" else real_get_path(name, *a, **kw)
        ),
    )

    registry = PluginRegistryCollection.build(
        [PluginRecord], file=tmp_path / "plugin_registry.yaml"
    )
    await registry.activate()
    uid = registry.add(
        PluginRecord,
        payload={
            "info": {
                "plugin_name": "t08_local_log_plugin",
                "import_name": "t08_local_log_plugin",
                "source": "local",
                "enabled": True,
            }
        },
    )
    await registry.commit()
    record = registry[uid]
    record._plugin_cls = object  # type: ignore[assignment]
    record._project_dir = local_src
    monkeypatch.setattr(Config, "plugin_registry", registry)

    fn = FunctionRef(
        name="probe:extract",
        module="t08_local_log_plugin",
        attribute="extract",
    )
    declaration = SimpleFlowDeclaration(
        rules=(
            LineRule(match="^node", extract="$().probe:extract()", node_type="普通"),
        ),
        functions=(fn,),
    )
    config = PipelineSpec(
        accept_push=True, rules=declaration.rules, functions=declaration.functions
    )
    resolved = resolve_import_plan(referenced_packages(config), host_catalog())
    assert resolved is not None
    expected_root = (managed_site if marked else legacy_site).resolve()
    assert resolved.dependency_root == str(expected_root)
    previous = legacy_site.with_suffix(".previous")
    legacy_site.rename(previous)
    try:
        assert host_catalog().dependency_root == str(expected_root)
        assert previous.exists() and not legacy_site.exists()
    finally:
        previous.rename(legacy_site)

    session = await LogFlowSession.open(
        config.model_copy(update={"import_plan": resolved})
    )
    try:
        assert session.push_reporter().text("node") is SubmitResult.ACCEPTED
        summary = await session.close(timeout=10)
        assert summary.complete
        assert [node.text for node in summary.nodes] == [f"node:{expected_version}"]
    finally:
        await session.close()


def test_online_backup_honors_legacy_manifest_and_rejects_arbitrary_roots(tmp_path):
    from app.core.operation_backup import BackupSnapshot, batch_digest

    (tmp_path / "history").mkdir()
    attachment = tmp_path / "history/file"
    attachment.write_bytes(b"before")
    legacy = BackupSnapshot.from_operation(
        {"backup": {"directories": ["config", "data", "history"]}}
    )
    result = publish_backup(tmp_path, ID, snapshot=legacy)
    with zipfile.ZipFile(tmp_path / result["backup"]["archivePath"]) as archive:
        assert archive.read("history/file") == b"before"
    attachment.write_bytes(b"after")
    assert batch_digest(tmp_path, legacy) != result["sourceDigest"]
    with pytest.raises(ValueError):
        BackupSnapshot.from_operation(
            {"backup": {"directories": ["config", "data", "../outside"]}}
        )
