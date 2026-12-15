"""脚本原生配置快照的崩溃恢复与用户改动保护

任务中途崩溃后, 上次留下的快照必须在下次任务开始时被处置: 该恢复的恢复,
但用户如果已经手动改过原生配置, 绝不能拿旧快照盖回去。
"""

import json
import os
import subprocess
import sys
from functools import partial
from pathlib import Path

import pytest

from app.utils import io as _utils_io


def _write_config(path: Path, marker: str) -> None:
    path.mkdir(parents=True, exist_ok=True)
    (path / "mxu-MaaEnd.json").write_text(marker, encoding="utf-8")


def _commit_snapshot(snapshot: Path, *, injected: str | None) -> None:
    _utils_io.write_native_config_snapshot(
        snapshot,
        script_id="script-1",
        original_exists=True,
        baseline=_utils_io.dir_fingerprint(snapshot),
        injected=injected,
    )


def test_restores_when_crashed_after_injection(tmp_path: Path) -> None:
    """崩溃在注入之后且无人改动: 恢复回原始配置。"""

    snapshot = tmp_path / "Temp"
    live = tmp_path / "config"
    _write_config(snapshot, "original")
    _write_config(live, "injected")

    _commit_snapshot(snapshot, injected=_utils_io.dir_fingerprint(live))

    assert _utils_io.recover_native_config(
        snapshot, live, expected_script_id="script-1"
    ) == ("restored")
    assert (live / "mxu-MaaEnd.json").read_text(encoding="utf-8") == "original"


def test_failed_restore_keeps_original_snapshot_for_successful_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """恢复换入失败时保留快照, 供下次任务重试。"""

    snapshot = tmp_path / "Temp"
    live = tmp_path / "config"
    _write_config(snapshot, "original")
    _write_config(live, "injected")
    _commit_snapshot(snapshot, injected=_utils_io.dir_fingerprint(live))

    def fail_swap(*_args: Path, **_kwargs: object) -> None:
        raise PermissionError("配置目录仍被占用")

    with monkeypatch.context() as filesystem:
        filesystem.setattr("app.utils.common.io.swap_in_dir", fail_swap)
        with pytest.raises(PermissionError, match="配置目录仍被占用"):
            _utils_io.recover_native_config(
                snapshot, live, expected_script_id="script-1"
            )

    assert snapshot.exists()
    assert snapshot.with_name(snapshot.name + ".ready.json").exists()
    assert (snapshot / "mxu-MaaEnd.json").read_text(encoding="utf-8") == "original"
    assert (
        _utils_io.recover_native_config(snapshot, live, expected_script_id="script-1")
        == "restored"
    )
    assert (live / "mxu-MaaEnd.json").read_text(encoding="utf-8") == "original"


def test_skips_when_user_edited_after_crash(tmp_path: Path) -> None:
    """崩溃后用户手动改过配置: 只清理快照, 不覆盖用户改动(本次保护重点)。"""

    snapshot = tmp_path / "Temp"
    live = tmp_path / "config"
    _write_config(snapshot, "original")
    _write_config(live, "injected")
    injected = _utils_io.dir_fingerprint(live)

    _commit_snapshot(snapshot, injected=injected)
    # 与注入内容等长, 确认指纹确实比较内容而非仅比较大小。
    (live / "mxu-MaaEnd.json").write_text("changed", encoding="utf-8")

    assert _utils_io.recover_native_config(
        snapshot, live, expected_script_id="script-1"
    ) == ("skipped")
    assert (live / "mxu-MaaEnd.json").read_text(encoding="utf-8") == "changed"
    assert not snapshot.exists()


def test_failed_swap_rollback_keeps_original_directory_for_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "candidate"
    live = tmp_path / "config"
    backup = tmp_path / "config.automas-old"
    _write_config(source, "candidate")
    _write_config(live, "original")

    def deny_swap_and_rollback(operation, src, dst):
        if Path(dst).name == live.name and Path(src).parent.name == tmp_path.name:
            raise PermissionError("config cannot be replaced")
        return operation(src, dst)

    real_replace, real_rename = os.replace, os.rename
    with monkeypatch.context() as filesystem:
        filesystem.setattr(os, "replace", partial(deny_swap_and_rollback, real_replace))
        filesystem.setattr(os, "rename", partial(deny_swap_and_rollback, real_rename))
        with pytest.raises(PermissionError):
            _utils_io.swap_in_dir(source, live)

    assert not live.exists()
    assert (backup / "mxu-MaaEnd.json").read_text(encoding="utf-8") == "original"
    _utils_io.swap_in_dir(source, live)
    assert (live / "mxu-MaaEnd.json").read_text(encoding="utf-8") == "candidate"
    assert not backup.exists()


