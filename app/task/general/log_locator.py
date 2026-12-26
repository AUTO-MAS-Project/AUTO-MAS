"""通用脚本运行与编辑预览共享文件名匹配，分别决定何时使用候选文件。"""

import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from app.utils.common.log.monitor import strptime

_PREFIX_SENTINEL = "******"

_STRPTIME_DIRECTIVES: dict[str, str] = {
    "%Y": r"\d{4}",
    "%y": r"\d{2}",
    "%m": r"\d{1,2}",
    "%d": r"\d{1,2}",
    "%H": r"\d{1,2}",
    "%I": r"\d{1,2}",
    "%M": r"\d{1,2}",
    "%S": r"\d{1,2}",
    "%f": r"\d+",
    "%j": r"\d{1,3}",
    "%U": r"\d{1,2}",
    "%W": r"\d{1,2}",
    "%w": r"\d",
    "%A": r"\w+",
    "%a": r"\w+",
    "%B": r"\w+",
    "%b": r"\w+",
    "%p": r"[APap][Mm]",
    "%%": r"%",
}


def _format_to_prefix_regex(fmt: str) -> re.Pattern[str]:
    """strptime format（不含 ****** 哨兵）→ 前缀匹配正则。"""
    parts: list[str] = []
    i = 0
    while i < len(fmt):
        if fmt[i] == "%" and i + 1 < len(fmt):
            d = fmt[i : i + 2]
            if d in _STRPTIME_DIRECTIVES:
                parts.append(_STRPTIME_DIRECTIVES[d])
                i += 2
                continue
        parts.append(re.escape(fmt[i]))
        i += 1
    return re.compile("^" + "".join(parts))  # 不加 $ → re.match 做前缀匹配


@dataclass(frozen=True)
class Candidate:
    path: Path
    time: datetime
    number: int


class LogLocator:
    def __init__(self, sample: Path, fmt: str):
        self.sample = sample
        self.prefix = None
        self.format = fmt or sample.name
        if fmt and fmt.endswith(_PREFIX_SENTINEL):
            self.format = fmt[: -len(_PREFIX_SENTINEL)]
            self.prefix = _format_to_prefix_regex(self.format)
        elif fmt:
            try:
                datetime.strptime(sample.stem, fmt)
            except ValueError:
                pass  # 格式可能已包含完整后缀
            else:
                self.format += sample.suffix

    def _files(self, preview: bool) -> Iterator[Path]:
        try:
            entries = os.scandir(self.sample.parent)
        except FileNotFoundError:
            # 有些脚本首次写日志时才创建目录，按暂无日志处理。
            return
        with entries:
            for index, entry in enumerate(entries):
                if preview and index >= 10000:
                    raise OverflowError("日志目录文件过多")
                if preview and entry.is_symlink():
                    continue
                if entry.is_file():
                    yield Path(entry.path)

    def candidates(
        self, reference: datetime, *, preview: bool = False
    ) -> Iterator[Candidate]:
        for path in self._files(preview):
            name = path.name
            number = 0
            if self.prefix:
                if preview and path.suffix.lower() != self.sample.suffix.lower():
                    continue
                match = self.prefix.match(name)
                if not match:
                    continue
                tail = name[match.end() :].rsplit(".", 1)[0]
                digits = re.search(r"(\d+)\s*$", tail)
                number = int(digits[1]) if digits else 0
                name = match[0]
            try:
                parsed = strptime(name, self.format, reference)
            except ValueError:
                continue
            yield Candidate(path, parsed, number)

    def running_candidate(self, reference: datetime) -> Candidate | None:
        files = self.candidates(reference)
        if not self.prefix:
            return next((item for item in files if item.time >= reference), None)
        return max(
            (
                item
                for item in files
                if item.time.date() == reference.date() and item.number > 0
            ),
            key=lambda item: item.number,
            default=None,
        )

    def latest(self, reference: datetime) -> Path | None:
        item = max(
            self.candidates(reference, preview=True),
            # 缺年/缺日格式按 reference 补齐后会把跨年/昨夜旧日志落到未来，优先未超过当前的候选。
            key=lambda item: (
                item.time <= reference,
                item.time,
                item.number,
                item.path.stat().st_mtime_ns,
                item.path.name,
            ),
            default=None,
        )
        return item.path if item else None
