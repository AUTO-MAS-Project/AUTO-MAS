"""公共脚本安装恢复状态机：拒绝半安装，允许安全旧版并延后报告。"""

import json
import os
import stat
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app.core.script_update_recovery import (
    DownloadRetryFailed,
    InstallInspection,
    InstallReportedFailure,
    InstallTimedOut,
    run_managed_installation,
)
from app.services.script_install import InstallUnsafeError
from app.services.script_install_backup import ManagedInstallBackup
from app.utils import update_files


@pytest.mark.asyncio
@pytest.mark.parametrize("first_failure", ["timeout", "unconfirmed_writer"])
async def test_failed_install_retains_backup_until_writer_stops_then_recovers(
    tmp_path, first_failure
):
    root = tmp_path / "MAA"
    root.mkdir()
    exe = root / "program.exe"
    exe.write_bytes(b"old-good")
    events = []
    install_count = 0
    active = False

    async def inspect():
        blob = exe.read_bytes()
        return InstallInspection(
            pending=blob == b"pending",
            healthy=blob in {b"old-good", b"new-good"},
            installed_version="1.0.0" if blob == b"old-good" else "1.1.0",
            updated_confirmed=blob == b"new-good",
            previous_confirmed=blob == b"old-good",
        )

    async def install():
        nonlocal install_count, active
        install_count += 1
        if install_count == 1:
            exe.write_bytes(b"pending")
            if first_failure == "unconfirmed_writer":
                active = True
                raise InstallReportedFailure(
                    "installer failed while child still writing"
                )
            raise InstallTimedOut("installer timed out")
        raise DownloadRetryFailed(source="GitHub", reason="network timed out again")

    async def ensure_idle():
        if active:
            raise InstallUnsafeError("installer is still writing")

    args = dict(
        script_id="one",
        script_type="MAA",
        install_root=root,
        inspect=inspect,
        acknowledge=AsyncMock(),
        install=install,
        ensure_idle=ensure_idle,
        after_rollback=AsyncMock(),
        report=events.append,
    )
    with pytest.raises(
        InstallUnsafeError,
        match="下一次运行" if first_failure == "timeout" else "still writing",
    ):
        await run_managed_installation(**args)
    backup = ManagedInstallBackup(root, script_id="one", script_type="MAA")
    assert backup.read()["phase"] == (
        "timed_out" if first_failure == "timeout" else "installing"
    )
    assert exe.read_bytes() == b"pending"
    assert events[-1].outcome == (
        "deferred" if first_failure == "timeout" else "blocked"
    )
    if active:
        with pytest.raises(InstallUnsafeError, match="still writing"):
            await run_managed_installation(**args)
        assert install_count == 1 and exe.read_bytes() == b"pending"
    active = False
    assert await run_managed_installation(**args) == "old_version"
    assert exe.read_bytes() == b"old-good"
    assert not backup.record.exists()
    assert install_count == 2
    assert events[-1].source == "GitHub"
    assert "再次下载失败" in events[-1].reason


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["interrupted_swap", "tampered_backup"])
async def test_managed_recovery_only_restores_a_trusted_backup(tmp_path, state):
    root = tmp_path / "script"
    root.mkdir()
    (root / "bin").write_bytes(b"old")
    backup = ManagedInstallBackup(root, script_id="one", script_type="SRC")
    await backup.create("1.0.0")
    backup.set_phase("installing")
    (root / "bin").write_bytes(b"broken-install")
    backup.set_phase("restoring")
    if state == "interrupted_swap":
        root.replace(backup.failed)
        backup.snapshot.replace(root)
    else:
        (backup.snapshot / "bin").write_bytes(b"tampered-backup")
    reinstall = AsyncMock()

    async def inspect():
        return InstallInspection(
            pending=False,
            healthy=(root / "bin").read_bytes() == b"old",
            installed_version="1.0.0",
            previous_confirmed=(root / "bin").read_bytes() == b"old",
        )

    events = []
    args = dict(
        script_id="one",
        script_type="SRC",
        install_root=root,
        inspect=inspect,
        acknowledge=AsyncMock(),
        install=reinstall,
        ensure_idle=AsyncMock(),
        after_rollback=AsyncMock(),
        report=events.append,
    )
    if state == "interrupted_swap":
        assert await run_managed_installation(**args) == "old_version"
        assert (root / "bin").read_bytes() == b"old"
        assert not backup.record.exists()
    else:
        with pytest.raises(InstallUnsafeError, match="备份文件不完整"):
            await run_managed_installation(**args)
        assert events[-1].outcome == "blocked"
        assert (root / "bin").read_bytes() == b"broken-install"
        assert (backup.snapshot / "bin").read_bytes() == b"tampered-backup"
        assert backup.record.exists()
    reinstall.assert_not_awaited()


@pytest.mark.asyncio
async def test_symlinked_backup_workspace_is_never_followed(tmp_path):
    from app.services import script_install

    root = tmp_path / "script"
    root.mkdir()
    (root / "bin").write_bytes(b"old")
    outside = tmp_path / "outside"
    outside.mkdir()
    workspace = script_install.workspace(root)
    try:
        workspace.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("当前系统未允许创建目录符号链接")
    backup = ManagedInstallBackup(root, script_id="one", script_type="MAA")
    with pytest.raises(InstallUnsafeError, match="链接|重解析"):
        await backup.create("1.0.0")
    assert not any(outside.iterdir())


