"""脚本原生配置快照的崩溃恢复与用户改动保护

任务中途崩溃后, 上次留下的快照必须在下次任务开始时被处置: 该恢复的恢复,
但用户如果已经手动改过原生配置, 绝不能拿旧快照盖回去。
"""

import json
import os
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


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))


def test_native_file_long_path_and_digest_mismatch(tmp_path: Path) -> None:
    import hashlib

    from app.utils.common.update_files import native_path

    folder = tmp_path.joinpath(*(["nested-directory"] * 16))
    source = folder / "original.ini"
    target = folder / "saved.ini"
    payload = bytes(range(256)) * 8193
    Path(native_path(folder, force=True)).mkdir(parents=True)
    Path(native_path(source, force=True)).write_bytes(payload)
    digest = _utils_io.copy_native_file(source, target)
    assert digest == "file:" + hashlib.sha256(payload).hexdigest()
    Path(native_path(source, force=True)).write_bytes(b"changed")
    with pytest.raises(ValueError, match="摘要不匹配"):
        _utils_io.copy_native_file(source, target, expected=digest)
    assert Path(native_path(target, force=True)).read_bytes() == payload
