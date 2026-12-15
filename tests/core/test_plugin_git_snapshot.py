"""暂存源码 Git 对象读取的错误边界。"""

import zlib
from io import BytesIO
from pathlib import Path

import pytest
from gitdb import GitDB
from gitdb.base import IStream

from app.plugin.git_snapshot import read_commit_file, verify_checkout_head


def _store(db: GitDB, kind: bytes, data: bytes) -> bytes:
    return db.store(IStream(kind, len(data), BytesIO(data))).binsha


@pytest.fixture
def checkout(tmp_path: Path) -> tuple[Path, bytes, bytes]:
    objects = tmp_path / ".git/objects"
    objects.mkdir(parents=True)
    db = GitDB(str(objects))
    blob = _store(db, b"blob", b"abc")
    tree = _store(db, b"tree", b"100644 version.txt\0" + blob)
    commit = _store(db, b"commit", b"tree " + tree.hex().encode() + b"\n")
    (tmp_path / ".git/HEAD").write_text(commit.hex() + "\n", encoding="ascii")
    return tmp_path, commit, blob


def test_verify_checkout_head_ignores_non_ref_line(checkout):
    root, commit, _ = checkout
    ref = "refs/heads/staged"
    (root / ".git/HEAD").write_text(f"ref: {ref}\n", encoding="ascii")
    (root / ".git/packed-refs").write_text(
        f"{'0' * 40} refs/heads/unrelated {ref}\n{commit.hex()} {ref}\n",
        encoding="ascii",
    )

    verify_checkout_head(root, commit.hex())


def test_verify_checkout_head_rejects_non_commit_object(checkout):
    root, _, blob = checkout
    (root / ".git/HEAD").write_text(blob.hex() + "\n", encoding="ascii")

    with pytest.raises(ValueError, match="对象的类型或大小无效"):
        verify_checkout_head(root, blob.hex())


def test_read_commit_file_rejects_corrupted_blob(checkout):
    root, commit, blob = checkout
    oid = blob.hex()
    path = root / ".git/objects" / oid[:2] / oid[2:]
    path.write_bytes(zlib.compress(b"blob 3\0xyz"))

    with pytest.raises(ValueError, match="对象与提交记录不匹配"):
        read_commit_file(root, Path("version.txt"), commit.hex())