def test_legacy_fingerprint_snapshot_is_preserved_aside(tmp_path: Path) -> None:
    """旧算法写下的快照比不了指纹: 不恢复也不删除, 改名留存用户的原始配置。"""

    snapshot = tmp_path / "Temp"
    live = tmp_path / "config"
    _write_config(snapshot, "original")
    _write_config(live, "injected")
    # 旧版本写下的标记没有 fingerprint_version
    snapshot.with_name("Temp.ready.json").write_text(
        json.dumps(
            {
                "script_id": "script-1",
                "original_exists": True,
                "baseline": "old-algorithm",
                "injected": None,
            }
        ),
        encoding="utf-8",
    )

    assert _utils_io.recover_native_config(
        snapshot, live, expected_script_id="script-1"
    ) == ("legacy")
    assert (live / "mxu-MaaEnd.json").read_text(encoding="utf-8") == "injected"
    preserved = tmp_path / "Temp.legacy"
    assert (preserved / "mxu-MaaEnd.json").read_text(encoding="utf-8") == "original"
    assert preserved.with_name("Temp.legacy.ready.json").exists()
    assert not snapshot.exists()


def _create_dir_link(link_path: Path, target_dir: Path, *, readonly: bool = False) -> None:
    """在 Windows 上创建 NTFS Junction（可选加只读属性，模拟 Scoop persist），其他平台创建目录符号链接。"""

    if sys.platform == "win32":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_dir)],
            check=True,
            capture_output=True,
        )
        if readonly:
            subprocess.run(
                ["cmd", "/c", "attrib", "+R", "/L", str(link_path)],
                check=True,
                capture_output=True,
            )
    else:
        os.symlink(target_dir, link_path, target_is_directory=True)


def test_swap_in_dir_preserves_directory_link_and_updates_target(tmp_path: Path) -> None:
    """目标目录为只读 NTFS Junction / 符号链接时，应换入目标目录内容并保留链接本身。"""

    persist_dir = tmp_path / "persist" / "config"
    app_dir = tmp_path / "app"
    app_dir.mkdir(parents=True, exist_ok=True)
    live_link = app_dir / "config"
    source = tmp_path / "candidate"

    _write_config(persist_dir, "original")
    _write_config(source, "candidate")
    _create_dir_link(live_link, persist_dir, readonly=True)

    _utils_io.swap_in_dir(source, live_link)

    assert live_link.is_symlink() or live_link.is_junction()
    assert live_link.resolve() == persist_dir.resolve()
    assert (persist_dir / "mxu-MaaEnd.json").read_text(encoding="utf-8") == "candidate"
    assert (live_link / "mxu-MaaEnd.json").read_text(encoding="utf-8") == "candidate"
    assert not (app_dir / "config.automas-old").exists()
    assert not (persist_dir.parent / "config.automas-old").exists()


def test_recover_native_config_preserves_directory_link(tmp_path: Path) -> None:
    """崩溃恢复遇到目录链接时，应恢复目标目录内容并保留链接本身。"""

    persist_dir = tmp_path / "persist" / "config"
    app_dir = tmp_path / "app"
    app_dir.mkdir(parents=True, exist_ok=True)
    live_link = app_dir / "config"
    snapshot = tmp_path / "Temp"

    _write_config(snapshot, "original")
    _write_config(persist_dir, "injected")
    _create_dir_link(live_link, persist_dir, readonly=True)
    _commit_snapshot(snapshot, injected=_utils_io.dir_fingerprint(live_link))

    assert (
        _utils_io.recover_native_config(
            snapshot, live_link, expected_script_id="script-1"
        )
        == "restored"
    )
    assert live_link.is_symlink() or live_link.is_junction()
    assert live_link.resolve() == persist_dir.resolve()
    assert (persist_dir / "mxu-MaaEnd.json").read_text(encoding="utf-8") == "original"
    assert not snapshot.exists()


