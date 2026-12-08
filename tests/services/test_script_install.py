"""隔离文件系统故障，守住安装切换、恢复与不越界写入的公共契约。"""

import asyncio
import hashlib
import json
import os
import stat
import subprocess
import sys
import threading
import zipfile
from pathlib import Path
from unittest.mock import Mock

import pytest

from app.services import script_install as install
from app.task.MaaEnd.tools.pipeline_migration import refresh_merged_pipelines
from app.utils import update_files


@pytest.fixture
def package(tmp_path, isolated_app_paths):
    root = tmp_path / "installation"
    root.mkdir()
    (root / "app.exe").write_bytes(b"old")
    (root / "config").mkdir()
    (root / "config/user.json").write_bytes(b"user-owned")
    archive = tmp_path / "update.zip"
    with zipfile.ZipFile(archive, "w") as package:
        package.writestr("app.exe", b"new")
        package.writestr("resource/new.json", b"resource")
    return root, archive


def apply(package, **kwargs):
    root, archive = package
    install.install_package(
        root,
        archive,
        archive.stat().st_size,
        hashlib.sha256(archive.read_bytes()).hexdigest(),
        frozenset({"config"}),
        kwargs.get("validate", lambda root: None),
        kwargs.get("idle", lambda: None),
        kwargs.get("cancelled", threading.Event()),
    )


def test_switch_preserves_user_data_and_confirms_complete_tree(
    package, isolated_app_paths
):
    root, _ = package
    apply(package)
    assert (root / "app.exe").read_bytes() == b"new"
    assert (root / "resource/new.json").read_bytes() == b"resource"
    assert (root / "config/user.json").read_bytes() == b"user-owned"
    receipts = list(
        (isolated_app_paths.data_path / "script_update").glob("*/installed.json")
    )
    assert len(receipts) == 1
    assert install.verify_installed_files(root, threading.Event())
    assert not install.workspace(root).exists()


def test_legacy_receipt_is_deleted_without_migration(package):
    root, _ = package
    legacy = install.workspace(root)
    legacy.mkdir()
    (legacy / "installed.json").write_text(
        json.dumps({"files": {"app.exe": hashlib.sha256(b"old").hexdigest()}})
    )
    assert not install.verify_installed_files(root, threading.Event())

    install.recover_install(root, lambda: None, threading.Event())

    assert not legacy.exists()
    assert not install.record_directory(root).exists()
    assert (root / "app.exe").read_bytes() == b"old"
    assert not install.verify_installed_files(root, threading.Event())


def test_legacy_cleanup_keeps_user_backups_and_unknown_files(package):
    root, _ = package
    directory = install.workspace(root)
    directory.mkdir()
    for name in ("installed.json", "program-identity.json", "baah-version.json"):
        (directory / name).write_bytes(b"old record")
    backup = directory / "retired-pipelines/custom.json"
    backup.parent.mkdir()
    backup.write_bytes(b"user resource")
    note = directory / "notes.txt"
    note.write_bytes(b"user note")

    install.recover_install(root, lambda: None, threading.Event())

    assert not (directory / "installed.json").exists()
    assert not (directory / "program-identity.json").exists()
    assert not (directory / "baah-version.json").exists()
    assert not install.record_directory(root).exists()
    assert backup.read_bytes() == b"user resource"
    assert note.read_bytes() == b"user note"


def test_legacy_receipt_is_deleted_without_overwriting_current_record(package):
    root, _ = package
    apply(package)
    receipt = install.record_directory(root) / "installed.json"
    confirmed = receipt.read_bytes()
    legacy = install.workspace(root)
    legacy.mkdir()
    old_record = legacy / "installed.json"
    old_content = json.dumps(
        {"files": {"app.exe": hashlib.sha256(b"old").hexdigest()}}
    ).encode()
    old_record.write_bytes(old_content)

    install.recover_install(root, lambda: None, threading.Event())

    assert receipt.read_bytes() == confirmed
    assert not legacy.exists()
    assert install.verify_installed_files(root, threading.Event())


