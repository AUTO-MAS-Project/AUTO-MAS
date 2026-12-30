"""宿主升级兼容性预检，不更改运行环境。"""

from .precheck import CoreCompat, check_core, precheck_core_bump

__all__ = ["CoreCompat", "check_core", "precheck_core_bump"]