def _interrupt_link_swap(link: Path, source: Path, after: str = "old") -> None:
    """在子进程中真正完成指定改名后退出，跳过 Python 的回滚与清理。"""
    result = subprocess.run(
        [sys.executable, "-c", """
import os, sys
from pathlib import Path
from app.utils.common import io

replace = io.replace_path
def interrupt(src, dst):
    replace(src, dst)
    if (sys.argv[3] == "old" and dst.name == "old") or (
        sys.argv[3] == "new" and src.name == "new"
    ):
        os._exit(73)

io.replace_path = interrupt
io.swap_in_dir(Path(sys.argv[1]), Path(sys.argv[2]))
""", str(source), str(link), after],
        check=False,
    )
    assert result.returncode == 73


@pytest.mark.parametrize("use_pending_injected", [False, True])
def test_recover_native_config_after_interrupted_swap_restores_and_keeps_link(
    tmp_path: Path, use_pending_injected: bool
) -> None:
    """两次改名之间中断导致链接暂时悬空时，应取回真实备份、恢复原始配置并保持链接可访问。"""

    persist_dir = tmp_path / "persist" / "config"
    staging_dir = tmp_path / "candidate"
    app_dir = tmp_path / "app"
    app_dir.mkdir(parents=True, exist_ok=True)
    live_link = app_dir / "config"
    snapshot = tmp_path / "Temp"

    _write_config(snapshot, "original")
    _write_config(persist_dir, "injected")
    _write_config(staging_dir, "pending")
    _create_dir_link(live_link, persist_dir, readonly=True)

    injected_fp = _utils_io.dir_fingerprint(live_link)
    _utils_io.write_native_config_snapshot(
        snapshot,
        script_id="script-1",
        original_exists=True,
        baseline=_utils_io.dir_fingerprint(snapshot),
        injected=None if use_pending_injected else injected_fp,
        pending_injected=injected_fp if use_pending_injected else None,
    )

    # 模拟 swap_in_dir 第一次改名后中断：真实目录已移至事务留底，链接暂时悬空。
    _interrupt_link_swap(live_link, staging_dir)
    assert not persist_dir.exists()
    assert live_link.is_symlink() or live_link.is_junction()

    assert (
        _utils_io.recover_native_config(
            snapshot, live_link, expected_script_id="script-1"
        )
        == "restored"
    )
    assert live_link.is_symlink() or live_link.is_junction()
    assert persist_dir.is_dir()
    assert live_link.resolve() == persist_dir.resolve()
    assert (live_link / "mxu-MaaEnd.json").read_text(encoding="utf-8") == "original"
    assert not (persist_dir.parent / "config.automas-swap").exists()
    assert not snapshot.exists()


def test_recover_native_config_dangling_link_without_snapshot_ignores_unrelated_backup(
    tmp_path: Path,
) -> None:
    """无有效快照归属时，悬空链接旁即使存在同名 .automas-old 也不应误删无关目录。"""

    persist_dir = tmp_path / "persist" / "config"
    unrelated_backup = tmp_path / "persist" / "config.automas-old"
    app_dir = tmp_path / "app"
    app_dir.mkdir(parents=True, exist_ok=True)
    live_link = app_dir / "config"
    snapshot = tmp_path / "Temp"

    _write_config(persist_dir, "unrelated")
    _create_dir_link(live_link, persist_dir, readonly=True)
    os.replace(persist_dir, unrelated_backup)

    assert (
        _utils_io.recover_native_config(
            snapshot, live_link, expected_script_id="script-1"
        )
        == "cleared"
    )
    assert unrelated_backup.is_dir()
    assert (unrelated_backup / "mxu-MaaEnd.json").read_text(encoding="utf-8") == "unrelated"