def test_receipt_write_failure_keeps_installation_recoverable(package, monkeypatch):
    root, _ = package
    replace = Path.replace

    def fail_receipt(path, target):
        if Path(target).name == "installed.json":
            raise OSError("receipt disk full")
        return replace(path, target)

    monkeypatch.setattr(Path, "replace", fail_receipt)
    with pytest.raises(install.InstallUnsafeError):
        apply(package)
    directory = install.workspace(root)
    assert (directory / "previous/app.exe").read_bytes() == b"old"
    assert (directory / "transaction.json").is_file()
    assert (root / "app.exe").read_bytes() == b"new"

    monkeypatch.setattr(Path, "replace", replace)
    install.recover_install(root, lambda: None, threading.Event())
    assert install.verify_installed_files(root, threading.Event())
    assert (install.record_directory(root) / "installed.json").is_file()
    assert not (directory / "previous").exists()
    assert not (directory / "transaction.json").exists()


@pytest.mark.parametrize(
    "name",
    [
        "../outside",
        "/absolute",
        "C:/evil",
        "a/../../evil",
        "a\\..\\evil",
        "file:stream",
        "CON.txt",
        "a./file",
        "a /file",
    ],
)
def test_malformed_members_never_modify_installation(package, name):
    root, archive = package
    with zipfile.ZipFile(archive, "w") as payload:
        payload.writestr(name, b"bad")
    with pytest.raises((ValueError, OSError)):
        apply(package)
    assert (root / "app.exe").read_bytes() == b"old"
    assert not (root.parent / "outside").exists()


def test_case_collision_and_protected_config_are_rejected(package):
    root, archive = package
    for names in (("App.exe", "app.exe"), ("CONFIG/user.json",)):
        with zipfile.ZipFile(archive, "w") as payload:
            for name in names:
                payload.writestr(name, b"bad")
        with pytest.raises(ValueError):
            apply(package)
    assert (root / "config/user.json").read_bytes() == b"user-owned"


def test_zip_symlink_rejected(package):
    _, archive = package
    entry = zipfile.ZipInfo("link")
    entry.create_system = 3
    entry.external_attr = 0o120777 << 16
    with zipfile.ZipFile(archive, "w") as payload:
        payload.writestr(entry, "../outside")
    with pytest.raises(ValueError):
        apply(package)


def test_checksum_failure_and_candidate_failure_keep_old_install(package):
    root, archive = package
    with pytest.raises(ValueError):
        install.verify_archive(
            archive, archive.stat().st_size, "0" * 64, threading.Event()
        )
    with pytest.raises(ValueError):
        apply(package, validate=Mock(side_effect=ValueError("wrong architecture")))
    assert (root / "app.exe").read_bytes() == b"old"


def test_failed_second_rename_restores_old_directory(package, monkeypatch):
    root, _ = package
    replace = Path.replace

    def fail_ready(path, target):
        if path.name == "ready":
            raise PermissionError("file occupied")
        return replace(path, target)

    monkeypatch.setattr(Path, "replace", fail_ready)
    with pytest.raises(install.InstallUnsafeError):
        apply(package)
    assert (root / "app.exe").read_bytes() == b"old"
    assert not (install.workspace(root) / "transaction.json").exists()


def test_interrupted_first_rename_recovers_even_with_missing_executable(
    package, monkeypatch
):
    root, _ = package
    replace = Path.replace

    def die_after_move(path, target):
        result = replace(path, target)
        if path == Path(update_files.native_path(root, force=True)):
            raise SystemExit("simulated process exit")
        return result

    monkeypatch.setattr(Path, "replace", die_after_move)
    with pytest.raises(install.InstallUnsafeError):
        apply(package)
    assert not root.exists()
    monkeypatch.setattr(Path, "replace", replace)
    install.recover_install(root, lambda: None, threading.Event())
    assert (root / "app.exe").read_bytes() == b"old"


