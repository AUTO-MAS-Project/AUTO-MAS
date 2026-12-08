"""通用目录删除原语 `force_rmtree` 的纯逻辑回归测试

脚本配置目录里可能带脚本自己的版本库，git 在 Windows 上会把 `.git/objects/pack/*`
标记为只读；`shutil.rmtree(..., ignore_errors=True)` 删不掉这类文件且静默跳过，
残留文件随后会让 `copytree(..., dirs_exist_ok=True)` 覆盖时抛 `PermissionError`，
配置既没复原、任务也被记成异常。
"""

import os
import stat
import sys
from pathlib import Path

import pytest

from app.utils import io as _utils_io
from app.utils.common.update_files import (
    UnsafeLinkError,
    copy_tree,
    iter_tree,
    native_path,
    remove_tree,
)


def _write_readonly(path: Path) -> None:
    """按 git 的做法把文件标成只读（Windows 上即 FILE_ATTRIBUTE_READONLY）。"""

    path.write_bytes(b"PACK")
    os.chmod(path, stat.S_IREAD)


def test_replace_dir_overwrites_readonly_target(tmp_path: Path) -> None:
    """目标目录带只读文件时也能整体换成源内容，不留 `.tmp` 残留。"""

    src = tmp_path / "src"
    src.mkdir()
    dst = tmp_path / "configs"
    (dst / ".git" / "objects" / "pack").mkdir(parents=True)
    _write_readonly(dst / ".git" / "objects" / "pack" / "pack-aabb.pack")
    (dst / "user.json").write_text('{"a": 999}', encoding="utf-8")
    (src / "user.json").write_text('{"a": 1}', encoding="utf-8")

    _utils_io.replace_dir(src, dst)

    assert (dst / "user.json").read_text(encoding="utf-8") == '{"a": 1}'
    assert not (tmp_path / "configs.tmp").exists()


def test_replace_dir_restores_when_target_still_held(tmp_path: Path) -> None:
    """目标有文件被占用时不再停在半删状态：删掉的部分会被就地补回。"""

    src = tmp_path / "src"
    dst = tmp_path / "configs"
    src.mkdir()
    (src / "user.json").write_text('{"a": 1}', encoding="utf-8")
    dst.mkdir()
    (dst / "user.json").write_text('{"a": 999}', encoding="utf-8")
    (dst / "held.bin").write_bytes(b"x" * 64)

    with (dst / "held.bin").open("rb"):
        _utils_io.replace_dir(src, dst)

        # 关键断言：不是「删了一半、备份一个没拷回」
        assert (dst / "user.json").exists()
        assert (dst / "user.json").read_text(encoding="utf-8") == '{"a": 1}'


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 长路径与 Junction 边界")
def test_force_rmtree_removes_deep_readonly_pack_without_following_junction(
    tmp_path: Path,
) -> None:
    import _winapi

    root = tmp_path / ("deep-root-" + "a" * 50)
    pack = (
        root
        / ("segment-" + "b" * 70)
        / ("segment-" + "c" * 70)
        / ".git"
        / "objects"
        / "pack"
    )
    os.makedirs(native_path(pack, force=True))
    index = native_path(pack / "pack-test.idx", force=True)
    with open(index, "wb") as file:
        file.write(b"pack index")
    os.chmod(index, stat.S_IREAD)
    assert len(str(pack / "pack-test.idx")) > 260

    external = tmp_path / "external"
    external.mkdir()
    sentinel = external / "keep.txt"
    sentinel.write_bytes(b"keep")
    junction = tmp_path / "junction"
    _winapi.CreateJunction(str(external), str(junction))
    junction_path = native_path(root / junction.name, force=True)
    os.replace(junction, junction_path)
    assert os.path.isjunction(junction_path)
    paths = {path for path, _ in iter_tree(root)}
    assert Path(junction.name) in paths
    assert Path(junction.name, sentinel.name) not in paths
    with pytest.raises(UnsafeLinkError):
        copy_tree(pack, root / junction.name / "unsafe-copy")

    copied = root / "copied-pack"
    os.mkdir(native_path(copied, force=True))
    copied_index = Path(native_path(copied / "pack-test.idx", force=True))
    copied_index.write_bytes(b"old index")
    copied_index.chmod(stat.S_IREAD)
    copy_tree(pack, copied, dirs_exist_ok=True)
    assert copied_index.read_bytes() == b"pack index"

    _utils_io.force_rmtree(root)

    assert not os.path.lexists(native_path(root, force=True))
    assert sentinel.read_bytes() == b"keep"
    assert list(external.iterdir()) == [sentinel]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 只读硬链接属性")
def test_remove_tree_does_not_clear_readonly_on_external_hardlink(
    tmp_path: Path,
) -> None:
    target = tmp_path / "target"
    target.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"shared")
    linked = target / "linked.txt"
    os.link(outside, linked)
    os.chmod(outside, stat.S_IREAD)
    try:
        with pytest.raises(PermissionError):
            remove_tree(target)
        assert os.stat(outside).st_file_attributes & stat.FILE_ATTRIBUTE_READONLY
    finally:
        os.chmod(outside, stat.S_IWRITE)
        remove_tree(target, missing_ok=True)
