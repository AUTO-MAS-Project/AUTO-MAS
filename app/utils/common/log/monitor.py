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


import asyncio
import codecs
import hashlib
import os
import time
from contextlib import suppress
from copy import copy
from datetime import date, datetime
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal, Protocol

import aiofiles

from app.utils.common.constants import ANSI_ESCAPE_RE, TIME_FIELDS
from app.utils.common.log.logger import get_logger
from app.utils.common.process.runner import ENCODINGS
from app.utils.common.tools import decode_bytes

from .flow_file import file_identity


class _ProcessOutput(Protocol):
    @property
    def pid(self) -> int: ...

    @property
    def stdout(self) -> asyncio.StreamReader | None: ...

    @property
    def stderr(self) -> asyncio.StreamReader | None: ...


logger = get_logger("日志监控器")

# 排空旧日志失败时的最大重试轮次，超过后放弃旧文件剩余内容继续切换
_DRAIN_RETRY_LIMIT = 5
# 停止文件监控时等待末次排空完成的期限（秒）
_STOP_DRAIN_SECONDS = 1.0
# 未闭合半行与单行前缀原始字节上限（与 asyncio.StreamReader 默认 64 KiB 限制对齐）；
# 超出 64 KiB 的尾部统一转为流式摘要，使整行写入与跨轮询分块写入的指纹完全一致
_MAX_PENDING_RAW_BYTES = 64 * 1024
# 路径临时切换时最多保留的未闭合半行路径数（支持日期回拨重访旧文件拼回完整行）
_MAX_STASHED_PATH_BUFFERS = 4
# 多行正文指纹前缀上限：前 64 行保留逐行 128-bit 摘要以支持即时差异检测，
# 超出部分转为流式摘要，保证任意长度无时间戳输出的内存占用恒为 O(1)
_BODY_PREFIX_DIGEST_LIMIT = 64
_BLANK_LINE_DIGEST = b""


def _digest_body_line(line: str, tail_digest: bytes | None = None) -> bytes:
    """计算单行正文的 128-bit 摘要，避免在去重状态中保留原始日志文本。"""
    hasher = hashlib.blake2b(line.encode("utf-8"), digest_size=16)
    if tail_digest is not None:
        hasher.update(b"\x00")
        hasher.update(tail_digest)
    return hasher.digest()


def _encode_except_patterns(except_logs: list[str]) -> tuple[bytes, ...]:
    """按正式编码表预编码排除词，供超 64 KiB 物理行全量与跨块流式匹配。"""
    patterns: list[bytes] = []
    for pat in except_logs:
        if not pat:
            continue
        for encoding in ENCODINGS:
            try:
                encoded = pat.encode(encoding)
            except (UnicodeEncodeError, LookupError):
                continue
            if encoded and encoded not in patterns:
                patterns.append(encoded)
    return tuple(patterns)


def _normalize_oversized_line(
    raw: bytes, except_patterns: tuple[bytes, ...] = ()
) -> tuple[str, bytes | None, bool]:
    """剥离行尾 CR/LF，并在单行超过 64 KiB 时拆为前缀文本、尾部摘要与全行排除标记。"""
    if raw.endswith(b"\n"):
        raw = raw[:-1]
    if raw.endswith(b"\r"):
        raw = raw[:-1]
    if len(raw) <= _MAX_PENDING_RAW_BYTES:
        return decode_bytes(raw), None, False
    head = decode_bytes(raw[:_MAX_PENDING_RAW_BYTES])
    tail_digest = hashlib.blake2b(raw[_MAX_PENDING_RAW_BYTES:], digest_size=16).digest()
    tail_excluded = bool(except_patterns) and any(pat in raw for pat in except_patterns)
    return head, tail_digest, tail_excluded


def _decode_partial_candidates(data: bytes) -> list[str]:
    """按与 decode_bytes 一致的编码顺序收集未闭合行前缀的严格增量解码候选。"""
    if not data:
        return []
    candidates: list[str] = []
    for encoding in ENCODINGS:
        try:
            decoded = codecs.getincrementaldecoder(encoding)(errors="strict").decode(
                data, final=False
            )
        except (UnicodeDecodeError, LookupError):
            continue
        if decoded not in candidates:
            candidates.append(decoded)
    return candidates or [decode_bytes(data)]


