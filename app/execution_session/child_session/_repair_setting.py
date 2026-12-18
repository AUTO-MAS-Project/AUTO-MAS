"""一键修复：仅补偿本轮实际写入、且当前值仍相符的持久设置。"""

from collections.abc import Callable
from contextlib import ExitStack
from typing import TypeVar

_T = TypeVar("_T")


def apply_setting(
    rollback: ExitStack,
    read: Callable[[], _T],
    write: Callable[[_T], None],
    original: _T,
    applied: _T,
) -> None:
    """调用方持有本轮事务锁；外部工具不持有它，故比对不是原子 CAS。"""
    if read() != original:
        raise OSError("setting changed before repair")

    def restore(confirmed: bool) -> None:
        current = read()
        if current == original:
            return
        if not confirmed or current != applied:
            # 新值可能由用户或系统写入；保留它，并向调用方报告未完全恢复。
            raise OSError("setting no longer matches this repair")
        write(original)
        if read() != original:
            raise OSError("setting was not restored")

    try:
        write(applied)
    except Exception:
        # 写调用抛错时不能认领其结果；只有回读仍为原值才算没有遗留。
        rollback.callback(restore, False)
        raise
    rollback.callback(restore, True)