def leave_new_unconfirmed(package):
    count = 0

    def idle():
        nonlocal count
        count += 1
        if count == 3:
            raise install.InstallUnsafeError("process appeared")

    with pytest.raises(install.InstallUnsafeError):
        apply(package, idle=idle)


def test_recovery_verifies_all_files_not_just_version(package):
    root, _ = package
    leave_new_unconfirmed(package)
    assert (install.workspace(root) / "previous/app.exe").read_bytes() == b"old"
    (root / "resource/new.json").write_bytes(b"external modification")
    with pytest.raises(install.InstallUnsafeError):
        install.recover_install(root, lambda: None, threading.Event())
    assert (root / "resource/new.json").read_bytes() == b"external modification"
    assert (install.workspace(root) / "previous/app.exe").read_bytes() == b"old"


def test_verified_recovery_commits_new_tree(package):
    root, _ = package
    leave_new_unconfirmed(package)
    install.recover_install(root, lambda: None, threading.Event())
    assert (root / "app.exe").read_bytes() == b"new"
    assert not (install.workspace(root) / "previous").exists()


def test_corrupt_journal_cannot_be_bypassed(package):
    root, _ = package
    directory = install.workspace(root)
    directory.mkdir()
    (directory / "transaction.json").write_text("broken json")
    with pytest.raises(install.InstallUnsafeError):
        install.recover_install(root, lambda: None, threading.Event())
    assert (root / "app.exe").read_bytes() == b"old"


def test_external_change_during_copy_is_preserved(package, monkeypatch):
    root, _ = package
    copy = update_files.copy_tree

    def change_source(source, target, *args, **kwargs):
        result = copy(source, target, *args, **kwargs)
        if Path(source) == root:
            (root / "config/user.json").write_bytes(b"changed outside")
        return result

    monkeypatch.setattr(update_files, "copy_tree", change_source)
    with pytest.raises(install.InstallUnsafeError):
        apply(package)
    assert (root / "config/user.json").read_bytes() == b"changed outside"
    assert (root / "app.exe").read_bytes() == b"old"


def test_external_edit_after_final_precheck_rolls_back(package):
    root, _ = package
    calls = 0

    def idle():
        nonlocal calls
        calls += 1
        if calls == 2:
            (root / "config/user.json").write_bytes(b"modified after last check")

    with pytest.raises(install.InstallUnsafeError):
        apply(package, idle=idle)
    assert (root / "app.exe").read_bytes() == b"old"
    assert (root / "config/user.json").read_bytes() == b"modified after last check"
    assert not (install.workspace(root) / "previous").exists()


def test_modified_previous_survives_recovery(package):
    root, _ = package
    calls = 0

    def idle():
        nonlocal calls
        calls += 1
        if calls == 3:
            (install.workspace(root) / "previous/config/user.json").write_bytes(
                b"changed during commit"
            )

    with pytest.raises(install.InstallUnsafeError):
        apply(package, idle=idle)
    backup = install.workspace(root) / "previous/config/user.json"
    assert backup.read_bytes() == b"changed during commit"
    with pytest.raises(install.InstallUnsafeError):
        install.recover_install(root, lambda: None, threading.Event())
    assert backup.read_bytes() == b"changed during commit"


def test_same_installation_access_is_exclusive(package):
    root, _ = package
    with install.installation_access(root):
        with pytest.raises(install.InstallUnsafeError):
            with install.installation_access(root):
                pytest.fail("lock not exclusive")
    with install.installation_access(root):
        pass


def test_installed_receipt_checks_resources_and_ignores_user_configuration(package):
    root, _ = package
    apply(package)
    assert install.verify_installed_files(root, threading.Event())
    (root / "config/user.json").write_bytes(b"updated by user")
    assert install.verify_installed_files(root, threading.Event())
    (root / "resource/new.json").write_bytes(b"damaged")
    assert not install.verify_installed_files(root, threading.Event())