def test_recover_native_config_uninjected_snapshot_ignores_unrelated_backup(
    tmp_path: Path,
) -> None:
    """快照存在但尚未记录注入指纹时，悬空链接旁的 .automas-old 也不应被误删。"""

    persist_dir = tmp_path / "persist" / "config"
    unrelated_backup = tmp_path / "persist" / "config.automas-old"
    app_dir = tmp_path / "app"
    app_dir.mkdir(parents=True, exist_ok=True)
    live_link = app_dir / "config"
    snapshot = tmp_path / "Temp"

    _write_config(snapshot, "original")
    _write_config(persist_dir, "unrelated")
    _create_dir_link(live_link, persist_dir, readonly=True)
    _commit_snapshot(snapshot, injected=None)
    os.replace(persist_dir, unrelated_backup)

    assert (
        _utils_io.recover_native_config(
            snapshot,
            live_link,
            expected_script_id="script-1",
            preserve_on_mismatch=True,
        )
        == "skipped"
    )
    assert unrelated_backup.is_dir()
    assert (unrelated_backup / "mxu-MaaEnd.json").read_text(encoding="utf-8") == "unrelated"
    assert (tmp_path / "Temp.unresolved" / "mxu-MaaEnd.json").read_text(
        encoding="utf-8"
    ) == "original"


def test_recover_native_config_first_swap_interrupted_without_injected_fingerprint(
    tmp_path: Path,
) -> None:
    """尚未记录注入指纹时的首次换入中断，应凭基线指纹取回原配置并保持链接可访问。"""

    persist_dir = tmp_path / "persist" / "config"
    staging_dir = tmp_path / "candidate"
    app_dir = tmp_path / "app"
    app_dir.mkdir(parents=True, exist_ok=True)
    live_link = app_dir / "config"
    snapshot = tmp_path / "Temp"

    _write_config(snapshot, "original")
    _write_config(persist_dir, "original")
    _write_config(staging_dir, "injected")
    _create_dir_link(live_link, persist_dir, readonly=True)
    _commit_snapshot(snapshot, injected=None)

    # 模拟 MaaEnd 首次换入（尚未调用 mark_native_config_injected）在两次改名间中断。
    _interrupt_link_swap(live_link, staging_dir)
    assert not persist_dir.exists()

    assert (
        _utils_io.recover_native_config(
            snapshot, live_link, expected_script_id="script-1"
        )
        == "intact"
    )
    assert live_link.is_symlink() or live_link.is_junction()
    assert persist_dir.is_dir()
    assert live_link.resolve() == persist_dir.resolve()
    assert (live_link / "mxu-MaaEnd.json").read_text(encoding="utf-8") == "original"
    assert not (persist_dir.parent / "config.automas-swap").exists()
    assert not snapshot.exists()


def test_recover_native_config_live_link_without_snapshot_keeps_unrelated_backup(
    tmp_path: Path,
) -> None:
    """正常链接且无有效快照时，不应清理目标目录旁的无关 .automas-old 留底。"""

    persist_dir = tmp_path / "persist" / "config"
    unrelated_backup = tmp_path / "persist" / "config.automas-old"
    app_dir = tmp_path / "app"
    app_dir.mkdir(parents=True, exist_ok=True)
    live_link = app_dir / "config"
    snapshot = tmp_path / "Temp"

    _write_config(persist_dir, "current")
    _write_config(unrelated_backup, "unrelated")
    _create_dir_link(live_link, persist_dir, readonly=True)

    assert (
        _utils_io.recover_native_config(
            snapshot, live_link, expected_script_id="script-1"
        )
        == "cleared"
    )
    assert unrelated_backup.is_dir()
    assert (unrelated_backup / "mxu-MaaEnd.json").read_text(encoding="utf-8") == "unrelated"


def test_dangling_link_without_backup_keeps_existing_behavior(tmp_path: Path) -> None:
    """普通悬空链接且真实目录旁无换入备份时，应保持原有行为并保留链接入口。"""

    persist_dir = tmp_path / "persist" / "config"
    app_dir = tmp_path / "app"
    app_dir.mkdir(parents=True, exist_ok=True)
    live_link = app_dir / "config"
    snapshot = tmp_path / "Temp"

    _write_config(snapshot, "original")
    _write_config(persist_dir, "injected")
    _create_dir_link(live_link, persist_dir, readonly=True)
    _commit_snapshot(snapshot, injected=_utils_io.dir_fingerprint(live_link))

    # 目标目录被外部删除且无 .automas-old 留底：属于普通悬空链接。
    _utils_io.force_rmtree(persist_dir)
    assert not persist_dir.exists()
    assert _utils_io.recover_native_config(
        snapshot,
        live_link,
        expected_script_id="script-1",
        preserve_on_mismatch=True,
    ) == "skipped"
    assert live_link.is_symlink() or live_link.is_junction()
    assert (tmp_path / "Temp.unresolved" / "mxu-MaaEnd.json").read_text(
        encoding="utf-8"
    ) == "original"


