"""Windows 配置恢复遇到占用文件时必须报告失败。"""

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


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 文件占用语义")
def test_replace_dir_rejects_target_still_held(tmp_path: Path) -> None:
    """目标未清空时不能复制新配置并假装替换成功。"""

    src = tmp_path / "src"
    dst = tmp_path / "configs"
    src.mkdir()
    (src / "user.json").write_text('{"a": 1}', encoding="utf-8")
    dst.mkdir()
    (dst / "user.json").write_text('{"a": 999}', encoding="utf-8")
    (dst / "held.bin").write_bytes(b"x" * 64)

    with (dst / "held.bin").open("rb"):
        with pytest.raises(OSError, match="目标目录未能清空"):
            _utils_io.replace_dir(src, dst)

    assert (dst / "held.bin").exists()
    assert not (dst / "user.json").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 长路径及只读属性")
def test_force_rmtree_removes_deep_readonly_pack_without_following_junction(
    tmp_path: Path,
) -> None:
    import _winapi

    root = tmp_path / "script"
    for _ in range(5):
        root /= "deep-" + "x" * 50
    pack = root / ".git" / "objects" / "pack"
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
    # CreateJunction 接收常规短路径，先在同卷创建再搬到深目录。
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
    root = tmp_path / "script"
    root.mkdir()
    original = tmp_path / "original.idx"
    original.write_bytes(b"pack index")
    link = root / original.name
    os.link(original, link)
    original.chmod(stat.S_IREAD)
    try:
        with pytest.raises(PermissionError):
            remove_tree(root)
        assert original.stat().st_file_attributes & stat.FILE_ATTRIBUTE_READONLY
        assert os.path.samefile(link, original)
    finally:
        original.chmod(stat.S_IWRITE)
