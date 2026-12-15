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


@pytest.mark.parametrize("use_pending_injected", [False, True])
def test_recover_native_config_after_interrupted_swap_restores_and_keeps_link(
    tmp_path: Path, use_pending_injected: bool
) -> None:
    """两次改名之间中断导致链接暂时悬空时，应取回真实备份、恢复原始配置并保持链接可访问。"""

    persist_dir = tmp_path / "persist" / "config"
    backup_dir = tmp_path / "persist" / "config.automas-old"
    staging_dir = tmp_path / "persist" / "config.automas-new"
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

    # 模拟 swap_in_dir 第一次改名后中断：真实目录已移至 .automas-old，链接暂时悬空。
    os.replace(persist_dir, backup_dir)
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
    assert not backup_dir.exists()
    assert not staging_dir.exists()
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
        if Path(src).name == "config.automas-new" and Path(dst).name == "config":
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
    backup_dir = tmp_path / "persist" / "config.automas-old"
    app_dir = tmp_path / "app"
    app_dir.mkdir(parents=True, exist_ok=True)
    live_link = app_dir / "config"
    snapshot = tmp_path / "Temp"

    _write_config(snapshot, "original")
    _write_config(persist_dir, "injected")
    _create_dir_link(live_link, persist_dir, readonly=True)
    _commit_snapshot(snapshot, injected=_utils_io.dir_fingerprint(live_link))
    os.replace(persist_dir, backup_dir)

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


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
