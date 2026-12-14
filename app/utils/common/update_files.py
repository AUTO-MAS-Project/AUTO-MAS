#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team

#   This file is part of AUTO-MAS.

#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of
#   the License, or (at your option) any later version.

#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty
#   of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See
#   the GNU Affero General Public License for more details.

#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.

#   Contact: DLmaster_361@163.com

"""更新流程共用的文件校验、替换与目录锁，不持有游戏更新策略。"""

from __future__ import annotations

import asyncio
import errno
import hashlib
import os
import shutil
import stat
import sys
from collections.abc import Callable, Iterator
from contextlib import suppress
from pathlib import Path
from typing import Literal

if sys.platform == "win32":
    import ctypes

    _get_file_attributes = ctypes.WinDLL(
        "kernel32", use_last_error=True
    ).GetFileAttributesW
    _get_file_attributes.argtypes = [ctypes.c_wchar_p]
    _get_file_attributes.restype = ctypes.c_uint32

FsPath = str | os.PathLike[str]
_LinkKind = Literal["symlink", "junction", "reparse"]

_LONG_PATH_THRESHOLD = 259
_directory_locks: dict[str, asyncio.Lock] = {}


def native_path(path: FsPath, *, force: bool = False) -> str:
    """将 Windows 长路径转换为支持扩展长度的本机路径，保留其他路径原样。

    force=True 时也转换较短的 Windows 路径，供子文件路径可能超长的目录树使用。

    已经带扩展前缀的路径原样返回，其余路径先规范化再判断长度。
    """
    text = os.fspath(path)
    if sys.platform != "win32" or text.startswith("\\\\?\\"):
        return text
    absolute = os.path.abspath(text)
    if not force and len(absolute) < _LONG_PATH_THRESHOLD:
        return absolute
    if absolute.startswith("\\\\"):
        return "\\\\?\\UNC\\" + absolute.lstrip("\\\\")
    return "\\\\?\\" + absolute


class UnsafeLinkError(OSError):
    """遇到被策略禁止的符号链接、Windows Junction 或未知重解析点。"""


def lstat_path(path: FsPath) -> os.stat_result:
    """读取入口本身的状态，保留文件系统异常。"""
    return os.lstat(native_path(path, force=True))


def _link_kind(path: str, info: os.stat_result) -> _LinkKind | None:
    if stat.S_ISLNK(info.st_mode):
        return "symlink"
    if sys.platform == "win32":
        tag = getattr(info, "st_reparse_tag", 0)
        if tag == stat.IO_REPARSE_TAG_MOUNT_POINT:
            return "junction"
        # lstat 可能跟随非名称代理重解析点。Win32 属性读取检查入口本身。
        attributes = getattr(info, "st_file_attributes", 0)
        # GetFileAttributesW 不支持 UNC 共享根；共享根不是可替换的目录入口。
        if not (path[:8].upper() == "\\\\?\\UNC\\" and len(Path(path).parts) == 1):
            attributes = _get_file_attributes(path)
            if attributes == 0xFFFFFFFF:
                raise ctypes.WinError(ctypes.get_last_error())
        if tag or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return "reparse"
    return None


def is_link_or_reparse(path: FsPath) -> bool:
    """检查入口是否为符号链接、Junction 或其他重解析点。"""
    path = native_path(path, force=True)
    return _link_kind(path, lstat_path(path)) is not None


def _unsafe_link(path: FsPath) -> UnsafeLinkError:
    return UnsafeLinkError(errno.ELOOP, "路径包含符号链接或重解析点", os.fspath(path))


def _reject_path_links(path: Path, *, root: Path | None = None) -> None:
    components = [*reversed(path.parents), path]
    if root is not None:
        components = components[components.index(root) :]
    for component in components:
        try:
            if is_link_or_reparse(component):
                raise _unsafe_link(component)
        except FileNotFoundError:
            break