class _RawLineBuffer:
    """跨轮询未闭合物理行的有界字节缓冲，与整行读取共用同一 64 KiB + 尾部流式摘要口径。"""

    def __init__(self, except_patterns: tuple[bytes, ...] = ()) -> None:
        self.head_bytes = bytearray()
        self._tail_hasher: Any = None
        self._trailing_cr = False
        self._except_patterns = except_patterns
        self._max_except_len = max((len(p) for p in except_patterns), default=0)
        self._exclude_window = bytearray()
        self._tail_excluded = False

    @property
    def has_data(self) -> bool:
        return (
            bool(self.head_bytes) or self._tail_hasher is not None or self._trailing_cr
        )

    @property
    def has_tail_overflow(self) -> bool:
        return self._tail_hasher is not None

    def _append_content(self, data: bytes) -> None:
        if not data:
            return
        remaining = _MAX_PENDING_RAW_BYTES - len(self.head_bytes)
        if remaining > 0:
            self.head_bytes.extend(data[:remaining])
            data = data[remaining:]
        if data:
            if self._tail_hasher is None:
                self._tail_hasher = hashlib.blake2b(digest_size=16)
                if self._except_patterns and self._max_except_len > 1:
                    self._exclude_window = bytearray(
                        self.head_bytes[-(self._max_except_len - 1) :]
                    )
            self._tail_hasher.update(data)
            if self._except_patterns and not self._tail_excluded:
                window = bytes(self._exclude_window) + data
                if any(pat in window for pat in self._except_patterns):
                    self._tail_excluded = True
                    self._exclude_window.clear()
                elif self._max_except_len > 1:
                    self._exclude_window = bytearray(
                        window[-(self._max_except_len - 1) :]
                    )

    def feed(self, chunk: bytes, *, final: bool) -> None:
        if not chunk and not final:
            return
        if self._trailing_cr:
            if not (final and chunk in (b"", b"\n")):
                self._append_content(b"\r")
            self._trailing_cr = False

        if final and chunk.endswith(b"\n"):
            chunk = chunk[:-1]
        if chunk.endswith(b"\r"):
            chunk = chunk[:-1]
            if not final:
                self._trailing_cr = True

        self._append_content(chunk)

    def take(self) -> tuple[str, bytes | None, bool]:
        raw_head = bytes(self.head_bytes)
        if self._tail_hasher is None and raw_head.endswith(b"\r"):
            raw_head = raw_head[:-1]
        head = decode_bytes(raw_head)
        tail_digest = (
            self._tail_hasher.digest() if self._tail_hasher is not None else None
        )
        tail_excluded = self._tail_excluded
        self.clear()
        return head, tail_digest, tail_excluded

    def clear(self) -> None:
        self.head_bytes.clear()
        self._tail_hasher = None
        self._trailing_cr = False
        self._exclude_window.clear()
        self._tail_excluded = False


class _BodyFingerprint:
    """单条日志正文的紧凑指纹，兼顾有界内存、前缀即时比对与超长尾部差异检测。"""

    def __init__(self) -> None:
        self.prefix: list[bytes] = []
        self.total_lines = 0
        self._overflow_hasher: Any = None
        self._overflow_digest: bytes | None = None
        self._pending_blanks = 0

    @property
    def has_content(self) -> bool:
        return self.total_lines > 0

    def _push_digest(self, digest: bytes) -> int:
        index = self.total_lines
        if index < _BODY_PREFIX_DIGEST_LIMIT:
            self.prefix.append(digest)
        else:
            if self._overflow_hasher is None:
                self._overflow_hasher = hashlib.blake2b(digest_size=16)
            # 长度前缀区分空行标记 (0) 与 16 字节正文摘要 (16)
            self._overflow_hasher.update(len(digest).to_bytes(1, "big"))
            self._overflow_hasher.update(digest)
            self._overflow_digest = None
        self.total_lines += 1
        return index

    def _matches_at(
        self, baseline: "_BodyFingerprint", index: int, digest: bytes
    ) -> bool:
        if index >= baseline.total_lines:
            return False
        if index < _BODY_PREFIX_DIGEST_LIMIT:
            return baseline.prefix[index] == digest
        if (
            self.total_lines == baseline.total_lines
            and self._overflow_hasher is not None
        ):
            return self._overflow_hasher.copy().digest() == baseline._overflow_digest
        # 超出前缀上限且行数尚未达到基线总行数时，留待后续行或条目结束结算
        return True

    def add_blank(self, baseline: "_BodyFingerprint | None") -> bool:
        """记录正文之后的空行；若基线同位置原本是非空行，立即判定正文不同。"""
        if not self.has_content:
            return False
        effective_index = self.total_lines + self._pending_blanks
        self._pending_blanks += 1
        if baseline is None:
            return False
        if (
            effective_index < baseline.total_lines
            and effective_index < _BODY_PREFIX_DIGEST_LIMIT
        ):
            return baseline.prefix[effective_index] != _BLANK_LINE_DIGEST
        return False

    def add_line(
        self,
        line: str,
        baseline: "_BodyFingerprint | None",
        *,
        tail_digest: bytes | None = None,
    ) -> bool:
        """追加非空正文行；若可立即确认与基线不同则返回 True。"""
        differed = False
        while self._pending_blanks > 0:
            self._pending_blanks -= 1
            blank_index = self._push_digest(_BLANK_LINE_DIGEST)
            if baseline is not None and not self._matches_at(
                baseline, blank_index, _BLANK_LINE_DIGEST
            ):
                differed = True

        digest = _digest_body_line(line, tail_digest)
        index = self._push_digest(digest)
        if baseline is not None and not self._matches_at(baseline, index, digest):
            differed = True
        return differed

    def finalize(self) -> "_BodyFingerprint":
        """丢弃尾部多余空行并冻结超长流式摘要，供后续条目作为基线比较。"""
        self._pending_blanks = 0
        if self._overflow_hasher is not None and self._overflow_digest is None:
            self._overflow_digest = self._overflow_hasher.digest()
            self._overflow_hasher = None
        return self

    def equals(self, other: "_BodyFingerprint") -> bool:
        if self.total_lines != other.total_lines or self.prefix != other.prefix:
            return False
        if self.total_lines <= _BODY_PREFIX_DIGEST_LIMIT:
            return True
        return self._overflow_digest == other._overflow_digest