def test_swap_in_dir_second_rename_failure_rolls_back_and_preserves_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """换入时第二次改名抛异常应回滚真实目录，链接保持有效且后续重试可成功。"""

    persist_dir = tmp_path / "persist" / "config"
    app_dir = tmp_path / "app"
    app_dir.mkdir(parents=True, exist_ok=True)
    live_link = app_dir / "config"
    source = tmp_path / "candidate"

    _write_config(persist_dir, "original")
    _write_config(source, "candidate")
    _create_dir_link(live_link, persist_dir, readonly=True)

    real_replace, real_rename = os.replace, os.rename

    def fail_second_rename(operation, src, dst):
        if Path(src).name == "new" and Path(dst).name == "config":
            raise PermissionError("second rename failed")
        return operation(src, dst)

    with monkeypatch.context() as filesystem:
        filesystem.setattr(os, "replace", partial(fail_second_rename, real_replace))
        filesystem.setattr(os, "rename", partial(fail_second_rename, real_rename))
        with pytest.raises(PermissionError, match="second rename failed"):
            _utils_io.swap_in_dir(source, live_link)

    assert live_link.is_symlink() or live_link.is_junction()
    assert persist_dir.is_dir()
    assert (live_link / "mxu-MaaEnd.json").read_text(encoding="utf-8") == "original"

    _utils_io.swap_in_dir(source, live_link)
    assert live_link.is_symlink() or live_link.is_junction()
    assert (live_link / "mxu-MaaEnd.json").read_text(encoding="utf-8") == "candidate"


def test_recover_native_config_failure_preserves_snapshot_and_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """链接场景下恢复换入失败时，必须保留原始配置快照与链接以便后续重试。"""

    persist_dir = tmp_path / "persist" / "config"
    app_dir = tmp_path / "app"
    app_dir.mkdir(parents=True, exist_ok=True)
    live_link = app_dir / "config"
    snapshot = tmp_path / "Temp"

    _write_config(snapshot, "original")
    _write_config(persist_dir, "injected")
    _create_dir_link(live_link, persist_dir, readonly=True)
    _commit_snapshot(snapshot, injected=_utils_io.dir_fingerprint(live_link))
    _interrupt_link_swap(live_link, snapshot)

    def fail_swap(*_args: Path, **_kwargs: object) -> None:
        raise PermissionError("目标目录被占用")

    with monkeypatch.context() as filesystem:
        filesystem.setattr("app.utils.common.io.swap_in_dir", fail_swap)
        with pytest.raises(PermissionError, match="目标目录被占用"):
            _utils_io.recover_native_config(
                snapshot, live_link, expected_script_id="script-1"
            )

    assert snapshot.exists()
    assert snapshot.with_name(snapshot.name + ".ready.json").exists()
    assert (snapshot / "mxu-MaaEnd.json").read_text(encoding="utf-8") == "original"
    assert live_link.is_symlink() or live_link.is_junction()
    assert persist_dir.is_dir()

    assert (
        _utils_io.recover_native_config(
            snapshot, live_link, expected_script_id="script-1"
        )
        == "restored"
    )
    assert (live_link / "mxu-MaaEnd.json").read_text(encoding="utf-8") == "original"
    assert not snapshot.exists()


def test_link_swap_interrupted_after_install_before_mark(tmp_path: Path) -> None:
    target, link = tmp_path / "config", tmp_path / "link"
    snapshot, source = tmp_path / "Temp", tmp_path / "candidate"
    _write_config(target, "original")
    _write_config(snapshot, "original")
    _write_config(source, "injected")
    _create_dir_link(link, target, readonly=True)
    _commit_snapshot(snapshot, injected=None)
    _interrupt_link_swap(link, source, "new")
    assert _utils_io.recover_native_config(snapshot, link) == "restored"
    assert (link / "mxu-MaaEnd.json").read_text() == "original"