def _scan_tree(root: Path) -> Iterator[tuple[Path, os.stat_result, _LinkKind | None]]:
    pending = [Path(".")]
    while pending:
        directory = pending.pop()
        current = root if directory == Path(".") else root / directory
        if directory != Path("."):
            current_info = lstat_path(current)
            if _link_kind(str(current), current_info) is not None:
                raise _unsafe_link(current)
            if not stat.S_ISDIR(current_info.st_mode):
                raise NotADirectoryError(errno.ENOTDIR, "不是目录", str(current))
        with os.scandir(current) as entries:
            for entry in entries:
                child = directory / entry.name
                info = lstat_path(entry.path)
                kind = _link_kind(entry.path, info)
                yield child, info, kind
                if kind is None and stat.S_ISDIR(info.st_mode):
                    pending.append(child)


def iter_tree(root: FsPath) -> Iterator[tuple[Path, os.stat_result]]:
    """枚举目录树相对路径与入口状态，产出链接但不遍历其目标。"""
    path = native_path(root, force=True)
    info = lstat_path(path)
    if _link_kind(path, info) is not None:
        raise _unsafe_link(root)
    if not stat.S_ISDIR(info.st_mode):
        raise NotADirectoryError(errno.ENOTDIR, "不是目录", os.fspath(root))
    for relative, info, _ in _scan_tree(Path(path)):
        yield relative, info


def _clear_windows_readonly(path: str, info: os.stat_result) -> bool:
    if (
        sys.platform == "win32"
        and getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_READONLY
        and (stat.S_ISDIR(info.st_mode) or info.st_nlink <= 1)
    ):
        os.chmod(path, info.st_mode | stat.S_IWRITE)
        return True
    return False


def _resolve_existing_physical(path: Path) -> Path:
    """解析路径的最深已存在祖先，再拼回未创建后缀，用于识别映射盘/别名自复制。"""
    current = _logical_path(os.path.abspath(path))
    tail: list[str] = []
    while True:
        native = native_path(current, force=True)
        if os.path.lexists(native):
            resolved = _logical_path(str(Path(native).resolve()))
            for part in reversed(tail):
                resolved = resolved / part
            return resolved
        parent = current.parent
        if parent == current:
            return _logical_path(os.path.abspath(path))
        tail.append(current.name)
        current = parent


