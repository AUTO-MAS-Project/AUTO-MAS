"""清理临时目录中残留的 PyInstaller 解压目录。"""

import os
import sys
import threading
from pathlib import Path

import pytest

from app.utils.common import temp_cleanup as _temp_cleanup
from app.utils.common.update_files import remove_tree

NOW = 2_000_000_000.0
STALE_AGE = 8 * 86400
FRESH_AGE = 2 * 86400


def _make_mei(root: Path, name: str, *, age: float) -> Path:
    directory = root / name
    directory.mkdir()
    (directory / "python312.dll").write_bytes(b"dll")
    (directory / "nested").mkdir()
    (directory / "nested" / "data.txt").write_text("data", encoding="utf-8")
    stamp = NOW - age
    os.utime(directory, (stamp, stamp))
    return directory


def test_cleanup_deletes_only_stale_mei_directories(tmp_path: Path) -> None:
    stale = _make_mei(tmp_path, "_MEI12345", age=STALE_AGE)
    recent = _make_mei(tmp_path, "_MEI67890", age=FRESH_AGE)
    other_dir = tmp_path / "other"
    other_dir.mkdir()
    (other_dir / "keep.txt").write_text("keep", encoding="utf-8")
    os.utime(other_dir, (NOW - STALE_AGE, NOW - STALE_AGE))
    other_file = tmp_path / "_MEIfile.txt"
    other_file.write_text("keep", encoding="utf-8")
    os.utime(other_file, (NOW - STALE_AGE, NOW - STALE_AGE))

    deleted = _temp_cleanup.cleanup_pyinstaller_temp(tmp_path, now=NOW)

    assert deleted == [stale]
    assert not stale.exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "_MEI67890",
        "_MEIfile.txt",
        "other",
    ]
    assert (recent / "nested" / "data.txt").read_text(encoding="utf-8") == "data"
    assert (other_dir / "keep.txt").read_text(encoding="utf-8") == "keep"
    assert other_file.read_text(encoding="utf-8") == "keep"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 文件占用语义")
def test_cleanup_skips_directory_in_use_as_a_whole(tmp_path: Path) -> None:
    stale = _make_mei(tmp_path, "_MEIbusy", age=STALE_AGE)

    with (stale / "python312.dll").open("rb"):
        deleted = _temp_cleanup.cleanup_pyinstaller_temp(tmp_path, now=NOW)
        assert deleted == []
        assert stale.is_dir()
        assert sorted(path.name for path in tmp_path.iterdir()) == ["_MEIbusy"]

    assert (stale / "python312.dll").read_bytes() == b"dll"
    assert (stale / "nested" / "data.txt").read_text(encoding="utf-8") == "data"


def test_cleanup_skips_directory_that_cannot_be_claimed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    busy = _make_mei(tmp_path, "_MEIbusy", age=STALE_AGE)

    def deny(source: Path, target: Path) -> None:
        raise PermissionError("目录仍在被使用")

    monkeypatch.setattr(_temp_cleanup, "replace_path", deny)

    deleted = _temp_cleanup.cleanup_pyinstaller_temp(tmp_path, now=NOW)

    assert deleted == []
    assert sorted(path.name for path in tmp_path.iterdir()) == ["_MEIbusy"]
    assert (busy / "nested" / "data.txt").read_text(encoding="utf-8") == "data"


def test_cleanup_failure_does_not_stop_other_directories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    failing = _make_mei(tmp_path, "_MEIfail", age=STALE_AGE)
    healthy = _make_mei(tmp_path, "_MEIok", age=STALE_AGE)

    def delete_until_failure(path: Path, *, missing_ok: bool = False) -> None:
        if Path(path).name.startswith("_MEIfail."):
            raise PermissionError("删除失败")
        remove_tree(path, missing_ok=missing_ok)

    monkeypatch.setattr(_temp_cleanup, "remove_tree", delete_until_failure)

    deleted = _temp_cleanup.cleanup_pyinstaller_temp(tmp_path, now=NOW)

    assert deleted == [healthy]
    assert not healthy.exists()
    assert not failing.exists()
    leftovers = [
        path for path in tmp_path.iterdir() if path.name.startswith("_MEIfail.")
    ]
    assert len(leftovers) == 1
    assert (leftovers[0] / "nested" / "data.txt").read_text(encoding="utf-8") == "data"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Junction 语义")