def test_new_release_removes_only_previously_managed_obsolete_files(package):
    root, archive = package
    apply(package)
    (root / "user-notes.txt").write_bytes(b"keep")
    with zipfile.ZipFile(archive, "w") as payload:
        payload.writestr("app.exe", b"newer")
        payload.writestr("resource/next.json", b"next")
    apply(package)
    assert not (root / "resource/new.json").exists()
    assert (root / "resource/next.json").read_bytes() == b"next"
    assert (root / "user-notes.txt").read_bytes() == b"keep"


def test_merged_pipeline_first_adoption_quarantines_obsolete_json(package):
    root, archive = package
    old_pipeline = root / "resource/pipeline"
    old_pipeline.mkdir(parents=True)
    old_split = b'{"AutoCollectSchedule": {"action": "Custom"}}'
    (old_pipeline / "AutoCollect.json").write_bytes(old_split)
    (old_pipeline / "Custom.json").write_text('{"UserNode": {}}')
    (root / "resource_extra/pipeline").mkdir(parents=True)
    (root / "resource_extra/pipeline/Old.json").write_text('{"Other": {}}')
    with zipfile.ZipFile(archive, "w") as payload:
        payload.writestr("app.exe", b"new")
        payload.writestr("resource/pipeline/nodes.json", old_split)
        payload.writestr("resource_extra/pipeline/nodes.json", '{"Other": {}}')
    install.install_package(
        root,
        archive,
        archive.stat().st_size,
        hashlib.sha256(archive.read_bytes()).hexdigest(),
        frozenset({"config"}),
        lambda _: None,
        lambda: None,
        threading.Event(),
        prepare_ready=refresh_merged_pipelines,
    )
    assert (root / "resource/pipeline/nodes.json").read_bytes() == old_split
    assert not (root / "resource/pipeline/AutoCollect.json").exists()
    assert not (root / "resource/pipeline/Custom.json").exists()
    assert not (root / "resource_extra/pipeline/Old.json").exists()
    backup_root = install.workspace(root) / "retired-pipelines"
    backups = list(backup_root.glob("pipeline-*/resource/pipeline/AutoCollect.json"))
    assert len(backups) == 1
    assert backups[0].read_bytes() == old_split
    assert list(backup_root.glob("pipeline-*/resource/pipeline/Custom.json"))
    assert list(backup_root.glob("pipeline-*/resource_extra/pipeline/Old.json"))
    assert install.verify_installed_files(root, threading.Event())
    assert not (install.workspace(root) / "previous").exists()


def test_merged_pipeline_quarantine_failure_preserves_old_install(package, monkeypatch):
    root, archive = package
    pipeline = root / "resource/pipeline"
    pipeline.mkdir(parents=True)
    (pipeline / "Old.json").write_text('{"Original": {}}')
    with zipfile.ZipFile(archive, "w") as payload:
        payload.writestr("app.exe", b"new")
        payload.writestr("resource/pipeline/nodes.json", '{"New": {}}')
    original_copytree = update_files.copy_tree

    def fail_when_saving_pipeline(source, target, *args, **kwargs):
        # 仅模拟工作区备份失败，不干扰前面的正常安装目录复制。
        if Path(source).name == "pipeline" and Path(target).is_relative_to(
            install.workspace(root) / "retired-pipelines"
        ):
            raise OSError("quarantine unavailable")
        return original_copytree(source, target, *args, **kwargs)

    monkeypatch.setattr(update_files, "copy_tree", fail_when_saving_pipeline)
    with pytest.raises(OSError, match="quarantine unavailable"):
        install.install_package(
            root,
            archive,
            archive.stat().st_size,
            hashlib.sha256(archive.read_bytes()).hexdigest(),
            frozenset({"config"}),
            lambda _: None,
            lambda: None,
            threading.Event(),
            prepare_ready=refresh_merged_pipelines,
        )
    assert (root / "app.exe").read_bytes() == b"old"
    assert (pipeline / "Old.json").is_file()