def strptime(date_string: str, format: str, default_date: datetime) -> datetime:
    """根据指定格式解析日期字符串"""

    date = datetime.strptime(date_string, format)

    # 构建参数字典
    datetime_kwargs = {}
    for format_code, field_name in TIME_FIELDS.items():
        if format_code in format:
            datetime_kwargs[field_name] = getattr(date, field_name)
        else:
            datetime_kwargs[field_name] = getattr(default_date, field_name)

    return datetime(**datetime_kwargs)


class LogMonitor:
    def __init__(
        self,
        time_stamp_range: tuple[int, int],
        time_format: str,
        callback: Callable[[list[str], datetime], Awaitable[None]],
        except_logs: list[str] | None = None,
        parse_log: Callable[[list[str]], list[str]] | None = None,
        line_hook: Callable[[str], str | None] | None = None,
    ):
        self.time_start = time_stamp_range[0]
        self.time_end = time_stamp_range[1]
        self.time_format = time_format
        self.callback = callback
        self.except_logs = except_logs or []
        self.parse_log = parse_log
        # 日志预处理：日志行进入日志内容前逐行预处理（改写）或丢弃
        self.line_hook = line_hook
        self.last_callback_time: datetime = datetime.now()
        # 节流判定用的单调时钟读数。last_callback_time 还要充当 strptime 的
        # 基准日期，必须保持墙钟；而墙钟回拨会让节流差值变成负数，接下来
        # 「跳变幅度」那么久都不再触发回调——文件监控没有兜底超时，停滞
        # 判定与界面状态会一起冻结。
        self.last_callback_at = time.monotonic()
        self.log_contents: list[str] = []
        self.latest_time = datetime.now()
        self._last_reported_time = self.latest_time
        self._reset_timestamp_state()
        self._file_stop: asyncio.Event | None = None
        self.task: asyncio.Task | None = None

    def _reset_timestamp_state(self, initial_header: str = "") -> None:
        # 多行日志（如 BetterGI 的 Serilog 双行格式：首行含时间戳+模块名、次行才是正文）
        # 连续输出同一模块的不同正文时，单靠剥去时间戳的头行会误判为重复。
        # 这里用有界正文指纹跟踪上一条与当前条的续行，在同头不同正文时推进
        # latest_time，同时保持同头同正文（含重复堆栈）不推进。
        self.last_log = initial_header.rstrip("\r\n")
        self._has_header = False
        self._entry_open = False
        self._last_body = _BodyFingerprint()
        self._current_body = _BodyFingerprint()
        self._pending_time: datetime | None = None
        self._precommitted_unterminated = False
        self._current_entry_had_ignored_body = False
        self._except_byte_patterns = _encode_except_patterns(self.except_logs)
        self._raw_line = _RawLineBuffer(self._except_byte_patterns)
        self._path_raw_lines: dict[Path, _RawLineBuffer] = {}

    async def monitor_file(
        self,
        log_file_path_resolver: Callable[[], Path],
        log_start_time: datetime,
        initial_offset: int | None = None,
        *,
        stop_event: asyncio.Event | None = None,
    ):
        """监控日志文件

        ``log_file_path_resolver`` 每轮循环重新解析路径。用于监控按日期滚动
        的日志（如 M9A 的 ``logs/log-YYYYMMDD.log``）：任务跨过本地午夜时，
        被监控脚本会写入新文件，固定路径会导致再也读不到新行。

        ``initial_offset`` 是首个监控文件的起始字节偏移，供追加写且跨运行
        保留的日志使用：被监控进程由调用方启动时，把启动前的文件长度传进来，
        本次运行之前的历史内容就不会被摄入（起始判定只看时间戳，无法分辨
        历史内容里时间戳更晚的旧行）。
        """

        current_path = log_file_path_resolver()
        logger.info(f"开始监控日志文件: {current_path}")

        self.last_callback_time = datetime.now()
        await self.update_latest_timestamp("", if_init=True)
        self.log_contents = []

        if_mtime_checked = False
        warned_mtime_date: date | None = None
        if_log_start = False
        offset = initial_offset if initial_offset is not None else 0
        log_stat: os.stat_result | None = None
        log_contents = []
        # 按路径记忆读取偏移与文件状态：时钟回拨可能让解析出的路径倒退回昨天，
        # 若一律从 0 重读会把整份旧日志重复摄入；切往新路径时同步重置 log_stat，
        # 避免新文件尚未创建即停止时按旧文件 inode 从 0 重读整份旧日志。
        read_positions: dict[Path, tuple[int, os.stat_result | None]] = {
            current_path: (offset, log_stat)
        }
        drain_failures = 0
        stop_requested = stop_event if stop_event is not None else asyncio.Event()

        async def pause(seconds: float) -> None:
            with suppress(TimeoutError):
                async with asyncio.timeout(seconds):
                    await stop_requested.wait()

        final_poll = False
        while not final_poll:
            final_poll = stop_requested.is_set()
            # 日志按日期滚动（如 M9A 的 log-YYYYMMDD.log）时切换到新文件。
            try:
                resolved = log_file_path_resolver()
            except Exception as e:
                # 解析器异常不应让监控任务静默死亡，否则调用方会永久挂起
                logger.warning(f"日志路径解析失败，沿用当前路径: {e}")
                resolved = current_path

            if resolved != current_path:
                # 必须先读完旧文件的剩余内容：轮询间隔内被监控进程可能刚往
                # 旧文件写了完成或失败标志，直接切换会永久丢掉这些行。
                drain_error = None
                if current_path.is_file():
                    offset, if_log_start, drain_error = await self._consume_new_lines(
                        current_path,
                        offset,
                        log_contents,
                        if_log_start,
                        log_start_time,
                        allow_partial=final_poll,
                    )
                if (
                    drain_error is not None
                    and not final_poll
                    and drain_failures < _DRAIN_RETRY_LIMIT
                ):
                    drain_failures += 1
                    logger.warning(
                        f"排空旧日志失败（第 {drain_failures} 次），本轮不切换: {drain_error}"
                    )
                    await pause(1)
                    continue
                if drain_error is not None:
                    logger.warning(f"排空旧日志连续失败，放弃其剩余内容: {drain_error}")
                drain_failures = 0

                # 排空所得必须立刻同步并回调：新文件可能尚未创建，下方
                # 「文件不存在」分支会 continue，绕过循环底部的同步，让刚
                # 读到的完成或失败标志永远到不了回调。
                self._settle_path_switch(
                    current_path,
                    resolved,
                    has_unclosed_tail=False,
                    final_poll=final_poll,
                )
                await self._sync_and_callback(log_contents, notify=not final_poll)

                logger.info(
                    f"日志文件已滚动，切换监控目标: {current_path} -> {resolved}"
                )
                # log_contents 与 if_log_start 保留：滚动前后属于同一次运行，
                # 清空会丢掉午夜前累积的全部日志，历史记录也只剩后半截。
                read_positions[current_path] = offset, log_stat
                current_path = resolved
                # 刷新 strptime 的基准日期：BetterGI 这类无日期的时间格式靠
                # last_callback_time 补日期，若切换轮次里旧文件没有新行、没有
                # 触发回调，它仍停留在前一天，新文件首行会被归到 24 小时前，
                # check_log 随即误判超时。必须在排空旧文件之后再刷新。
                self.last_callback_time = datetime.now()
                if_mtime_checked = False
                warned_mtime_date = None
                offset, log_stat = read_positions.get(current_path, (0, None))

            # 尝试读取文件
            try:
                current_stat = current_path.stat()
                if not if_mtime_checked:
                    file_mtime_date = date.fromtimestamp(current_stat.st_mtime)
                    if file_mtime_date == date.today():
                        if_mtime_checked = True
                    else:
                        if final_poll:
                            self.finalize_latest_timestamp()
                            await self._sync_and_callback(log_contents, notify=False)
                            return
                        if warned_mtime_date != file_mtime_date:
                            logger.warning(f"日志文件今天未被修改: {file_mtime_date}")
                            warned_mtime_date = file_mtime_date
                        await self.do_callback()
                        await pause(1)
                        continue

                # 轮转或文件被替换（同一路径上换了文件身份）：滚动前后属于
                # 同一次运行，log_contents 与 if_log_start 保留不清空，否则
                # 落库历史只剩轮转后内容（跨零点实测）；被重命名的旧文件按
                # inode 在同目录找回，把未读尾部接回来。文件身份与 LogFlowMonitor
                # 共用跨平台实现，避免 POSIX 上普通追加改变 ctime 触发误轮转。
                current_id = file_identity(current_stat)
                previous_id = (
                    file_identity(log_stat) if log_stat is not None else current_id
                )
                if log_stat is not None and (
                    previous_id != current_id or log_stat.st_size > current_stat.st_size
                ):
                    if_log_start = await self._recover_rotated_tail(
                        current_path,
                        log_stat.st_ino,
                        offset,
                        log_contents,
                        if_log_start,
                        log_start_time,
                    )
                    # 无论是否找回旧文件或旧文件截断，确认切到新文件时均先结算并同步旧条目
                    self.finalize_latest_timestamp()
                    await self._sync_and_callback(log_contents, notify=not final_poll)
                    offset = 0
                    # 与上面路径切换分支同理：排空可能一行未得（旧文件在轮转
                    # 前一轮已读空），无行触发回调时 last_callback_time 仍停在
                    # 轮转前；无日期时间格式的跨零点首行会被补到 24 小时前，
                    # check_log 随即误判运行超时（ZZZ-OD 实测）。必须在找回
                    # 之后刷新
                    self.last_callback_time = datetime.now()

                log_stat = current_stat

                if log_stat.st_size < offset:
                    # 文件比记录的偏移还短，说明它被替换或截断过。按日期滚动
                    # 切回旧路径时最容易撞上：offset 是离开前记住的，而文件在
                    # 离开期间被换掉了，既有的缩水检测只比较在场期间的两次
                    # stat，对此天然失明。不归零就会永远落进下面的「无变化」
                    # 分支空转，新内容再也读不到。
                    logger.info(
                        f"日志文件已被替换或截断（{log_stat.st_size} < {offset}），从头重读"
                    )
                    self.finalize_latest_timestamp()
                    await self._sync_and_callback(log_contents, notify=not final_poll)
                    offset = 0
                    if not final_poll:
                        continue

                if log_stat.st_size <= offset:
                    if final_poll:
                        self.finalize_latest_timestamp()
                        await self._sync_and_callback(log_contents, notify=False)
                        continue
                    # 日志无变化超时调用回调
                    if time.monotonic() - self.last_callback_at > 60:
                        await self.do_callback()

                    await pause(1)
                    continue

                offset, if_log_start, read_error = await self._consume_new_lines(
                    current_path,
                    offset,
                    log_contents,
                    if_log_start,
                    log_start_time,
                    allow_partial=final_poll,
                )
                if read_error is not None:
                    if final_poll:
                        if (
                            isinstance(read_error, FileNotFoundError)
                            and log_stat is not None
                        ):
                            if_log_start = await self._recover_rotated_tail(
                                current_path,
                                log_stat.st_ino,
                                offset,
                                log_contents,
                                if_log_start,
                                log_start_time,
                            )
                        self.finalize_latest_timestamp()
                    # 已读到的行必须先同步，否则重试期间回调看不到它们
                    await self._sync_and_callback(log_contents, notify=not final_poll)
                    logger.warning(f"文件访问错误: {read_error}")
                    if final_poll:
                        return
                    if time.monotonic() - self.last_callback_at > 60:
                        await self.do_callback()
                    await pause(5)
                    continue

            except (FileNotFoundError, PermissionError) as e:
                logger.warning(f"文件访问错误: {e}")
                if final_poll:
                    if isinstance(e, FileNotFoundError) and log_stat is not None:
                        if_log_start = await self._recover_rotated_tail(
                            current_path,
                            log_stat.st_ino,
                            offset,
                            log_contents,
                            if_log_start,
                            log_start_time,
                        )
                    self.finalize_latest_timestamp()
                    await self._sync_and_callback(log_contents, notify=False)
                    return
                # 日志尚未创建或被短暂锁定时也要推进回调；否则调用方的
                # 停滞超时永远没有机会判定，任务会无限等待。
                await self.do_callback()
                await pause(5)
                continue

            # 日志变化调用回调（停止排空阶段只更新缓冲区与活跃时间，不重入业务回调覆盖已决终态）
            if final_poll:
                self.finalize_latest_timestamp()
            await self._sync_and_callback(log_contents, notify=not final_poll)
            # 读到未闭合行时偏移或内容可能未触发推进，仍需给执行侧机会检查停滞。
            if not final_poll and time.monotonic() - self.last_callback_at > 60:
                await self.do_callback()

            await pause(1)

    async def monitor_process(
        self,
        process: _ProcessOutput,
        stream: Literal["stdout", "stderr"],
    ):
        """监控进程日志"""

        logger.info(f"开始监控进程日志: {process.pid}")

        await self.update_latest_timestamp("", if_init=True)

        if hasattr(process, stream):
            process_stream = getattr(process, stream)
            if not isinstance(process_stream, asyncio.StreamReader):
                raise ValueError(f"进程没有可用的{stream}流")
        else:
            raise ValueError(f"无效的流类型: {stream}")

        self.log_contents = []

        while True:
            try:
                bline = await asyncio.wait_for(process_stream.readline(), timeout=60)
            except asyncio.TimeoutError:
                # 超时后调用回调函数
                await self.do_callback()
                continue
            except ValueError:
                # 单行超过 StreamReader 的读取上限（默认 64 KiB）时 readline 抛
                # ValueError；已读入的超限部分在抛出前被丢弃，下一次 readline 可以接着读，
                # 该行尚未到达的剩余部分会作为一条新行继续处理。
                logger.warning("进程输出中有一行超过读取上限，已丢弃超限部分")
                continue

            line = ANSI_ESCAPE_RE.sub("", decode_bytes(bline))

            self.append_line(self.log_contents, line)
            await self.update_latest_timestamp(line)

            if process_stream.at_eof():
                logger.info("监控的流已结束")
                self.finalize_latest_timestamp()
                await self.do_callback()
                break

            if time.monotonic() - self.last_callback_at > 1:
                await self.do_callback()

    async def do_callback(self):
        """安全调用回调函数"""
        self.last_callback_time = datetime.now()
        self.last_callback_at = time.monotonic()
        self._last_reported_time = self.latest_time
        try:
            if self.parse_log is None:
                await self.callback(self.log_contents, self.latest_time)
            else:
                await self.callback(
                    await asyncio.get_running_loop().run_in_executor(
                        None, self.parse_log, self.log_contents
                    ),
                    self.latest_time,
                )
        except Exception as e:
            logger.error(f"回调函数执行失败: {e}")

    def append_line(self, log_contents: list[str], line: str) -> None:
        """经日志预处理后把日志行写入日志内容

        执行顺序：日志起始判定与时间戳活跃度跟踪读取原始行 → 预处理（丢弃/改写）
        → 日志内容。因此被预处理丢弃的行不会进入任务日志、推送日志采集与成功/
        失败标志判定，但不影响 latest_time，过滤噪声行不会造成误判超时。
        未启用预处理时行为与直接 append 完全一致。
        """
        if self.line_hook is None:
            log_contents.append(line)
            return
        try:
            hooked = self.line_hook(line)
        except Exception as e:
            logger.warning(f"日志预处理执行失败: {e}")
            log_contents.append(line)
            return
        if hooked is not None:
            log_contents.append(hooked)

    def _parse_line_timestamp(self, log: str) -> datetime | None:
        """尝试按配置范围与格式解析行内时间戳；非时间戳行返回 None。"""
        with suppress(IndexError, ValueError):
            return strptime(
                log[self.time_start : self.time_end],
                self.time_format,
                self.last_callback_time,
            )
        return None

    def _flush_pending_raw_bytes(self) -> None:
        if not self._raw_line.has_data:
            return
        head, tail_digest, tail_excluded = self._raw_line.take()
        self._process_timestamp_line(
            head, tail_digest=tail_digest, tail_excluded=tail_excluded
        )

    def _try_precommit_unterminated_header(
        self, head_bytes: bytes, *, has_overflow: bool = False
    ) -> None:
        """未换行末行若可无歧义确认换头且未配置排除词，则至多预刷新一次 latest_time。"""
        if (
            self._precommitted_unterminated
            or self.time_end <= self.time_start
            or not head_bytes
            or any(self.except_logs)
        ):
            return
        candidates = _decode_partial_candidates(head_bytes)
        primary = candidates[0]
        if len(primary) <= self.time_end:
            return
        entry_time = self._parse_line_timestamp(primary)
        if entry_time is None:
            return
        is_first_header = not self._has_header and self.last_log == ""
        if not is_first_header and not (has_overflow and "\x00" not in self.last_log):
            for text in candidates:
                if len(text) <= self.time_end:
                    return
                known_prefix = (text[: self.time_start] + text[self.time_end :]).rstrip(
                    "\r\n"
                )
                if self.last_log.startswith(known_prefix):
                    return
        self._finalize_open_entry()
        self.latest_time = entry_time
        self._precommitted_unterminated = True

    def _settle_path_switch(
        self,
        leaving_path: Path,
        entering_path: Path,
        *,
        has_unclosed_tail: bool,
        final_poll: bool,
    ) -> None:
        """处理按日期切换监控路径时的时间状态结算与未闭合半行跨路径暂存/恢复。"""
        if final_poll:
            self.finalize_latest_timestamp()
            return
        if not has_unclosed_tail and not self._raw_line.has_data:
            self._finalize_open_entry()
        if self._raw_line.has_data:
            self._path_raw_lines.pop(leaving_path, None)
            self._path_raw_lines[leaving_path] = self._raw_line
            while len(self._path_raw_lines) > _MAX_STASHED_PATH_BUFFERS:
                oldest = next(iter(self._path_raw_lines))
                self._path_raw_lines.pop(oldest, None)
        self._raw_line = self._path_raw_lines.pop(
            entering_path, _RawLineBuffer(self._except_byte_patterns)
        )
        self._precommitted_unterminated = False

    async def _feed_timestamp_bytes(
        self, bline: bytes, *, allow_partial: bool = False
    ) -> None:
        """按完整物理行向活跃度跟踪器投递原始字节。

        普通轮询中未以换行符结尾的末行先缓冲原始字节：若其时间戳已可解析且头部
        确定变化则当轮提前刷新 latest_time，其余不确定的半行等待补全换行后再比对；
        超 64 KiB 单行与整行写入共用同一前缀+尾部流式摘要，块边界不影响指纹。
        """
        if not bline:
            return
        is_line_end = bline.endswith(b"\n") or allow_partial
        if not is_line_end:
            self._raw_line.feed(bline, final=False)
            self._try_precommit_unterminated_header(
                bytes(self._raw_line.head_bytes),
                has_overflow=self._raw_line.has_tail_overflow,
            )
            return
        if self._raw_line.has_data:
            self._raw_line.feed(bline, final=True)
            head, tail_digest, tail_excluded = self._raw_line.take()
            self._process_timestamp_line(
                head, tail_digest=tail_digest, tail_excluded=tail_excluded
            )
            return
        head, tail_digest, tail_excluded = _normalize_oversized_line(
            bline, self._except_byte_patterns
        )
        self._process_timestamp_line(
            head, tail_digest=tail_digest, tail_excluded=tail_excluded
        )

    def _process_timestamp_line(
        self,
        log: str,
        *,
        tail_digest: bytes | None = None,
        tail_excluded: bool = False,
    ) -> None:
        self._precommitted_unterminated = False

        if tail_digest is None and log.strip() == "":
            if not self._entry_open:
                return
            baseline = self._last_body if self._pending_time is not None else None
            if (
                self._current_body.add_blank(baseline)
                and self._pending_time is not None
            ):
                self.latest_time = self._pending_time
                self._pending_time = None
            return

        entry_time = self._parse_line_timestamp(log)
        is_excluded = tail_excluded or any(_ in log for _ in self.except_logs)

        if entry_time is not None:
            self._finalize_open_entry()
            if is_excluded:
                return

            self._entry_open = True
            self._current_body = _BodyFingerprint()
            self._current_entry_had_ignored_body = False

            log_text = (log[: self.time_start] + log[self.time_end :]).rstrip("\r\n")
            if tail_digest is not None:
                log_text = f"{log_text}\x00{tail_digest.hex()}"
            is_first_header = not self._has_header and self.last_log == ""
            self._has_header = True
            if is_first_header or log_text != self.last_log:
                self.latest_time = entry_time
                self.last_log = log_text
                self._last_body = _BodyFingerprint()
                self._pending_time = None
            else:
                self._pending_time = entry_time
            return

        if not self._entry_open:
            return
        if is_excluded:
            self._current_entry_had_ignored_body = True
            return

        body_line = log.rstrip("\r\n")
        baseline = self._last_body if self._pending_time is not None else None
        if (
            self._current_body.add_line(body_line, baseline, tail_digest=tail_digest)
            and self._pending_time is not None
        ):
            self.latest_time = self._pending_time
            self._pending_time = None

    def _finalize_open_entry(self) -> None:
        """仅结算当前已打开条目的多行正文比较状态（不强制冲刷未闭合半行字节）。"""
        if not self._entry_open:
            return
        self._entry_open = False
        if self._current_entry_had_ignored_body and not self._current_body.has_content:
            # 同头条目的正文全部命中 except_logs 时，不推进时间戳，也不覆盖上一条有效正文基线。
            self._pending_time = None
            self._current_entry_had_ignored_body = False
            return
        finalized = self._current_body.finalize()
        if self._pending_time is not None and not finalized.equals(self._last_body):
            self.latest_time = self._pending_time
        self._last_body = finalized
        self._current_body = _BodyFingerprint()
        self._pending_time = None
        self._current_entry_had_ignored_body = False

    def finalize_latest_timestamp(self) -> None:
        """结算未闭合半行与当前尚未结束的多行日志条目（幂等）。"""
        self._flush_pending_raw_bytes()
        self._precommitted_unterminated = False
        self._finalize_open_entry()

    async def update_latest_timestamp(self, log: str, if_init: bool = False) -> None:
        if if_init:
            self.latest_time = datetime.now()
            self._last_reported_time = self.latest_time
            self._reset_timestamp_state(log)
            return
        if log == "":
            return

        if len(log) > _MAX_PENDING_RAW_BYTES // 4:
            encoded = log.rstrip("\r\n").encode("utf-8")
            if len(encoded) > _MAX_PENDING_RAW_BYTES:
                tail_excluded = any(_ in log for _ in self.except_logs)
                head, tail_digest, _ = _normalize_oversized_line(encoded)
                self._process_timestamp_line(
                    head, tail_digest=tail_digest, tail_excluded=tail_excluded
                )
                return
        self._process_timestamp_line(log)

    async def _consume_new_lines(
        self,
        path: Path,
        offset: int,
        log_contents: list[str],
        if_log_start: bool,
        log_start_time: datetime,
        *,
        allow_partial: bool = False,
    ) -> tuple[int, bool, Exception | None]:
        """读取文件自 offset 起的新增行并追加到 log_contents。

        Args:
            path (Path): 日志文件路径。
            offset (int): 上次读到的字节偏移。
            log_contents (list[str]): 日志内容列表，原地追加。
            if_log_start (bool): 是否已越过本次运行的起始时刻。
            log_start_time (datetime): 本次运行的起始时刻。
            allow_partial (bool): 是否允许活跃度跟踪直接消费未换行末行（仅轮转、排空或停止时开启）。

        Returns:
            tuple[int, bool, Exception | None]: 新的字节偏移、if_log_start，以及
                读取过程中捕获的文件访问异常。异常必须在函数内捕获并连同已推进
                的进度一起回传：若让它逸出，调用方拿不到返回值，offset 会退回
                调用前，而 log_contents 已就地追加，重试时会重复摄入这些行。
        """

        try:
            async with aiofiles.open(path, "rb") as f:
                await f.seek(offset)
                async for bline in f:
                    line = decode_bytes(bline)
                    if not if_log_start:
                        with suppress(IndexError, ValueError):
                            entry_time = strptime(
                                line[self.time_start : self.time_end],
                                self.time_format,
                                self.last_callback_time,
                            )
                            # 上游日志沿用本机时钟；任务开始时刻改为带偏移后，在监控边界显式比较本地钟点。
                            comparison_start = (
                                log_start_time.astimezone().replace(tzinfo=None)
                                if log_start_time.utcoffset() is not None
                                else log_start_time
                            )
                            if entry_time > comparison_start:
                                if_log_start = True
                        if not if_log_start:
                            if not allow_partial and not bline.endswith(b"\n"):
                                # 首条日志时间戳可能跨块写入，暂不推进偏移待下一轮补全
                                break
                            offset = await f.tell()
                            continue
                    offset = await f.tell()
                    self.append_line(log_contents, line)
                    await self._feed_timestamp_bytes(bline, allow_partial=allow_partial)
        except (FileNotFoundError, PermissionError) as e:
            return offset, if_log_start, e
        return offset, if_log_start, None

    def _find_rotated_file(self, current_path: Path, old_ino: int) -> Path | None:
        """在同目录里找回被重命名的旧日志文件（重命名不改变 inode）

        固定路径监控下，脚本把正在写的日志重命名滚动（如跨零点
        ``log.txt`` → ``log.txt.YYYY-MM-DD``）后，同目录里持有旧 inode 的
        那个文件就是它：重命名前后是同一文件，离开时记录的 offset 逐字节
        对应，不依赖任何命名猜测，也不会误读同名旧残留。旧文件已被删除或
        文件系统不提供 inode（st_ino 为 0）时返回 None。
        """

        if not old_ino:
            return None
        try:
            for candidate in current_path.parent.iterdir():
                if candidate == current_path or not candidate.is_file():
                    continue
                try:
                    if candidate.stat().st_ino == old_ino:
                        return candidate
                except OSError:
                    continue
        except OSError:
            return None
        return None

    async def _recover_rotated_tail(
        self,
        current_path: Path,
        old_ino: int,
        offset: int,
        log_contents: list[str],
        if_log_start: bool,
        log_start_time: datetime,
    ) -> bool:
        """轮转后从被重命名的旧文件续读未读尾部，接回既有日志内容

        Args:
            current_path: 监控目标路径（轮转后指向新文件）
            old_ino: 轮转前记录的旧文件 inode
            offset: 离开旧文件时的读取偏移
            log_contents: 累积中的日志内容（就地追加找回的行）
            if_log_start: 是否已越过本次运行的起始时刻
            log_start_time: 本次运行的起始时刻

        Returns:
            是否已越过本次运行的起始时刻（供后续新文件读取沿用）
        """

        rotated = self._find_rotated_file(current_path, old_ino)
        if rotated is None:
            return if_log_start
        offset, if_log_start, error = await self._consume_new_lines(
            rotated,
            offset,
            log_contents,
            if_log_start,
            log_start_time,
            allow_partial=True,
        )
        if error is not None:
            logger.warning(f"轮转旧日志读取失败: {error}")
            return if_log_start
        return if_log_start

    async def _sync_and_callback(
        self,
        log_contents: list[str],
        *,
        notify: bool = True,
        notify_time_only: bool = True,
    ) -> None:
        """同步日志缓冲区并在需要时触发业务回调。

        运行期（notify=True, notify_time_only=True）在内容或活跃时间变化时均通知回调；
        停止排空期 LogMonitor 使用 notify=False 避免覆盖已决终态，而 LogFlowMonitor
        在订阅原始行时使用 notify=True, notify_time_only=False 仅交付末批新增日志正文。
        """

        content_changed = len(log_contents) != len(self.log_contents)
        if content_changed:
            self.log_contents = copy(log_contents)
        if not notify:
            return
        if content_changed or (
            notify_time_only and self.latest_time != self._last_reported_time
        ):
            await self.do_callback()

    @staticmethod
    def _report_cancelled_monitor_failure(task: asyncio.Task) -> None:
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.warning(f"日志监控取消失败: {error}")

    async def _cancel_after_failed_drain(
        self, task: asyncio.Task, *, timeout: float = _STOP_DRAIN_SECONDS
    ) -> None:
        if task.done():
            self._report_cancelled_monitor_failure(task)
            return
        task.cancel()
        try:
            await asyncio.wait((task,), timeout=timeout)
        finally:
            if task.done():
                self._report_cancelled_monitor_failure(task)
            else:
                # 保留引用和错误处理，拒绝在旧读取结束前换上新的监控任务。
                task.add_done_callback(self._report_cancelled_monitor_failure)

    async def _stop_monitored_task(
        self,
        *,
        timeout: float = _STOP_DRAIN_SECONDS,
        require_drain: bool = False,
        on_incomplete: Callable[[str], None] | None = None,
    ) -> None:
        """统一的文件/进程监控任务收尾与超时取消逻辑。"""
        task = self.task
        file_stop = self._file_stop
        if task is not None and (require_drain or file_stop is not None):
            if file_stop is not None:
                file_stop.set()
            drained = False
            try:
                done, _ = await asyncio.wait((task,), timeout=timeout)
                if done and not task.cancelled():
                    result = task.result()
                    drained = file_stop is None or result is not False
            except Exception as exc:
                logger.warning(f"日志监控末次读取失败: {exc}")
            finally:
                if not drained:
                    try:
                        if on_incomplete is not None:
                            source = "文件" if file_stop is not None else "进程"
                            on_incomplete(f"原生{source}日志未能完成末次读取")
                        logger.warning("日志监控未能完成末次读取")
                    finally:
                        await self._cancel_after_failed_drain(task, timeout=timeout)
        elif task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                logger.info("日志监控任务已中止")

    async def start_monitor_file(
        self,
        log_file_path_resolver: Callable[[], Path],
        start_time: datetime,
        initial_offset: int | None = None,
    ) -> None:
        """
        开始监控日志文件

        Args:
            log_file_path_resolver (Callable[[], Path]): 返回日志文件路径的方法；
                每轮循环重新解析，用于按日期滚动的日志
            start_time (datetime): 日志时间戳起始时间
            initial_offset (int | None): 首个监控文件的起始字节偏移，用于追加写
                且跨运行保留的日志：传入被监控进程启动前的文件长度，只有本次
                运行新写的行会被读取；为 None 时从文件头开始读
        """

        probe_path = log_file_path_resolver()
        if probe_path.is_dir():
            raise ValueError(f"日志文件不能是目录: {probe_path}")

        if self.task is not None and not self.task.done():
            await self.stop()
            if self.task is not None and not self.task.done():
                raise RuntimeError("旧日志监控仍在收尾，无法启动新监控")

        self._file_stop = asyncio.Event()
        self.task = asyncio.create_task(
            self.monitor_file(
                log_file_path_resolver,
                start_time,
                initial_offset,
                stop_event=self._file_stop,
            )
        )
        logger.info(f"日志文件监控已启动: {probe_path}")

    async def start_monitor_process(
        self,
        process: _ProcessOutput,
        stream: Literal["stdout", "stderr"] = "stdout",
    ) -> None:
        """
        开始监控进程日志

        Args:
            process: 本机进程或桌面分身进程代理
            stream (Literal["stdout", "stderr"]): 流对象
        """

        if self.task is not None and not self.task.done():
            await self.stop()
            if self.task is not None and not self.task.done():
                raise RuntimeError("旧日志监控仍在收尾，无法启动新监控")

        self._file_stop = None
        self.task = asyncio.create_task(self.monitor_process(process, stream))
        logger.info(f"进程日志监控已启动: {process.pid}")

    async def stop(self):
        """停止监控；文件监控先在限定时间内完成末次排空与活跃时间结算。"""

        logger.info("请求取消日志监控任务")
        task = self.task
        try:
            await self._stop_monitored_task(timeout=_STOP_DRAIN_SECONDS)
        finally:
            if self.task is task and (task is None or task.done()):
                self.task = None
                self._file_stop = None
        if task is not None and not task.done():
            logger.warning("日志监控仍在收尾，已保留任务等待退出")
        else:
            logger.success("日志监控任务已停止")
