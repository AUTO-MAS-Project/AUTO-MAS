"""真实宿主模块 app.config.errors 的 SDK 导出。"""

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.config.errors import *  # noqa: F403 - SDK 整包静态再导出，复用宿主自身的公开符号声明。
else:

    def __getattr__(name: str) -> Any:
        """按需从宿主 app.config.errors 取得同名异常类型。"""
        return getattr(import_module("app.config.errors"), name)