def test_low_disk_space_stops_before_original_is_changed(package, monkeypatch):
    root, _ = package
    monkeypatch.setattr(
        install.shutil, "disk_usage", lambda path: type("Usage", (), {"free": 0})()
    )
    with pytest.raises(OSError):
        apply(package)
    assert (root / "app.exe").read_bytes() == b"old"


@pytest.mark.asyncio
async def test_cancel_waits_for_worker_to_stop():
    started, stopped = threading.Event(), threading.Event()

    def worker(cancelled):
        started.set()
        cancelled.wait(timeout=5)
        stopped.set()
        raise InterruptedError()

    task = asyncio.create_task(install.run_worker(worker))
    await asyncio.to_thread(started.wait, 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stopped.is_set()


def test_missing_install_root_rejects_damaged_previous_backup(package, monkeypatch):
    root, _ = package
    replace = Path.replace

    def fail_after_original_moved(path, target):
        result = replace(path, target)
        if path == Path(update_files.native_path(root, force=True)):
            raise SystemExit("simulated interruption")
        return result

    monkeypatch.setattr(Path, "replace", fail_after_original_moved)
    with pytest.raises(install.InstallUnsafeError):
        apply(package)
    monkeypatch.setattr(Path, "replace", replace)
    previous = install.workspace(root) / "previous"
    assert previous.exists() and not root.exists()
    (previous / "app.exe").write_bytes(b"externally changed")
    with pytest.raises(install.InstallUnsafeError, match="备份不完整"):
        install.recover_install(root, lambda: None, threading.Event())
    assert (previous / "app.exe").read_bytes() == b"externally changed"
    assert (install.workspace(root) / "transaction.json").exists()


@pytest.mark.parametrize("legacy_receipt", [False, True])
def test_interrupted_backup_cleanup_can_safely_finish_on_next_run(
    package, monkeypatch, legacy_receipt
):
    root, _ = package
    old_rmtree = update_files.remove_tree
    previous = install.workspace(root) / "previous"

    def fail_cleanup(path, *args, **kwargs):
        if Path(path) == previous:
            (previous / "app.exe").unlink()
            raise OSError("simulated interrupted backup cleanup")
        return old_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(update_files, "remove_tree", fail_cleanup)
    with pytest.raises(install.InstallUnsafeError):
        apply(package)
    monkeypatch.setattr(update_files, "remove_tree", old_rmtree)
    assert (root / "app.exe").read_bytes() == b"new"
    assert previous.exists()
    if legacy_receipt:
        (install.record_directory(root) / "installed.json").replace(
            install.workspace(root) / "installed.json"
        )
    install.recover_install(root, lambda: None, threading.Event())
    assert install.record_path(root, "installed.json").is_file()
    assert install.verify_installed_files(root, threading.Event())
    assert not (install.workspace(root) / "installed.json").exists()
    assert (root / "app.exe").read_bytes() == b"new"
    assert not previous.exists()
    assert not (install.workspace(root) / "transaction.json").exists()


def test_interrupted_backup_cleanup_keeps_external_modifications(package, monkeypatch):
    root, _ = package
    old_rmtree = update_files.remove_tree
    previous = install.workspace(root) / "previous"

    def fail_cleanup(path, *args, **kwargs):
        if Path(path) == previous:
            (previous / "app.exe").unlink()
            raise OSError("simulated interrupted cleanup")
        return old_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(update_files, "remove_tree", fail_cleanup)
    with pytest.raises(install.InstallUnsafeError):
        apply(package)
    monkeypatch.setattr(update_files, "remove_tree", old_rmtree)
    (previous / "config/user.json").write_bytes(b"external modification")
    with pytest.raises(install.InstallUnsafeError, match="备份发生外部修改"):
        install.recover_install(root, lambda: None, threading.Event())
    assert (previous / "config/user.json").read_bytes() == b"external modification"


def test_install_handles_long_paths_and_readonly_git_pack_files(
    tmp_path, isolated_app_paths
):
    root = tmp_path / ("installation_" + "x" * 60)
    root.mkdir()
    (root / "app.exe").write_bytes(b"old")
    (root / "config").mkdir()
    (root / "config/user.json").write_bytes(b"user-owned")

    deep_rel = (
        Path("python-embedded/Lib/site-packages/anthropic/types/beta")
        / ("nested_" + "a" * 55)
        / "__pycache__"
        / ("beta_message_batch_request_params_" + "b" * 60 + ".cpython-312.pyc")
    )
    deep_file = root / deep_rel
    os.makedirs(update_files.native_path(deep_file.parent, force=True), exist_ok=True)
    with open(update_files.native_path(deep_file, force=True), "wb") as handle:
        handle.write(b"old-pyc")
    assert len(str(install.workspace(root) / "ready" / deep_rel)) > 260

    git_pack = root / "scripts/.git/objects/pack/pack-abc.idx"
    git_pack.parent.mkdir(parents=True, exist_ok=True)
    git_pack.write_bytes(b"git-pack-index")
    os.chmod(git_pack, stat.S_IREAD)

    archive = tmp_path / "deep-update.zip"
    with zipfile.ZipFile(archive, "w") as payload:
        payload.writestr("app.exe", b"new")
        payload.writestr(deep_rel.as_posix(), b"new-pyc")

    seen_paths: list[Path] = []

    def validate(path: Path) -> None:
        seen_paths.append(path)
        assert not str(path).startswith("\\\\?\\")

    def prepare_ready(
        ready: Path, package: Path, directory: Path, _cancelled: threading.Event
    ) -> None:
        for candidate in (ready, package, directory):
            seen_paths.append(candidate)
            assert not str(candidate).startswith("\\\\?\\")

    try:
        install.install_package(
            root,
            archive,
            archive.stat().st_size,
            hashlib.sha256(archive.read_bytes()).hexdigest(),
            frozenset({"config"}),
            validate,
            lambda: None,
            threading.Event(),
            prepare_ready=prepare_ready,
        )
        assert seen_paths
        assert (root / "app.exe").read_bytes() == b"new"
        assert (root / "config/user.json").read_bytes() == b"user-owned"
        with open(update_files.native_path(deep_file, force=True), "rb") as handle:
            assert handle.read() == b"new-pyc"
        assert git_pack.read_bytes() == b"git-pack-index"
        assert install.verify_installed_files(root, threading.Event())
        assert not install.workspace(root).exists()
    finally:
        update_files.remove_tree(root, missing_ok=True)
        update_files.remove_tree(install.workspace(root), missing_ok=True)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Junction 边界校验")
def test_copy_tree_allows_junction_parent_but_rejects_managed_junction(tmp_path):
    real_parent = tmp_path / "real_games"
    real_parent.mkdir()
    junction_parent = tmp_path / "games_junction"
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(junction_parent), str(real_parent)],
        check=True,
        capture_output=True,
    )
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "keep.txt"
    sentinel.write_bytes(b"untouched")

    try:
        src = junction_parent / "script"
        src.mkdir()
        (src / "app.exe").write_bytes(b"v1")
        workspace = junction_parent / ".mas-update-test"
        workspace.mkdir()
        target = workspace / "ready"

        update_files.copy_tree(src, target, links="reject", boundary=workspace)
        assert (target / "app.exe").read_bytes() == b"v1"

        managed_link = workspace / "managed-link"
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(managed_link), str(outside)],
            check=True,
            capture_output=True,
        )
        with pytest.raises(update_files.UnsafeLinkError):
            update_files.copy_tree(
                src, managed_link / "staging", links="reject", boundary=workspace
            )
        assert sentinel.read_bytes() == b"untouched"
        assert set(outside.iterdir()) == {sentinel}
    finally:
        update_files.remove_tree(junction_parent, missing_ok=True)
        update_files.remove_tree(real_parent, missing_ok=True)
        update_files.remove_tree(outside, missing_ok=True)
