"""插件安装的实时进度文案：供背景任务状态与界面读取。

安装流程在解析依赖、下载安装包、写入依赖等节点调用 ``note`` 更新当前步骤；
``on_uv_line`` 解析 uv 输出到 stderr 的进度行。只有安装期间（``begin`` 与
``end`` 之间）才记录，其他流程调用 ``resolve_environment`` 时保持静默。
"""

from __future__ import annotations

import re
from threading import Lock

_lock = Lock()
_active = False
_text: str | None = None
_total = 0
_written = 0

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_DOWNLOADING = re.compile(r"^Downloading\s+(?P<name>\S+)\s+\((?P<size>[^)]+)\)")
_PREPARED = re.compile(r"^Prepared\s+\d+\s+packages?")
_INSTALLED = re.compile(r"^Installed\s+(?P<count>\d+)\s+packages?")
_PLUS = re.compile(r"^\+\s*(?P<spec>\S+)")


def begin(text: str) -> None:
    global _active, _text, _total, _written
    with _lock:
        _active = True
        _text = text
        _total = 0
        _written = 0


def end() -> None:
    global _active, _text, _total, _written
    with _lock:
        _active = False
        _text = None
        _total = 0
        _written = 0


def note(text: str) -> None:
    """更新当前步骤文案；不在安装期间时静默忽略。"""
    global _text
    with _lock:
        if _active:
            _text = text


def current() -> str | None:
    with _lock:
        return _text if _active else None


def _handle_line(line: str) -> None:
    global _text, _total, _written
    text = _ANSI.sub("", line).strip()
    if not text:
        return
    if match := _DOWNLOADING.match(text):
        note(f"正在下载 {match.group('name')}（{match.group('size').strip()}）…")
        return
    if _PREPARED.match(text):
        note("正在解包并准备依赖…")
        return
    if match := _INSTALLED.match(text):
        count = int(match.group("count"))
        with _lock:
            if not _active:
                return
            _total = count
            _written = 0
            _text = f"正在写入依赖（0/{count}）…" if count > 1 else "正在写入依赖…"
        return
    if match := _PLUS.match(text):
        with _lock:
            if not _active:
                return
            _written += 1
            if _total > 1:
                _text = f"正在写入依赖（{_written}/{_total}）：{match.group('spec')}"
            else:
                _text = f"正在写入依赖：{match.group('spec')}"


def on_uv_line(chunk: str) -> None:
    """把 uv 输出的一行或多行文本转成面向界面的进度文案；不认识的行忽略。"""
    try:
        for line in chunk.splitlines() or (chunk,):
            _handle_line(line)
    except Exception:
        # 进度只做展示，解析失败不能影响安装本身。
        return
