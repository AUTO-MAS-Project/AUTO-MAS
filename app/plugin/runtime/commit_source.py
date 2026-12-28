"""按完整提交号读取求解所需的源码，不依赖安装目录外的 Git 命令。"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from contextlib import ExitStack
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from gitdb import LooseObjectDB
    from gitdb.pack import PackEntity

    _Stores = list[LooseObjectDB | PackEntity]

_read_lock = Lock()


def _objects(repo_root: Path) -> Path:
    git = repo_root / ".git"
    # 开发工作树的 .git 指向独立管理目录，objects 仍在公共仓库。
    if git.is_file():
        prefix, _, name = git.read_text(encoding="utf-8").strip().partition(": ")
        if prefix != "gitdir" or not name:
            raise ValueError("无效的 Git 工作树目录")
        git = repo_root / name
    common = git / "commondir"
    if common.is_file():
        git = git / common.read_text(encoding="utf-8").strip()
    return git / "objects"


def _object_dirs(objects: Path) -> Iterator[Path]:
    """共享克隆可以逐级借用对象，alternates 的相对路径以所在对象库为基准。"""
    pending = [objects]
    seen: set[Path] = set()
    while pending:
        directory = pending.pop().resolve()
        if directory in seen or not directory.is_dir():
            continue
        seen.add(directory)
        yield directory
        alternates = directory / "info/alternates"
        if alternates.is_file():
            paths = alternates.read_text(
                encoding="utf-8", errors="surrogateescape"
            ).splitlines()
            pending.extend(
                directory / p for p in reversed(paths) if p and not p.startswith("#")
            )


def _object(stores: _Stores, oid: bytes, kind: bytes) -> bytes:
    from gitdb.exc import BadObject

    for store in stores:
        try:
            stream = store.stream(oid)
            break
        except BadObject:
            continue
    else:
        raise BadObject(oid)
    if stream.type != kind:
        raise ValueError("Git 对象类型不匹配")
    data = stream.read()
    header = kind + b" " + str(len(data)).encode("ascii") + b"\0"
    if hashlib.sha1(header + data, usedforsecurity=False).digest() != oid:
        raise ValueError("Git 对象内容与提交不符")
    return data


def _entry(tree: bytes, name: bytes) -> bytes:
    # Git tree 条目为 mode SP name NUL 和 20 字节二进制对象名。
    pos = 0
    while pos < len(tree):
        end = tree.index(b"\0", pos)
        mode, entry = tree[pos:end].split(b" ", 1)
        pos = end + 21
        if entry == name:
            if mode not in (b"40000", b"100644", b"100755") or pos > len(tree):
                raise ValueError("无效的 Git 目录项")
            return tree[end + 1 : pos]
    raise FileNotFoundError(name)


def _read(stores: _Stores, commit: str, relative: Path | None) -> bytes:
    raw = _object(stores, bytes.fromhex(commit), b"commit")
    if relative is None:
        return raw
    tree = raw.split(b"\n", 1)[0]
    if not tree.startswith(b"tree ") or len(tree) != 45:
        raise ValueError("提交缺少有效的根目录")
    oid = bytes.fromhex(tree[5:].decode("ascii"))
    for part in relative.parts:
        oid = _entry(_object(stores, oid, b"tree"), part.encode("utf-8"))
    return _object(stores, oid, b"blob")


def read_commit(root: Path, commit: str, relative: Path | None = None) -> bytes:
    """未指定文件时只核验提交本身；缺失的远端提交由求解器按外部目标处理。"""
    from gitdb import LooseObjectDB
    from gitdb.exc import BadObject
    from gitdb.pack import PackEntity
    from gitdb.util import mman

    # gitdb 的 pack 映射在进程内共享。串行读取并显式关闭，避免 Windows 无法换入源码。
    try:
        objects = _objects(root)
        if not objects.is_dir():
            raise FileNotFoundError(objects)
        with _read_lock, ExitStack() as cleanup:
            cleanup.callback(mman.collect)
            stores: _Stores = []
            for directory in _object_dirs(objects):
                stores.append(LooseObjectDB(str(directory)))
                # PackedDB 将安装路径当作 glob。仅匹配文件名，且在读取包头前登记清理。
                for path in (directory / "pack").glob("pack-*.pack"):
                    pack = PackEntity(str(path))
                    cleanup.callback(pack.close)
                    stores.append(pack)
            return _read(stores, commit, relative)
    except FileNotFoundError:
        raise
    except BadObject as exc:
        if relative is None:
            raise FileNotFoundError(commit) from exc
        raise OSError("提交引用的 Git 对象缺失") from exc
    except Exception as exc:
        raise OSError(f"无法读取提交 {commit} 的源码") from exc
