"""Read pinned metadata from a managed Git checkout without invoking Git."""

from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path

from gitdb import GitDB
from gitdb.exc import BadObject

_SHA = re.compile(r"[0-9a-f]{40}")
_BRANCH_REF = re.compile(r"refs/heads/[A-Za-z0-9._/-]+")
_MAX_METADATA_BYTES = 4 * 1024 * 1024


def _read_object(db: GitDB, oid: bytes, kind: bytes) -> bytes:
    try:
        stream = db.stream(oid)
        if stream.type != kind or stream.size > _MAX_METADATA_BYTES:
            raise ValueError("Git 元数据对象的类型或大小无效")
        data = stream.read(stream.size)
    except BadObject as exc:
        raise ValueError("Git 元数据对象不存在") from exc
    header = kind + b" " + str(len(data)).encode("ascii") + b"\0"
    if (
        len(data) != stream.size
        or hashlib.sha1(header + data, usedforsecurity=False).digest() != oid
    ):
        raise ValueError("Git 元数据对象与提交记录不匹配")
    return data


def _commit_tree(db: GitDB, commit: str) -> bytes:
    if not _SHA.fullmatch(commit):
        raise ValueError("提交 SHA 无效")
    data = _read_object(db, bytes.fromhex(commit), b"commit")
    first = data.split(b"\n", 1)[0]
    if not re.fullmatch(rb"tree [0-9a-f]{40}", first):
        raise ValueError("Git 提交缺少目录树")
    return bytes.fromhex(first[5:].decode("ascii"))


def verify_checkout_head(root: Path, commit: str) -> None:
    """Runtime 使用独立 .git 目录。开发者的 linked worktree 沿用原 Git 接口。"""
    git_dir = root / ".git"
    if not git_dir.is_dir():
        checkout, head = subprocess.check_output(
            ["git", "-C", str(root), "rev-parse", "--show-toplevel", "HEAD"],
            stderr=subprocess.DEVNULL,
            encoding="utf-8",
        ).splitlines()
        if Path(checkout).resolve() != root.resolve() or head != commit:
            raise ValueError("暂存源码的 HEAD 不匹配")
        return
    head = (git_dir / "HEAD").read_text(encoding="ascii").strip()
    if head.startswith("ref: "):
        ref = head[5:]
        if not _BRANCH_REF.fullmatch(ref) or any(
            part in {"", ".", ".."} for part in ref.split("/")
        ):
            raise ValueError("暂存源码的 HEAD 引用无效")
        try:
            head = (git_dir / ref).read_text(encoding="ascii").strip()
        except FileNotFoundError:
            try:
                packed_refs = (git_dir / "packed-refs").read_text(encoding="ascii")
            except FileNotFoundError as exc:
                raise ValueError("暂存源码的 HEAD 引用不存在") from exc
            head = next(
                (
                    line[:40]
                    for line in packed_refs.splitlines()
                    if re.fullmatch(r"[0-9a-f]{40} " + re.escape(ref), line)
                ),
                "",
            )
    if head != commit:
        raise ValueError("暂存源码的 HEAD 不匹配")
    _commit_tree(GitDB(str(git_dir / "objects")), commit)


def read_commit_file(root: Path, relative: Path, commit: str) -> bytes:
    """从指定提交读取普通文件；暂存工作区后来被改写的内容不会进入预检。"""
    git_dir = root / ".git"
    if not git_dir.is_dir():
        return subprocess.check_output(
            ["git", "-C", str(root), "show", f"{commit}:{relative.as_posix()}"],
            stderr=subprocess.DEVNULL,
        )
    db = GitDB(str(git_dir / "objects"))
    oid = _commit_tree(db, commit)
    for index, part in enumerate(relative.parts):
        tree = _read_object(db, oid, b"tree")
        last = index == len(relative.parts) - 1
        wanted = part.encode("utf-8")
        while tree:
            header, separator, rest = tree.partition(b"\0")
            if not separator or len(rest) < 20:
                raise ValueError("Git 目录树损坏")
            mode, name = header.split(b" ", 1)
            oid, tree = rest[:20], rest[20:]
            if name != wanted:
                continue
            if last and mode in {b"100644", b"100755"}:
                return _read_object(db, oid, b"blob")
            if last or mode != b"40000":
                raise ValueError("Git 元数据路径的类型无效")
            break
        else:
            raise FileNotFoundError(relative)
    raise FileNotFoundError(relative)
