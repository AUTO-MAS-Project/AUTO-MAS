"""工具箱入口与工具配置声明。"""

from dataclasses import dataclass
from typing import Any, ClassVar

from app.models.config.plugin_tool import ToolEntry

from .extension import ExtensionPlugin


@dataclass(frozen=True)
class ToolDecl:
    tool_class: type[ToolEntry]


class ToolPlugin(ExtensionPlugin):
    """插件自身设置仍通过 config_class 声明。"""

    tool_type_key: ClassVar[str] = ""
    decl: ClassVar[ToolDecl]

    def __init__(self, config: Any = None, record: Any = None) -> None:
        super().__init__(config=config, record=record)
        key = self.tool_type_key
        if not isinstance(key, str) or not key or key != key.strip():
            raise ValueError("工具插件须声明非空 tool_type_key")
        decl = getattr(self, "decl", None)
        if (
            not isinstance(decl, ToolDecl)
            or not isinstance(decl.tool_class, type)
            or not issubclass(decl.tool_class, ToolEntry)
        ):
            raise ValueError("工具插件须以 ToolDecl 声明 ToolEntry 配置类型")