@pytest.mark.asyncio
async def test_managed_backup_handles_long_paths_and_readonly_git_pack_files(tmp_path):
    root = tmp_path / ("whimbox_" + "x" * 60)
    root.mkdir()
    exe = root / "program.exe"
    exe.write_bytes(b"v1")

    deep_rel = (
        Path("python-embedded/Lib/site-packages/anthropic/types/beta")
        / ("nested_" + "a" * 55)
        / "__pycache__"
        / ("beta_message_batch_request_params_" + "b" * 60 + ".cpython-312.pyc")
    )
    deep_file = root / deep_rel
    os.makedirs(update_files.native_path(deep_file.parent, force=True), exist_ok=True)
    with open(update_files.native_path(deep_file, force=True), "wb") as handle:
        handle.write(b"v1-pyc")

    git_pack = root / "scripts/.git/objects/pack/pack-abc.idx"
    git_pack.parent.mkdir(parents=True, exist_ok=True)
    git_pack.write_bytes(b"readonly-pack")
    os.chmod(git_pack, stat.S_IREAD)

    backup = ManagedInstallBackup(root, script_id="one", script_type="Whimbox")
    assert len(str(backup.staging / deep_rel)) > 260
    try:
        await backup.create("3.2.1")
        state = json.loads(backup.record.read_text(encoding="utf-8"))
        assert state["root"] == str(root.resolve())
        assert not state["root"].startswith("\\\\?\\")

        backup.set_phase("installing")
        exe.write_bytes(b"broken")
        await backup.restore()
        await backup.finish_restore()

        assert exe.read_bytes() == b"v1"
        with open(update_files.native_path(deep_file, force=True), "rb") as handle:
            assert handle.read() == b"v1-pyc"
        assert git_pack.read_bytes() == b"readonly-pack"
        assert not backup.directory.exists()

        await backup.create("3.2.1")
        backup.set_phase("installing")
        await backup.finish_success()
        assert not backup.directory.exists()
    finally:
        update_files.remove_tree(root, missing_ok=True)
        update_files.remove_tree(backup.workspace, missing_ok=True)


@pytest.mark.asyncio
async def test_backup_create_preserves_original_error_and_quarantines_abandoned_staging(
    tmp_path, monkeypatch
):
    root = tmp_path / "script"
    root.mkdir()
    exe = root / "program.exe"
    exe.write_bytes(b"old-good")
    backup = ManagedInstallBackup(root, script_id="one", script_type="Whimbox")

    def failing_copy(
        source, target, *, dirs_exist_ok=False, links="reject", boundary=None
    ):
        target_path = Path(target)
        target_path.mkdir(parents=True, exist_ok=True)
        (target_path / "partial.bin").write_bytes(b"partial")
        raise FileNotFoundError("simulated WinError 3 path too long")

    def failing_remove(path, *, missing_ok=False):
        raise PermissionError("simulated WinError 5 readonly pack")

    with monkeypatch.context() as patch:
        patch.setattr(update_files, "copy_tree", failing_copy)
        patch.setattr(update_files, "remove_tree", failing_remove)
        with pytest.raises(FileNotFoundError, match="WinError 3") as exc_info:
            await backup.create("1.0.0")
    assert any(
        "WinError 5" in note for note in getattr(exc_info.value, "__notes__", [])
    )
    assert exe.read_bytes() == b"old-good"
    assert backup.staging.is_dir()
    assert not backup.record.exists()

    # 未持有跨进程安装锁时，绝不允许迁出 staging，防止误动另一进程正在复制的暂存。
    with pytest.raises(InstallUnsafeError, match="无恢复记录"):
        backup.read()
    assert backup.staging.is_dir()

    # 持有同一安装根的跨进程安装锁后，下一次运行会原子迁出孤立 staging 并保留现场，恢复正常安装。
    from app.services import script_install

    events = []

    async def inspect():
        blob = exe.read_bytes()
        return InstallInspection(
            pending=False,
            healthy=blob in {b"old-good", b"new-good"},
            installed_version="1.0.0" if blob == b"old-good" else "1.1.0",
            updated_confirmed=blob == b"new-good",
            previous_confirmed=blob == b"old-good",
        )

    async def install():
        exe.write_bytes(b"new-good")

    with script_install.installation_access(root):
        outcome = await run_managed_installation(
            script_id="one",
            script_type="Whimbox",
            install_root=root,
            inspect=inspect,
            acknowledge=AsyncMock(),
            install=install,
            ensure_idle=AsyncMock(),
            after_rollback=AsyncMock(),
            report=events.append,
        )
    assert outcome == "installed"
    assert exe.read_bytes() == b"new-good"
    quarantined = list(backup.workspace.glob("abandoned-staging-*"))
    assert len(quarantined) == 1
    assert (quarantined[0] / "partial.bin").read_bytes() == b"partial"

    # 对比保护：即使持锁，若残留的是无恢复记录的 snapshot，仍必须严格阻断。
    backup.snapshot.mkdir(parents=True, exist_ok=True)
    (backup.snapshot / "program.exe").write_bytes(b"old-good")
    with script_install.installation_access(root):
        with pytest.raises(InstallUnsafeError, match="无恢复记录"):
            backup.read()
