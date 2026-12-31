"""宿主升级兼容性预检，不更改运行环境。"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .precheck import CoreCompat, check_core, precheck_core_bump


def __getattr__(name: str):
    # 独立发行查询只需要 ops 的源列表，不能引入预检日志与宿主运行环境。
    if name in __all__:
        from . import precheck

        return getattr(precheck, name)
    raise AttributeError(name)


__all__ = ["CoreCompat", "check_core", "precheck_core_bump"]