def copy_tree(
    source: FsPath,
    target: FsPath,
    *,
    dirs_exist_ok: bool = False,
    links: Literal["reject", "preserve", "follow"] = "reject",
    boundary: FsPath | None = None,
) -> None:
    """复制目录树及元数据，按调用方选择处理链接。

    ``boundary`` 指定受管目标根：设置后仅校验 ``boundary`` 至 ``target`` 的
    受管路径段，不拒绝用户安装目录上游的系统/挂载点 Junction；未设置时仅
    校验 ``target`` 本身及其子项。
    """
    src = Path(native_path(source, force=True))
    dst = Path(native_path(target, force=True))

    def copy_file(source_file: str, target_file: str) -> str:
        if dirs_exist_ok and sys.platform == "win32":
            with suppress(FileNotFoundError):
                _clear_windows_readonly(target_file, os.stat(target_file))
        return shutil.copy2(source_file, target_file)

    if links == "follow":
        shutil.copytree(src, dst, copy_function=copy_file, dirs_exist_ok=dirs_exist_ok)
        return

    logical_dst = _logical_path(os.path.abspath(target))
    if boundary is not None:
        logical_boundary = _logical_path(os.path.abspath(boundary))
        if not logical_dst.is_relative_to(logical_boundary):
            raise ValueError(f"目标路径越出受管边界: {target}")
        _reject_path_links(logical_dst, root=logical_boundary)
    else:
        _reject_path_links(logical_dst)

    root_info = lstat_path(src)
    root_kind = _link_kind(str(src), root_info)

    def preserve_link(origin: Path, destination: Path, info: os.stat_result) -> None:
        os.symlink(
            os.readlink(origin),
            destination,
            target_is_directory=bool(
                getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_DIRECTORY
            ),
        )

    if root_kind is not None:
        if links != "preserve" or root_kind != "symlink":
            raise _unsafe_link(source)
        dst.parent.mkdir(parents=True, exist_ok=True)
        preserve_link(src, dst, root_info)
        return
    if not stat.S_ISDIR(root_info.st_mode):
        raise NotADirectoryError(errno.ENOTDIR, "不是目录", os.fspath(source))
    resolved_src = _resolve_existing_physical(Path(source))
    resolved_dst = _resolve_existing_physical(Path(target))
    try:
        inside_self = os.path.commonpath(
            [
                os.path.normcase(str(resolved_src)),
                os.path.normcase(str(resolved_dst)),
            ]
        ) == os.path.normcase(str(resolved_src))
    except ValueError:
        inside_self = False
    if inside_self:
        raise ValueError(f"不能把目录复制到自身或子目录: {target}")
    dst.mkdir(parents=True, exist_ok=dirs_exist_ok)
    directories = [Path(".")]
    for relative, info, kind in _scan_tree(src):
        origin, destination = src / relative, dst / relative
        with suppress(FileNotFoundError):
            existing = lstat_path(destination)
            if _link_kind(str(destination), existing) is not None:
                raise _unsafe_link(destination)
            if not stat.S_ISDIR(info.st_mode) and stat.S_ISDIR(existing.st_mode):
                raise IsADirectoryError(errno.EISDIR, "目标是目录", str(destination))
        if kind is not None:
            if links != "preserve" or kind != "symlink":
                raise _unsafe_link(origin)
            preserve_link(origin, destination, info)
        elif stat.S_ISDIR(info.st_mode):
            destination.mkdir(exist_ok=dirs_exist_ok)
            directories.append(relative)
        else:
            copy_file(str(origin), str(destination))
    for relative in reversed(directories):
        shutil.copystat(src / relative, dst / relative)


def _remove_entry(
    path: str,
    *,
    action: Callable[[str], None],
    kind: _LinkKind | None,
) -> None:
    try:
        action(path)
    except PermissionError as error:
        if (
            sys.platform != "win32"
            or kind is not None
            or getattr(error, "winerror", None) in (32, 33)
        ):
            raise
        info = lstat_path(path)
        if _link_kind(path, info) is not None or not _clear_windows_readonly(
            path, info
        ):
            raise
        action(path)


def remove_tree(path: FsPath, *, missing_ok: bool = False) -> None:
    """严格删除目录树；链接和 Junction 只移除入口，未知重解析点保留。"""
    root = native_path(path, force=True)
    try:
        info = lstat_path(root)
        kind = _link_kind(root, info)
    except FileNotFoundError:
        if missing_ok:
            return
        raise
    if kind == "reparse":
        raise _unsafe_link(path)
    if kind is not None:
        _remove_entry(
            root, action=os.unlink if kind == "symlink" else os.rmdir, kind=kind
        )
        return
    if not stat.S_ISDIR(info.st_mode):
        raise NotADirectoryError(errno.ENOTDIR, "不是目录", os.fspath(path))

    root_path = Path(root)
    directories = [root]
    first_error: OSError | None = None
    for relative, child_info, child_kind in _scan_tree(root_path):
        child = str(root_path / relative)
        if child_kind == "reparse":
            raise _unsafe_link(child)
        if child_kind is None and stat.S_ISDIR(child_info.st_mode):
            directories.append(child)
        else:
            try:
                _remove_entry(
                    child,
                    action=os.rmdir if child_kind == "junction" else os.unlink,
                    kind=child_kind,
                )
            except OSError as error:
                # 让重试只需处理尚未释放的条目，同时保留原始失败。
                if first_error is None:
                    first_error = error
    if first_error is not None:
        raise first_error
    for directory in reversed(directories):
        _remove_entry(directory, action=os.rmdir, kind=None)


