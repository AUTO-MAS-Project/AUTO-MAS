"""验收脚本共用的错误类型、数据结构与证据选择。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from packaging.version import Version


class InputError(ValueError):
    """参数、宿主、清单或证据输入无效。"""


class ToolError(RuntimeError):
    """uv 等执行工具不可用或无法完成。"""


@dataclass(frozen=True)
class Inventory:
    """受维护插件与共享库清单。"""

    plugins: dict[str, str]
    libraries: tuple[str, ...]

    def items(self) -> list[tuple[str, str | None]]:
        """按清单顺序返回发行名与预期插件 ID（共享库为 None）。"""
        return [
            *self.plugins.items(),
            *((package, None) for package in self.libraries),
        ]

    def packages(self) -> set[str]:
        """返回全部受维护发行名。"""
        return set(self.plugins) | set(self.libraries)


@dataclass(frozen=True)
class Evidence:
    """T04 合规检查中实际受检制品的摘要声明。"""

    filename: str
    version: Version
    sha256: str
    tags: frozenset


def filename_safe(filename: str) -> bool:
    """拒绝含路径分隔符或父目录跳转的远端文件名。"""
    return bool(filename) and not any(token in filename for token in ("/", "\\", ".."))


def tag_rank(tags: frozenset, rank: dict[Any, int]) -> int | None:
    """返回 wheel 标签在当前解释器兼容序列中的最优名次。"""
    ranks = [rank[tag] for tag in tags if tag in rank]
    return min(ranks) if ranks else None


def select_evidence(
    entries: list[Evidence], rank: dict[Any, int]
) -> tuple[Evidence | None, str | None]:
    """按平台优先级挑选同一制品的 T04 证据；无兼容条目或同优先级冲突时给出原因。"""
    if not entries:
        return None, None
    ranked = [
        (value, entry)
        for entry in entries
        if (value := tag_rank(entry.tags, rank)) is not None
    ]
    if not ranked:
        return None, "incompatible"
    best = min(value for value, _ in ranked)
    unique = {
        (entry.filename, entry.sha256): entry
        for value, entry in ranked
        if value == best
    }
    if len(unique) > 1:
        return None, "conflict"
    return next(iter(unique.values())), None