def test_link_swap_and_recovery_leave_unowned_neighbors(tmp_path: Path) -> None:
    target, link = tmp_path / "config", tmp_path / "link"
    snapshot, source = tmp_path / "Temp", tmp_path / "candidate"
    _write_config(target, "original")
    _write_config(snapshot, "original")
    _write_config(source, "injected")
    _create_dir_link(link, target, readonly=True)
    neighbors = [tmp_path / f"config.automas-{suffix}" for suffix in ("old", "new")]
    for path in neighbors:
        _write_config(path, "unrelated")
    _commit_snapshot(snapshot, injected=_utils_io.dir_fingerprint(source))
    _utils_io.swap_in_dir(source, link)
    assert _utils_io.recover_native_config(snapshot, link) == "restored"
    target.rename(tmp_path / "missing")
    with pytest.raises(OSError):
        _utils_io.swap_in_dir(source, link)
    for path in neighbors:
        assert (path / "mxu-MaaEnd.json").read_text() == "unrelated"


def test_link_swap_refuses_replaced_backup(tmp_path: Path) -> None:
    target, link = tmp_path / "config", tmp_path / "link"
    snapshot, source = tmp_path / "Temp", tmp_path / "candidate"
    _write_config(target, "original")
    _write_config(snapshot, "original")
    _write_config(source, "injected")
    _create_dir_link(link, target, readonly=True)
    _commit_snapshot(snapshot, injected=None)
    _interrupt_link_swap(link, source)
    old = tmp_path / "config.automas-swap" / "old"
    old.rename(tmp_path / "saved")
    _write_config(old, "original")  # 内容相同，目录身份不同。
    with pytest.raises(OSError, match="归属不明"):
        _utils_io.recover_native_config(snapshot, link)
    assert (old / "mxu-MaaEnd.json").read_text() == "original"
    assert snapshot.is_dir()
    assert not target.exists()


def test_link_swap_removes_readonly_files_in_replaced_target(tmp_path: Path) -> None:
    """目标目录含只读文件时，链接换入应能彻底清理事务目录而不遗留残留。"""

    target, link = tmp_path / "config", tmp_path / "link"
    source = tmp_path / "candidate"
    _write_config(target, "original")
    ro_file = target / "readonly.txt"
    ro_file.write_text("locked", encoding="utf-8")
    os.chmod(ro_file, 0o444)
    _write_config(source, "candidate")
    _create_dir_link(link, target, readonly=True)

    _utils_io.swap_in_dir(source, link)

    assert link.is_symlink() or link.is_junction()
    assert (link / "mxu-MaaEnd.json").read_text(encoding="utf-8") == "candidate"
    assert not (tmp_path / "config.automas-swap").exists()


def test_link_swap_retries_cleanly_after_interrupted_swap(tmp_path: Path) -> None:
    """链接换入在两次改名间中断后，直接重试 swap_in_dir 应能回收事务并完成换入。"""

    target, link = tmp_path / "config", tmp_path / "link"
    first_source = tmp_path / "first"
    second_source = tmp_path / "second"
    _write_config(target, "original")
    _write_config(first_source, "first")
    _write_config(second_source, "second")
    _create_dir_link(link, target, readonly=True)

    _interrupt_link_swap(link, first_source)
    assert not target.exists()

    _utils_io.swap_in_dir(second_source, link)

    assert link.is_symlink() or link.is_junction()
    assert target.is_dir()
    assert (link / "mxu-MaaEnd.json").read_text(encoding="utf-8") == "second"
    assert not (tmp_path / "config.automas-swap").exists()