def replace_path(source: FsPath, target: FsPath) -> None:
    """使用本机长路径原子替换目录或文件。"""
    Path(native_path(source, force=True)).replace(native_path(target, force=True))


def file_size(path: str | Path) -> int:
    """读取文件大小，无法读取时返回 -1。"""
    try:
        return os.stat(native_path(path)).st_size
    except OSError:
        return -1


def file_md5(path: str | Path) -> str:
    """读取完整文件并返回小写 MD5；大文件由调用方在线程中执行。"""
    with open(native_path(path), "rb") as handle:
        return hashlib.file_digest(handle, "md5").hexdigest()


async def file_matches(
    path: str | Path,
    *,
    size: int,
    md5: str | None = None,
    actual_md5: str | None = None,
) -> bool:
    """先核对大小，再核对 MD5；可复用下载过程中已计算的摘要。

    md5 为 None 时只核对大小；读取摘要失败时仍抛 OSError，由调用方处理。
    """
    if file_size(path) != size:
        return False
    if md5 is None:
        return True
    if actual_md5 is None:
        actual_md5 = await asyncio.to_thread(file_md5, path)
    return actual_md5 == md5


def replace_file(
    source: str | Path, target: str | Path, *, clear_readonly: bool = False
) -> None:
    """将已就绪的源文件原子替换到目标，缺少父目录时创建后重试。

    clear_readonly 用于允许覆盖带只读属性的目标；校验、线程调度与取消由调用方负责。
    """
    target_path = native_path(target, force=True)
    if clear_readonly and os.path.exists(target_path):
        with suppress(OSError):
            os.chmod(target_path, stat.S_IWRITE)
    try:
        replace_path(source, target)
    except FileNotFoundError:
        os.makedirs(native_path(Path(target).parent, force=True), exist_ok=True)
        replace_path(source, target)


def directory_lock(directory: str | Path) -> asyncio.Lock:
    """按规范化绝对路径取进程内锁，是否等待由调用方决定。"""
    key = os.path.normcase(os.path.abspath(directory))
    lock = _directory_locks.get(key)
    if lock is None:
        lock = _directory_locks[key] = asyncio.Lock()
    return lock


def _logical_path(path: str) -> Path:
    if sys.platform == "win32":
        if path[:8].upper() == "\\\\?\\UNC\\":
            path = "\\\\" + path[8:]
        elif path.startswith("\\\\?\\"):
            path = path[4:]
    return Path(path)


def resolve_within(
    root: str | Path,
    relative: str | Path,
    *,
    resolve_links: bool = True,
    reject_links: bool = False,
) -> Path:
    """解析根目录内的路径，越界时抛 ValueError。

    resolve_links 核对并返回实际路径；关闭时只核对规范化的路径字符串。
    reject_links 用于不允许符号链接或 Windows 重解析点的调用方。
    清单路径的格式校验与业务异常转换由调用方负责。
    """
    anchor = _logical_path(os.path.abspath(root))
    target = Path(os.path.abspath(anchor / relative))
    target = _logical_path(str(target))
    if reject_links:
        if not target.is_relative_to(anchor):
            raise ValueError(f"路径越出根目录: {relative!r}")
        try:
            _reject_path_links(target, root=anchor)
        except UnsafeLinkError as error:
            raise ValueError(f"路径经过符号链接或重解析点: {relative!r}") from error
    if resolve_links:
        anchor = _logical_path(str(Path(native_path(anchor, force=True)).resolve()))
        target = _logical_path(str(Path(native_path(target, force=True)).resolve()))
    anchor_key = os.path.normcase(str(anchor))
    target_key = os.path.normcase(str(target))
    try:
        inside = os.path.commonpath([anchor_key, target_key]) == anchor_key
    except ValueError as error:
        raise ValueError(f"无法判定路径归属: {relative!r}") from error
    if not inside:
        raise ValueError(f"路径越出根目录: {relative!r}")
    return target
