"""通用托管文件名格式；运行时等待新日志，编辑器只是读取现有日志。"""

import re
from collections.abc import Iterator
from contextlib import suppress
from datetime import datetime
from pathlib import Path

from pydantic import TypeAdapter

from app.config.types import FilePath
from app.utils.common.log.monitor import strptime

PREFIX_SENTINEL = "******"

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


def format_to_prefix_regex(fmt: str) -> re.Pattern[str]:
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


def normalize_log_format(sample: Path, fmt: str) -> str:
    if not fmt:
        return sample.name
    if not fmt.endswith(PREFIX_SENTINEL):
        with suppress(ValueError):
            datetime.strptime(sample.stem, fmt)
            return f"{fmt}{sample.suffix}"
    return fmt


def dated_log_files(
    directory: Path, fmt: str, reference: datetime
) -> Iterator[tuple[datetime, Path]]:
    for path in directory.iterdir():
        if path.is_file():
            with suppress(ValueError):
                yield strptime(path.name, fmt, reference), path


def numbered_log_suffix(tail: str) -> int:
    match = re.search(r"(\d+)\s*$", tail.rsplit(".", 1)[0])
    return int(match.group(1)) if match else 0


def numbered_log_files(
    directory: Path, fmt: str, reference: datetime
) -> Iterator[tuple[datetime, int, Path]]:
    prefix_fmt = fmt[: -len(PREFIX_SENTINEL)]
    pattern = format_to_prefix_regex(prefix_fmt)
    for path in directory.iterdir():
        if not path.is_file():
            continue
        match = pattern.match(path.name)
        if match:
            suffix = numbered_log_suffix(path.name[match.end() :])
            if suffix:
                with suppress(ValueError):
                    yield strptime(match.group(0), prefix_fmt, reference), suffix, path


def resolve_log_preview(sample: Path, fmt: str) -> Path | None:
    """优先保留用户选定的样例；文件轮换后才查找同目录最新匹配文件。"""
    if sample.is_file():
        return sample
    if sample.exists() or not fmt or not sample.parent.is_dir():
        return None

    fmt = normalize_log_format(sample, fmt)
    reference = datetime.now()
    matches = (
        numbered_log_files(sample.parent, fmt, reference)
        if fmt.endswith(PREFIX_SENTINEL)
        else (
            (date, 0, path)
            for date, path in dated_log_files(sample.parent, fmt, reference)
        )
    )
    # 按原日志字段的已存在文件路径规则校验；限定已保存目录，不跟随其它目录的链接。
    file_path = TypeAdapter(FilePath)
    latest = max(
        (
            (date, suffix, path)
            for date, suffix, path in matches
            if (resolved := file_path.validate_python(path)) is not None
            and resolved.parent == sample.parent
        ),
        key=lambda item: (item[0], item[1], item[2].name),
        default=None,
    )
    return latest[2] if latest is not None else None