def test_link_swap_keeps_owner_marker_when_cleanup_is_locked_and_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """清理事务目录遇到文件占用时应保留 owner.json 并抛错，占用解除后可正常重试回收。"""

    target, link = tmp_path / "config", tmp_path / "link"
    first_source = tmp_path / "first"
    second_source = tmp_path / "second"
    _write_config(target, "original")
    _write_config(first_source, "first")
    _write_config(second_source, "second")
    _create_dir_link(link, target, readonly=True)

    work = tmp_path / "config.automas-swap"
    marker = work / "owner.json"

    real_force_rmtree = _utils_io.force_rmtree

    def simulate_locked_cleanup(path: Path) -> None:
        if Path(path).name == "old":
            return  # 模拟 force_rmtree 重试耗尽只记警告、目录仍残留
        real_force_rmtree(path)

    with monkeypatch.context() as filesystem:
        filesystem.setattr("app.utils.common.io.force_rmtree", simulate_locked_cleanup)
        with pytest.raises(OSError, match="未能清空"):
            _utils_io.swap_in_dir(first_source, link)

    assert marker.is_file()
    assert (work / "old").is_dir()
    assert (link / "mxu-MaaEnd.json").read_text(encoding="utf-8") == "first"

    # 占用解除后再次换入，应凭完好的 owner.json 回收旧事务并完成新换入。
    _utils_io.swap_in_dir(second_source, link)
    assert link.is_symlink() or link.is_junction()
    assert (link / "mxu-MaaEnd.json").read_text(encoding="utf-8") == "second"
    assert not work.exists()


def test_link_swap_reclaims_empty_transaction_dir_but_rejects_nonempty_unmarked(
    tmp_path: Path,
) -> None:
    """marker 删除后 rmdir 失败留下的空事务目录可安全回收；非空缺 marker 则拒绝清理。"""

    target, link = tmp_path / "config", tmp_path / "link"
    source = tmp_path / "candidate"
    _write_config(target, "original")
    _write_config(source, "candidate")
    _create_dir_link(link, target, readonly=True)

    work = tmp_path / "config.automas-swap"
    work.mkdir()
    _utils_io.swap_in_dir(source, link)
    assert (link / "mxu-MaaEnd.json").read_text(encoding="utf-8") == "candidate"
    assert not work.exists()

    # 非空但缺少 owner.json 的目录必须拒绝清理并保留内容。
    stray = work / "stray.txt"
    work.mkdir()
    stray.write_text("keep", encoding="utf-8")
    with pytest.raises(OSError, match="缺少归属记录"):
        _utils_io.swap_in_dir(source, link)
    assert stray.read_text(encoding="utf-8") == "keep"


def test_link_swap_prep_interruption_leaves_fixed_entry_clean_for_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """准备阶段在发布固定事务入口前中断，原配置完好且下轮恢复与换入可正常重试。"""

    target, link = tmp_path / "config", tmp_path / "link"
    snapshot, source = tmp_path / "Temp", tmp_path / "candidate"
    _write_config(target, "original")
    _write_config(snapshot, "original")
    _write_config(source, "candidate")
    _create_dir_link(link, target, readonly=True)
    _commit_snapshot(snapshot, injected=None)

    work = tmp_path / "config.automas-swap"
    seen_staging: list[Path] = []
    real_copy_tree = _utils_io.copy_tree

    def abort_during_copy(src: Path, dst: Path, **kwargs: object) -> None:
        real_copy_tree(src, dst, **kwargs)
        seen_staging.append(Path(dst).parent)
        raise RuntimeError("hard crash during staging copy")

    # 同时屏蔽异常路径里的清理，模拟进程硬退出后 staging 残留磁盘的场景。
    with monkeypatch.context() as filesystem:
        filesystem.setattr("app.utils.common.io.copy_tree", abort_during_copy)
        filesystem.setattr("app.utils.common.io.force_rmtree", lambda _p: None)
        with pytest.raises(RuntimeError, match="hard crash during staging copy"):
            _utils_io.swap_in_dir(source, link)

    assert len(seen_staging) == 1
    assert seen_staging[0] != work
    assert seen_staging[0].is_dir()
    assert not work.exists()
    assert (link / "mxu-MaaEnd.json").read_text(encoding="utf-8") == "original"

    # 下轮恢复与换入不受未发布的 staging 残留阻塞，且仍以原配置正常执行。
    assert _utils_io.recover_native_config(snapshot, link) == "intact"
    _utils_io.swap_in_dir(source, link)
    assert link.is_symlink() or link.is_junction()
    assert (link / "mxu-MaaEnd.json").read_text(encoding="utf-8") == "candidate"
    assert not work.exists()


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