def test_cleanup_does_not_follow_junction_to_outside_temp(tmp_path: Path) -> None:
    import _winapi

    external = tmp_path / "external"
    external.mkdir()
    sentinel = external / "keep.txt"
    sentinel.write_text("keep", encoding="utf-8")

    temp_root = tmp_path / "temp"
    temp_root.mkdir()
    top_junction = temp_root / "_MEIlure"
    _winapi.CreateJunction(str(external), str(top_junction))
    nested = _make_mei(temp_root, "_MEInested", age=STALE_AGE)
    _winapi.CreateJunction(str(external), str(nested / "link"))

    deleted = _temp_cleanup.cleanup_pyinstaller_temp(temp_root, now=NOW)

    assert deleted == []
    assert os.path.isjunction(top_junction)
    assert nested.is_dir()
    assert sentinel.read_text(encoding="utf-8") == "keep"
    assert [path.name for path in external.iterdir()] == ["keep.txt"]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX 符号链接语义")
def test_cleanup_does_not_follow_symlink_to_outside_temp(tmp_path: Path) -> None:
    external = tmp_path / "external"
    external.mkdir()
    sentinel = external / "keep.txt"
    sentinel.write_text("keep", encoding="utf-8")

    temp_root = tmp_path / "temp"
    temp_root.mkdir()
    top_link = temp_root / "_MEIlink"
    top_link.symlink_to(external, target_is_directory=True)
    nested = _make_mei(temp_root, "_MEInested", age=STALE_AGE)
    (nested / "link").symlink_to(external, target_is_directory=True)

    deleted = _temp_cleanup.cleanup_pyinstaller_temp(temp_root, now=NOW)

    assert deleted == []
    assert top_link.is_symlink()
    assert nested.is_dir()
    assert sentinel.read_text(encoding="utf-8") == "keep"
    assert [path.name for path in external.iterdir()] == ["keep.txt"]


def test_partial_cleanup_retries_quarantine_without_waiting_retention(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _make_mei(tmp_path, "_MEIretry", age=STALE_AGE)
    removed_paths: list[Path] = []
    real_remove_tree = remove_tree

    def fail_first(path: Path, *, missing_ok: bool = False) -> None:
        removed_paths.append(Path(path))
        if len(removed_paths) == 1:
            # 模拟删到一半失败：已删掉部分文件并刷新了目录 mtime，目录看起来像新目录
            (path / "python312.dll").unlink()
            os.utime(path, (NOW, NOW))
            raise PermissionError("暂时失败")
        real_remove_tree(path, missing_ok=missing_ok)

    monkeypatch.setattr(_temp_cleanup, "remove_tree", fail_first)

    assert _temp_cleanup.cleanup_pyinstaller_temp(tmp_path, now=NOW) == []
    leftovers = list(tmp_path.iterdir())
    assert len(leftovers) == 1
    leftover = leftovers[0]
    assert leftover.name.startswith("_MEIretry.cleanup-")
    assert not (leftover / "python312.dll").exists()
    assert leftover.stat().st_mtime == NOW

    deleted = _temp_cleanup.cleanup_pyinstaller_temp(tmp_path, now=NOW)

    assert deleted == [leftover]
    assert removed_paths[1] == leftover
    assert list(tmp_path.iterdir()) == []


def test_background_cleanup_start_swallows_unexpected_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    called = threading.Event()

    def boom(root: Path, *, max_age_days: int = 7) -> list[Path]:
        called.set()
        raise RuntimeError("boom")

    monkeypatch.setattr(_temp_cleanup, "cleanup_pyinstaller_temp", boom)

    thread = _temp_cleanup.start_pyinstaller_temp_cleanup(tmp_path)
    thread.join(timeout=5)

    assert called.is_set()
    assert not thread.is_alive()


def test_missing_temp_root_is_ignored(tmp_path: Path) -> None:
    assert _temp_cleanup.cleanup_pyinstaller_temp(tmp_path / "absent") == []
