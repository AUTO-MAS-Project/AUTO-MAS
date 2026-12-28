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

"""模拟器层面的游戏客户端 APK 更新公共原语。

模块只提供与具体游戏无关的能力：通过 adb 读取/安装客户端、
流式下载安装包、按 HTTP Range 读取远端安装包的版本号。各专项（MAA / SRC 等）
与 MaaFW 特调（M9A）自行对接各自游戏的版本接口与下载入口后调用本模块完成
"检查版本 → 下载 → 安装"的编排。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import shutil
import struct
import zipfile
import zlib
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack, contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from functools import partial
from pathlib import Path

import aiofiles
import httpx

from app.utils import ProcessRunner, get_logger

logger = get_logger("游戏 APK 更新")

APK_MIN_BYTES = 64 * 1024 * 1024
"""安装包体积下限，低于此值判定为下载到错误内容（如跳转页 HTML）"""

_VERSION_NAME_RE = re.compile(r"versionName=([\w.\-]+)")
_VERSION_CODE_RE = re.compile(r"versionCode=(\d+)")
_INSTALL_FAILURE_RE = re.compile(r"Failure \[([^\]:\s]+)[^\]]*\]")
"""``adb install`` 的失败行，取原因码，如 ``INSTALL_FAILED_VERSION_DOWNGRADE``"""

_ZIP_EOCD_SIGNATURE = b"PK\x05\x06"
_ZIP64_LOCATOR_SIGNATURE = b"PK\x06\x07"
_ZIP64_EOCD_SIGNATURE = b"PK\x06\x06"
_ZIP_CENTRAL_SIGNATURE = b"PK\x01\x02"
_ZIP_LOCAL_SIGNATURE = b"PK\x03\x04"
_ZIP_EOCD_MAX_TAIL = 22 + 0xFFFF
"""ZIP 目录尾记录（22 字节）加最长注释，目录尾一定落在文件末尾这么多字节里"""
_MANIFEST_ENTRY = "AndroidManifest.xml"
_MANIFEST_MAX_BYTES = 8 * 1024 * 1024
"""清单文件（压缩前后）的体积上限；超过就不是正常的清单，不读"""
_CENTRAL_DIRECTORY_MAX_BYTES = 32 * 1024 * 1024
"""中央目录体积上限；大型游戏安装包实测不到 1 MB"""

# 二进制 AXML 的块类型与 android 属性的资源 ID（framework 固定值）
_AXML_STRING_POOL = 0x0001
_AXML_RESOURCE_MAP = 0x0180
_AXML_START_ELEMENT = 0x0102
_AXML_TYPE_STRING = 0x03
_ANDROID_ATTR_NAMES = {
    0x0101021B: "versionCode",
    0x0101021C: "versionName",
}


#: 当前任务上下文里接管 adb 的通道（``await runner(*args, timeout=…)`` → ``(返回码, 输出)``）。
#: ModAVD 实例上由调用方用 :func:`adb_runner_scope` 设成 ``modavd adb``（ModAVD 的私有 server）的通道：脚本用的
#: 5037 会和雷电 / MuMu 自带的旧版 adb 互杀。没设时（雷电 / MuMu）照旧按 ``adb_path`` +
#: ``adb_address`` 执行。ContextVar 按 asyncio 任务隔离，不会串到别的任务。
_ADB_RUNNER: ContextVar[Callable[..., Awaitable[tuple[int, str]]] | None] = ContextVar(
    "game_apk_adb_runner", default=None
)


@contextmanager
def adb_runner_scope(runner: Callable[..., Awaitable[tuple[int, str]]] | None):
    """在这段上下文里让本模块的 adb 命令改走 ``runner``；``None`` 等于不接管。"""
    token = _ADB_RUNNER.set(runner)
    try:
        yield
    finally:
        _ADB_RUNNER.reset(token)


_apk_update_locks: dict[str, asyncio.Lock] = {}


def get_apk_update_lock(package_name: str) -> asyncio.Lock:
    """按游戏包名取进程内更新锁，串行化并行任务对同一游戏客户端的下载与安装。

    按包名而不是按安装包路径加锁：路径含版本号，两个任务前后脚取到不同版本时
    会拿到不同的锁，指向同一模拟器的两次安装就可能并发。按包名加锁同时保住
    跨设备的下载互斥（同一个 ``.downloading`` 只有一个写者）与同设备的安装互斥。
    """
    return _apk_update_locks.setdefault(package_name, asyncio.Lock())


def _apk_partial_paths(target: Path) -> tuple[Path, Path]:
    part = target.with_name(f"{target.name}.downloading")
    return part, part.with_name(f"{part.name}.json")


def cleanup_apk_leftovers(
    apk_dir: Path, stem: str, *, preserve_target: Path | None = None
) -> None:
    """清理某游戏残留的安装包与下载临时文件，句柄被占删不掉的留给下次。

    在更新锁内调用：更新被取消或清理失败时，多 GB 的残留包不能无限期占盘，
    趁下次持锁把本游戏所有版本的残留一并清掉。
    """
    # 仅已明确启用续传的调用方保留本次目标的半包及身份；其他旧版本和完整包照常清理。
    preserved = set(_apk_partial_paths(preserve_target)) if preserve_target else set()
    for leftover in apk_dir.glob(f"{stem}*.apk*"):
        if leftover in preserved:
            continue
        try:
            leftover.unlink(missing_ok=True)
        except OSError as e:
            # 一个被占的文件不能挡住其余残留的清理
            logger.warning(f"清理残留安装包失败，留给下次覆盖: {leftover} ({e})")


async def _run_adb(
    adb_path: Path | None,
    adb_address: str,
    *args: str,
    timeout: float = 60,
) -> tuple[int, str]:
    """执行一条 adb 命令，返回 (返回码, 合并后的输出)。

    进程无法启动时返回 ``(-1, 错误文本)``，让调用方按 adb 返回失败处理。
    上下文里有接管的通道（:func:`adb_runner_scope`）时交给它，``adb_path`` / ``adb_address`` 不用。
    """

    runner = _ADB_RUNNER.get()
    if runner is not None:
        return await runner(*args, timeout=timeout)

    program: Path | str = adb_path if adb_path is not None else "adb"
    try:
        result = await ProcessRunner.run_process(
            program,
            "-s",
            adb_address,
            *args,
            timeout=timeout,
            if_merge_std=True,
        )
    except OSError as exc:
        logger.warning(f"执行 adb 失败，跳过本次命令: {exc}")
        return -1, str(exc)
    return result.returncode, result.stdout.strip()


async def get_installed_client_version(
    adb_path: Path | None, adb_address: str, package_name: str
) -> str | None:
    """读取模拟器内已安装的客户端版本号。

    Returns:
        str | None: 版本号；游戏未安装或读取失败时返回 ``None``。
    """

    info = await get_installed_client_info(adb_path, adb_address, package_name)
    return info[0] if info is not None else None


async def get_installed_client_info(
    adb_path: Path | None, adb_address: str, package_name: str
) -> tuple[str, int | None] | None:
    """读取模拟器内已安装客户端的 ``(versionName, versionCode)``。

    versionCode 用来判断能不能覆盖安装：Android 不允许 versionCode 降级，其他渠道装的
    客户端 versionCode 可能比官网包还高，官网包就永远装不上。

    Returns:
        tuple[str, int | None] | None: 版本号与 versionCode（读不到时为 ``None``）；
        游戏未安装或读取失败时整体返回 ``None``。
    """

    if ":" in adb_address and _ADB_RUNNER.get() is None:
        # host:port 形式的设备需要先建立连接，否则 -s 会找不到设备（接管的通道自己认设备）
        await _run_adb(adb_path, adb_address, "connect", adb_address, timeout=20)

    returncode, output = await _run_adb(
        adb_path,
        adb_address,
        "shell",
        "dumpsys",
        "package",
        package_name,
        timeout=30,
    )
    if returncode != 0:
        logger.warning(f"读取已安装版本失败: returncode={returncode}, output={output}")
        return None

    match = _VERSION_NAME_RE.search(output)
    if match is None:
        logger.info(f"未在模拟器中找到已安装的 {package_name}")
        return None

    version = match.group(1)
    code_match = _VERSION_CODE_RE.search(output)
    version_code = int(code_match.group(1)) if code_match is not None else None
    logger.info(
        f"模拟器内 {package_name} 已安装版本: {version}（versionCode={version_code}）"
    )
    return version, version_code


@dataclass
class RemoteApkVersion:
    """从远端安装包清单里读到的身份与版本"""

    package: str
    """包名，调用方可据此确认拿到的是自己要的那个游戏"""
    version_name: str
    """``versionName``，与 ``get_installed_client_version`` 读到的是同一个字段"""
    version_code: int | None = None
    """``versionCode``；清单里没有或不是整数时为 ``None``"""


class _RemoteApkError(RuntimeError):
    """远端安装包读不出版本（服务器不支持 Range、不是 ZIP、清单格式不对等）"""


async def _read_range(
    client: httpx.AsyncClient, url: str, start: int, end: int
) -> bytes:
    """按 Range 读 ``[start, end]`` 闭区间的字节。

    服务器没按 206 返回（忽略了 Range，要整包往下发）时不读响应体，直接失败——
    安装包动辄几个 GB，不能因为一次 Range 失效就把整包拉下来。
    """

    expected = end - start + 1
    chunks: list[bytes] = []
    received = 0
    async with client.stream(
        "GET", url, headers={"Range": f"bytes={start}-{end}"}
    ) as response:
        if response.status_code != 206:
            raise _RemoteApkError(
                f"服务器未按 Range 返回（HTTP {response.status_code}）"
            )
        async for chunk in response.aiter_bytes():
            received += len(chunk)
            if received > expected:
                raise _RemoteApkError("服务器返回的字节数多于请求的范围")
            chunks.append(chunk)
    if received != expected:
        raise _RemoteApkError(f"服务器只返回了 {received}/{expected} 字节")
    return b"".join(chunks)


async def _read_total_size(client: httpx.AsyncClient, url: str) -> int:
    """用 ``Range: bytes=0-0`` 的 GET 取文件总长（不用 HEAD：部分 CDN 对 HEAD 拒绝服务）。"""

    async with client.stream("GET", url, headers={"Range": "bytes=0-0"}) as response:
        if response.status_code != 206:
            raise _RemoteApkError(
                f"服务器不支持按范围读取（HTTP {response.status_code}）"
            )
        content_range = response.headers.get("content-range", "")
    total = content_range.rpartition("/")[2].strip()
    if not total.isdigit():
        raise _RemoteApkError(f"无法从 Content-Range 取到文件总长: {content_range!r}")
    return int(total)


def _find_central_directory(tail: bytes) -> tuple[int, int] | None:
    """在文件末尾的字节里找目录尾记录，返回 ``(中央目录偏移, 中央目录长度)``。

    返回 ``None`` 表示这是 ZIP64 包，要再读一次 ZIP64 目录尾。
    """

    position = tail.rfind(_ZIP_EOCD_SIGNATURE)
    if position < 0 or len(tail) - position < 22:
        raise _RemoteApkError("文件末尾找不到 ZIP 目录尾记录，可能不是安装包")
    cd_size, cd_offset = struct.unpack_from("<II", tail, position + 12)
    if cd_size == 0xFFFFFFFF or cd_offset == 0xFFFFFFFF:
        return None
    return cd_offset, cd_size


def _find_zip64_record_offset(tail: bytes) -> int:
    position = tail.rfind(_ZIP_EOCD_SIGNATURE)
    locator = position - 20
    if locator < 0 or tail[locator : locator + 4] != _ZIP64_LOCATOR_SIGNATURE:
        raise _RemoteApkError("ZIP64 目录尾定位记录缺失")
    return struct.unpack_from("<Q", tail, locator + 8)[0]


def _find_manifest_entry(central_directory: bytes) -> tuple[int, int, int, int]:
    """在中央目录里找清单条目，返回 ``(本地头偏移, 压缩方式, 压缩后长度, 原始长度)``。"""

    position = 0
    while position + 46 <= len(central_directory):
        if central_directory[position : position + 4] != _ZIP_CENTRAL_SIGNATURE:
            raise _RemoteApkError("中央目录条目签名不对")
        (
            method,
            compressed_size,
            file_size,
            name_length,
            extra_length,
            comment_length,
            header_offset,
        ) = struct.unpack_from("<10xH8xIIHHH8xI", central_directory, position)
        name_start = position + 46
        name = central_directory[name_start : name_start + name_length]
        if name.decode("utf-8", "replace") == _MANIFEST_ENTRY:
            extra = central_directory[
                name_start + name_length : name_start + name_length + extra_length
            ]
            file_size, compressed_size, header_offset = _apply_zip64_extra(
                extra, file_size, compressed_size, header_offset
            )
            return header_offset, method, compressed_size, file_size
        position = name_start + name_length + extra_length + comment_length
    raise _RemoteApkError(f"安装包里没有 {_MANIFEST_ENTRY}")


def _apply_zip64_extra(
    extra: bytes, file_size: int, compressed_size: int, header_offset: int
) -> tuple[int, int, int]:
    """条目字段是 0xFFFFFFFF 时，真实值按顺序放在 ZIP64 扩展字段（0x0001）里。"""

    position = 0
    while position + 4 <= len(extra):
        tag, size = struct.unpack_from("<HH", extra, position)
        if tag == 0x0001:
            values = extra[position + 4 : position + 4 + size]
            cursor = 0

            def take(current: int) -> int:
                nonlocal cursor
                if current != 0xFFFFFFFF or cursor + 8 > len(values):
                    return current
                value = struct.unpack_from("<Q", values, cursor)[0]
                cursor += 8
                return value

            file_size = take(file_size)
            compressed_size = take(compressed_size)
            header_offset = take(header_offset)
            break
        position += 4 + size
    return file_size, compressed_size, header_offset


def _axml_strings(data: bytes, chunk: int, header_size: int) -> list[str]:
    """解析 AXML 字符串池（UTF-8 与 UTF-16 两种编码）。"""

    count, _style_count, flags, strings_start = struct.unpack_from(
        "<IIII", data, chunk + 8
    )
    offsets = struct.unpack_from(f"<{count}I", data, chunk + header_size)
    base = chunk + strings_start
    is_utf8 = bool(flags & 0x100)
    strings: list[str] = []
    for offset in offsets:
        position = base + offset
        if is_utf8:
            # 先是字符数、再是字节数，各占 1 或 2 字节（最高位为 1 时占 2 字节）
            position += 2 if data[position] & 0x80 else 1
            length = data[position]
            if length & 0x80:
                length = ((length & 0x7F) << 8) | data[position + 1]
                position += 2
            else:
                position += 1
            strings.append(
                data[position : position + length].decode("utf-8", "replace")
            )
        else:
            length = struct.unpack_from("<H", data, position)[0]
            position += 2
            if length & 0x8000:
                low = struct.unpack_from("<H", data, position)[0]
                length = ((length & 0x7FFF) << 16) | low
                position += 2
            strings.append(
                data[position : position + length * 2].decode("utf-16-le", "replace")
            )
    return strings


def _parse_manifest_version(axml: bytes) -> RemoteApkVersion:
    """从二进制 AndroidManifest.xml 里取 ``<manifest>`` 的包名与版本。

    属性名按资源 ID 认（``android:versionName`` 等是 framework 固定 ID）；加固过的
    安装包会把属性名字符串清空，按名字认会漏。``package`` 不是 android 属性，按名字认。

    Raises:
        _RemoteApkError: 不是 AXML、没有 ``<manifest>`` 元素或没有 ``versionName``。
    """

    if len(axml) < 8 or struct.unpack_from("<H", axml, 0)[0] != 0x0003:
        raise _RemoteApkError("清单不是二进制 XML")
    strings: list[str] = []
    resource_ids: tuple[int, ...] = ()
    position = struct.unpack_from("<H", axml, 2)[0]
    while position + 8 <= len(axml):
        chunk_type, header_size, chunk_size = struct.unpack_from("<HHI", axml, position)
        if chunk_size < 8:
            break
        if chunk_type == _AXML_STRING_POOL:
            strings = _axml_strings(axml, position, header_size)
        elif chunk_type == _AXML_RESOURCE_MAP:
            count = (chunk_size - header_size) // 4
            resource_ids = struct.unpack_from(
                f"<{count}I", axml, position + header_size
            )
        elif chunk_type == _AXML_START_ELEMENT:
            ext = position + header_size
            name_index, attr_start, attr_size, attr_count = struct.unpack_from(
                "<4xIHHH", axml, ext
            )
            if name_index < len(strings) and strings[name_index] == "manifest":
                attributes: dict[str, str | int] = {}
                for i in range(attr_count):
                    attr = ext + attr_start + i * attr_size
                    attr_name, raw_value, data_type, data = struct.unpack_from(
                        "<4xIi3xBI", axml, attr
                    )
                    key = ""
                    if attr_name < len(resource_ids):
                        key = _ANDROID_ATTR_NAMES.get(resource_ids[attr_name], "")
                    if not key and attr_name < len(strings):
                        key = strings[attr_name]
                    if raw_value >= 0 and raw_value < len(strings):
                        attributes[key] = strings[raw_value]
                    elif data_type == _AXML_TYPE_STRING and data < len(strings):
                        attributes[key] = strings[data]
                    else:
                        attributes[key] = data
                version_name = attributes.get("versionName")
                if not isinstance(version_name, str) or not version_name:
                    raise _RemoteApkError("清单里没有 versionName")
                version_code = attributes.get("versionCode")
                if isinstance(version_code, str):
                    version_code = int(version_code) if version_code.isdigit() else None
                return RemoteApkVersion(
                    package=str(attributes.get("package") or ""),
                    version_name=version_name,
                    version_code=version_code,
                )
        position += chunk_size
    raise _RemoteApkError("清单里没有 <manifest> 元素")


async def _read_remote_manifest(client: httpx.AsyncClient, url: str) -> bytes:
    """只读目录尾、中央目录与清单这一个条目，把远端安装包里的清单取出来。"""

    total = await _read_total_size(client, url)
    tail_start = max(0, total - _ZIP_EOCD_MAX_TAIL)
    tail = await _read_range(client, url, tail_start, total - 1)
    located = _find_central_directory(tail)
    if located is None:
        record_offset = _find_zip64_record_offset(tail)
        record = await _read_range(client, url, record_offset, record_offset + 55)
        if record[:4] != _ZIP64_EOCD_SIGNATURE:
            raise _RemoteApkError("ZIP64 目录尾记录签名不对")
        cd_size, cd_offset = struct.unpack_from("<QQ", record, 40)
    else:
        cd_offset, cd_size = located
    if cd_size <= 0 or cd_size > _CENTRAL_DIRECTORY_MAX_BYTES:
        raise _RemoteApkError(f"中央目录大小异常（{cd_size} 字节）")
    if cd_offset >= tail_start and cd_offset + cd_size <= total:
        # 中央目录已经在读到的尾巴里，不必再请求一次
        central_directory = tail[
            cd_offset - tail_start : cd_offset - tail_start + cd_size
        ]
    else:
        central_directory = await _read_range(
            client, url, cd_offset, cd_offset + cd_size - 1
        )

    header_offset, method, compressed_size, file_size = _find_manifest_entry(
        central_directory
    )
    if max(compressed_size, file_size) > _MANIFEST_MAX_BYTES:
        raise _RemoteApkError(f"清单体积异常（{file_size} 字节）")
    local_header = await _read_range(client, url, header_offset, header_offset + 29)
    if local_header[:4] != _ZIP_LOCAL_SIGNATURE:
        raise _RemoteApkError("清单本地头签名不对")
    name_length, extra_length = struct.unpack_from("<HH", local_header, 26)
    data_start = header_offset + 30 + name_length + extra_length
    payload = (
        await _read_range(client, url, data_start, data_start + compressed_size - 1)
        if compressed_size
        else b""
    )

    if method == 0:
        manifest = payload
    elif method == 8:
        manifest = zlib.decompressobj(-zlib.MAX_WBITS).decompress(
            payload, _MANIFEST_MAX_BYTES
        )
    else:
        raise _RemoteApkError(f"清单压缩方式不支持（{method}）")
    if len(manifest) != file_size:
        raise _RemoteApkError("清单解压后长度与目录记录不符")
    return manifest


async def fetch_remote_apk_version(
    url: str, *, timeout: float = 60.0
) -> RemoteApkVersion | None:
    """不下载整包，只按 HTTP Range 读远端安装包清单里的版本号。

    安装包是 ZIP：读文件末尾的目录尾、中央目录，再只读 ``AndroidManifest.xml``
    这一个条目（实测 2 GB 的安装包总共请求 6 次、约 0.7 MB）。要求下载地址支持
    Range（按 206 返回）；不支持时直接放弃，不会退回整包下载。

    Args:
        url: 安装包直链。重定向会跟随。
        timeout: 整个读取过程的总时长上限（秒）。

    Returns:
        RemoteApkVersion | None: 读到的包名与版本；任何原因读不出来（网络、服务器
        不支持 Range、格式不对、超时）都返回 ``None``，由调用方按"拿不到版本、跳过
        检查"处理。取消（``CancelledError``）照常向上传。
    """

    try:
        async with asyncio.timeout(timeout):
            async with httpx.AsyncClient(follow_redirects=True, timeout=30.0) as client:
                manifest = await _read_remote_manifest(client, url)
        version = _parse_manifest_version(manifest)
    except TimeoutError:
        logger.warning(f"读取远端安装包版本超时（{timeout:.0f} 秒）: {url}")
        return None
    except Exception as e:
        logger.warning(f"读取远端安装包版本失败: {e}")
        return None

    logger.info(
        f"远端安装包 {version.package} 版本: {version.version_name}"
        f"（versionCode={version.version_code}）"
    )
    return version


@dataclass(frozen=True)
class _ApkPartialIdentity:
    """服务端对象身份，不是 APK 的密码学摘要。"""

    source: str
    object_url: str
    etag: str
    total: int


def _strong_etag(value: str) -> bool:
    return re.fullmatch(r'"[\x21\x23-\x7e\x80-\xff]+"', value) is not None


def _url_key(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _https_object(url: httpx.URL) -> bool:
    # 带签名查询串等可变地址不作为持久身份；不把 URL 或凭据写入 sidecar。
    return (
        url.scheme == "https"
        and not url.query
        and not url.fragment
        and not url.username
        and not url.password
    )


def _response_identity(
    response: httpx.Response, source: str, total: int
) -> _ApkPartialIdentity | None:
    etag = response.headers.get("etag", "")
    if (
        total < APK_MIN_BYTES
        or not _strong_etag(etag)
        or not _https_object(response.url)
        or any(hop.url.scheme != "https" for hop in response.history)
        or response.headers.get("content-encoding", "identity").lower() != "identity"
    ):
        return None
    return _ApkPartialIdentity(source, _url_key(str(response.url)), etag, total)


def _read_partial(
    part: Path, metadata: Path, source: str
) -> tuple[_ApkPartialIdentity, int] | None:
    try:
        data = json.loads(metadata.read_text(encoding="utf-8"))
        identity = _ApkPartialIdentity(**data)
        size = part.stat().st_size
    except (OSError, ValueError, TypeError):
        return None
    if (
        identity.source != source
        or not isinstance(identity.object_url, str)
        or not isinstance(identity.etag, str)
        or not _strong_etag(identity.etag)
        or type(identity.total) is not int
        or identity.total < APK_MIN_BYTES
        or not 0 < size <= identity.total
    ):
        return None
    return identity, size


def _discard_partial(part: Path, metadata: Path) -> None:
    # 先除掉旧字节，再更新身份。旧写者仍占文件时绝不能把旧字节绑定到新对象。
    part.unlink(missing_ok=True)
    metadata.unlink(missing_ok=True)


def _write_partial_identity(metadata: Path, identity: _ApkPartialIdentity) -> None:
    pending = metadata.with_name(f"{metadata.name}.tmp")
    pending.write_text(
        json.dumps(
            {
                "source": identity.source,
                "object_url": identity.object_url,
                "etag": identity.etag,
                "total": identity.total,
            }
        ),
        encoding="utf-8",
    )
    pending.replace(metadata)


def _matches_partial_response(
    response: httpx.Response, identity: _ApkPartialIdentity, start: int, end: int
) -> bool:
    # 实测官服 CDN 不理会错误的 If-Range，必须自行核实际响应；
    # 任一字段不符都不读该响应正文。
    return (
        response.status_code == 206
        and _response_identity(response, identity.source, identity.total) == identity
        and response.headers.get("content-range")
        == f"bytes {start}-{end}/{identity.total}"
        and response.headers.get("content-length") == str(end - start + 1)
    )


async def _write_apk_chunk(writer: Callable[[bytes], int], chunk: bytes) -> int:
    write = asyncio.create_task(asyncio.to_thread(writer, chunk))
    try:
        written = await asyncio.shield(write)
    except asyncio.CancelledError:
        while not write.done():
            with suppress(asyncio.CancelledError, Exception):
                await asyncio.shield(write)
        with suppress(asyncio.CancelledError, Exception):
            write.result()
        raise
    if written != len(chunk):
        raise RuntimeError("安装包文件写入不完整")
    return written


async def _write_apk_part(
    response: httpx.Response,
    part: Path,
    identity: _ApkPartialIdentity,
    offset: int,
    progress: Callable[[str], Awaitable[None]] | None,
) -> None:
    remaining = identity.total - offset
    if shutil.disk_usage(part.parent).free < remaining * 1.2:
        raise RuntimeError(
            f"磁盘剩余空间不足以下载安装包（还需要约 {remaining / 1024**3:.1f} GB）"
        )
    downloaded = offset
    next_report = offset
    # 取消时等正在进行的一个真实写入完成再关闭，下一轮不会遇到仍在写的文件。
    with part.open("ab" if offset else "wb") as file:
        async for chunk in response.aiter_raw(chunk_size=1024 * 1024):
            if not chunk:
                continue
            if downloaded + len(chunk) > identity.total:
                raise RuntimeError("安装包响应超出声明的总长度")
            written = await _write_apk_chunk(file.write, chunk)
            downloaded += written
            if progress is not None and downloaded >= next_report:
                next_report = downloaded + 50 * 1024 * 1024
                await progress(
                    f"正在下载游戏安装包 {downloaded / 1024**3:.2f}/"
                    f"{identity.total / 1024**3:.2f} GB"
                )
    if downloaded != identity.total:
        raise RuntimeError(f"安装包下载长度不符（{downloaded}/{identity.total} 字节）")


def _normalized_client_version(value: str) -> tuple[int, ...] | str:
    # 沿用游戏版本的主号语义（2.8.01 与 2.8.1 等价，不比较构建后缀）。
    core = re.split(r"[-+]", value.strip().lstrip("vV"), maxsplit=1)[0]
    if re.fullmatch(r"\d+(?:\.\d+)*", core) is None:
        return value
    parts = [int(segment) for segment in core.split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def _verify_partial_apk_target(part: Path, expected: tuple[str, str]) -> None:
    # 复用现有 AXML 清单解析器核包名和版本，不代替 Android 签名校验。
    with zipfile.ZipFile(part) as archive:
        manifest = archive.getinfo(_MANIFEST_ENTRY)
        if max(manifest.file_size, manifest.compress_size) > _MANIFEST_MAX_BYTES:
            raise RuntimeError("安装包清单体积异常")
        version = _parse_manifest_version(archive.read(manifest))
    package, client_version = expected
    if version.package != package or _normalized_client_version(
        version.version_name
    ) != _normalized_client_version(client_version):
        raise RuntimeError(
            f"安装包与本次目标不符（{version.package} {version.version_name}）"
        )


def _finish_apk_part(
    part: Path,
    metadata: Path,
    target_path: Path,
    identity: _ApkPartialIdentity,
    expected: tuple[str, str],
) -> Path:
    if part.stat().st_size != identity.total:
        raise RuntimeError("安装包落盘长度与声明不符")
    _verify_partial_apk_target(part, expected)
    part.replace(target_path)
    with suppress(OSError):
        metadata.unlink(missing_ok=True)
    logger.success(f"游戏安装包下载完成: {target_path}")
    return target_path


async def _download_resumable_apk(
    url: str,
    target_path: Path,
    progress: Callable[[str], Awaitable[None]] | None,
    timeout: float,
    expected: tuple[str, str],
) -> Path:
    part, metadata = _apk_partial_paths(target_path)
    source = _url_key(
        json.dumps([url, target_path.name, *expected], ensure_ascii=False)
    )
    if not all(expected) or not _https_object(httpx.URL(url)):
        _discard_partial(part, metadata)
        return await _download_full_apk(url, target_path, progress, timeout, expected)

    try:
        async with asyncio.timeout(timeout):
            async with httpx.AsyncClient(follow_redirects=True) as client:
                partial = _read_partial(part, metadata, source)
                if partial is not None:
                    identity, offset = partial
                    # 已全部收到但 replace 前退出时，仅用 0-0 响应头确认同一对象；
                    # 仍核本地完整长度与清单，不发送无效空范围。
                    start = offset if offset < identity.total else 0
                    end = identity.total - 1 if offset < identity.total else 0
                    async with client.stream(
                        "GET",
                        url,
                        headers={
                            "Accept-Encoding": "identity",
                            "Range": f"bytes={start}-{end}",
                            "If-Range": identity.etag,
                        },
                        timeout=60.0,
                    ) as response:
                        if response.status_code == 429 or response.is_server_error:
                            response.raise_for_status()
                        if _matches_partial_response(response, identity, start, end):
                            if offset < identity.total:
                                await _write_apk_part(
                                    response, part, identity, offset, progress
                                )
                            return _finish_apk_part(
                                part, metadata, target_path, identity, expected
                            )

                # 200/416、错误206、变化/缺失身份一律不拼接；关闭响应后从零下载。
                _discard_partial(part, metadata)
                async with client.stream(
                    "GET", url, headers={"Accept-Encoding": "identity"}, timeout=60.0
                ) as response:
                    response.raise_for_status()
                    if response.status_code != 200:
                        raise RuntimeError("下载安装包未返回完整对象")
                    length = response.headers.get("content-length", "")
                    identity = _response_identity(
                        response, source, int(length) if length.isdigit() else 0
                    )
                    if identity is not None:
                        _write_partial_identity(metadata, identity)
                        await _write_apk_part(response, part, identity, 0, progress)
                        return _finish_apk_part(
                            part, metadata, target_path, identity, expected
                        )

            # 无可靠对象身份时不留半包，回到原有全量下载流程；
            # 外层的总时长预算仍有效。
            return await _download_full_apk(
                url, target_path, progress, timeout, expected
            )
    except TimeoutError:
        raise RuntimeError(
            f"下载安装包超时（超过 {timeout / 60:.0f} 分钟），请检查网络后重试"
        ) from None
    except (asyncio.CancelledError, httpx.RequestError):
        # 有效前缀供下一进程校验后接续。取消照常上传。
        raise
    except BaseException as exc:
        # 已知格式、长度、磁盘错误不能留下待拼接文件；清理失败不覆盖原始异常。
        if not (
            isinstance(exc, httpx.HTTPStatusError)
            and (exc.response.status_code == 429 or exc.response.is_server_error)
        ):
            with suppress(OSError):
                _discard_partial(part, metadata)
        raise


async def download_apk(
    url: str,
    target_path: Path,
    progress: Callable[[str], Awaitable[None]] | None = None,
    *,
    timeout: float = 3600.0,
    resume_for: tuple[str, str] | None = None,
) -> Path:
    """下载安装包。

    Args:
        url: 安装包下载入口（允许重定向到真实下载地址）。
        target_path: 安装包落盘路径。
        progress: 进度回调，用于向前端播报下载进度。
        timeout: 下载总时长上限（秒）。安装包体积不小，不能信任用户的网络；
            ``httpx`` 自身的单次读写超时仅在网络停滞时兜底，不限制总时长。
        resume_for: 专项明确确认的官服目标（包名、客户端版本）。启用持久半包与
            严格 HTTPS 对象身份检查；未知来源仍用原全量路径。调用方在包名锁内
            以 preserve_target=target_path 清理残留，之后仍由原 adb 安装验证签名和版本。

    Returns:
        Path: 下载完成的安装包路径。

    Raises:
        RuntimeError: 下载失败、下载超时，或下载内容体积明显小于安装包
            （通常是拿到了跳转页）。
    """

    target_path.parent.mkdir(parents=True, exist_ok=True)
    if resume_for is not None:
        return await _download_resumable_apk(
            url, target_path, progress, timeout, resume_for
        )

    return await _download_full_apk(url, target_path, progress, timeout)


async def _download_full_apk(
    url: str,
    target_path: Path,
    progress: Callable[[str], Awaitable[None]] | None,
    timeout: float,
    expected: tuple[str, str] | None = None,
) -> Path:
    temp_path = target_path.with_name(f"{target_path.name}.downloading")
    try:
        temp_path.unlink(missing_ok=True)
    except OSError as e:
        # 上次任务或杀软可能还占着残留文件：删不掉不碍事，open("wb") 会截断重写
        logger.warning(f"清理残留下载临时文件失败，尝试直接覆盖: {e}")

    try:
        async with asyncio.timeout(timeout):
            async with httpx.AsyncClient(follow_redirects=True) as client:
                async with client.stream("GET", url, timeout=60.0) as response:
                    response.raise_for_status()
                    total = int(response.headers.get("content-length", 0) or 0)

                    if (
                        total
                        and shutil.disk_usage(target_path.parent).free < total * 1.2
                    ):
                        raise RuntimeError(
                            f"磁盘剩余空间不足以下载安装包（需要约 {total / 1024**3:.1f} GB）"
                        )

                    downloaded = 0
                    next_report = 0
                    async with AsyncExitStack() as stack:
                        write_chunk: Callable[[bytes], Awaitable[int]]
                        if expected is None:
                            legacy_file = await stack.enter_async_context(
                                aiofiles.open(temp_path, "wb")
                            )
                            write_chunk = legacy_file.write
                        else:
                            opt_in_file = stack.enter_context(temp_path.open("wb"))
                            write_chunk = partial(_write_apk_chunk, opt_in_file.write)
                        async for chunk in response.aiter_bytes(chunk_size=1024 * 1024):
                            if not chunk:
                                continue
                            await write_chunk(chunk)
                            downloaded += len(chunk)

                            if progress is not None and downloaded >= next_report:
                                next_report = downloaded + 50 * 1024 * 1024
                                if total:
                                    await progress(
                                        f"正在下载游戏安装包 "
                                        f"{downloaded / 1024**3:.2f}/"
                                        f"{total / 1024**3:.2f} GB"
                                    )
                                else:
                                    await progress(
                                        f"正在下载游戏安装包 {downloaded / 1024**3:.2f} GB"
                                    )

            if temp_path.stat().st_size < APK_MIN_BYTES:
                raise RuntimeError(
                    f"下载内容体积异常（{temp_path.stat().st_size} 字节），可能未取到真实安装包"
                )

            if expected is not None:
                _verify_partial_apk_target(temp_path, expected)
            target_path.unlink(missing_ok=True)
            temp_path.replace(target_path)
            logger.success(f"游戏安装包下载完成: {target_path}")
            return target_path

    except TimeoutError:
        # asyncio.timeout 在总时长耗尽时抛出内置 TimeoutError；
        # httpx 自身的单次操作超时是 httpx.TimeoutException，不会被这里误捕
        try:
            temp_path.unlink(missing_ok=True)
        except OSError as e:
            logger.warning(f"清理下载临时文件失败（被占用），留给下次覆盖: {e}")
        raise RuntimeError(
            f"下载安装包超时（超过 {timeout / 60:.0f} 分钟），请检查网络后重试"
        ) from None
    except BaseException:
        # 取消时残留文件可能还被别的进程占着：删不掉就留给下次覆盖，
        # 不能让清理异常替换正在传播的 CancelledError
        try:
            temp_path.unlink(missing_ok=True)
        except OSError as e:
            logger.warning(f"清理下载临时文件失败（被占用），留给下次覆盖: {e}")
        raise


async def install_apk(
    adb_path: Path | None,
    adb_address: str,
    apk_path: Path,
    timeout: float,
) -> None:
    """通过 adb 安装安装包，保留应用数据。

    Raises:
        RuntimeError: 安装未成功。
    """

    logger.info(f"开始安装游戏安装包: {apk_path}")
    returncode, output = await _run_adb(
        adb_path,
        adb_address,
        "install",
        "-r",
        str(apk_path),
        timeout=timeout,
    )
    # 新版 adb 流式安装先打「Success: streamed N bytes」（只表示传完了），真正的结果在
    # 后面一行；安装被拒时退出码仍可能是 0。所以只认单独一行的 Success，见 Failure 一律失败。
    failure = _INSTALL_FAILURE_RE.search(output)
    if failure is not None:
        raise RuntimeError(
            f"安装失败（{failure.group(1)}）: returncode={returncode}, output={output}"
        )
    succeeded = any(line.strip() == "Success" for line in output.splitlines())
    if returncode != 0 or not succeeded:
        raise RuntimeError(f"安装失败: returncode={returncode}, output={output}")

    logger.success("游戏安装包安装成功")
