"""插件工具页的独立配置。"""

from pydantic import Field

from app.config import ConfigEntry, Virtual, virtual_field

from .tag import TagItem


class ToolEntry(ConfigEntry):
    """每个工具一个实例，插件可扩展配置组和操作。"""

    class Ui(ConfigEntry.Ui):
        tag: Virtual[TagItem] = None

    ui: Ui = Field(default_factory=Ui)  # pyright: ignore[reportIncompatibleVariableOverride]

    @virtual_field("ui.tag")
    def compute_tag(self) -> TagItem | None:
        """只根据已有状态生成标签，读取时不启动任务。"""
        return None


__all__ = ["ToolEntry"]
