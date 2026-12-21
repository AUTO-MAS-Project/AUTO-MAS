"""不依赖自定义前端的工具示例。"""

from auto_mas_core import (
    ConfigGroup,
    TagItem,
    ToolDecl,
    ToolEntry,
    ToolPlugin,
    Trigger,
    trigger_field,
    virtual_field,
)
from pydantic import Field


class CounterTool(ToolEntry):
    class Counter(ConfigGroup):
        count: int = Field(default=0, ge=0, description="计数")
        reset: Trigger = Field(default=None, description="清零")

    counter: Counter = Field(default_factory=Counter, description="计数器")

    @virtual_field("ui.tag")
    def compute_tag(self) -> TagItem:
        return TagItem(text=str(self.counter.count), color="blue")

    @trigger_field("counter.reset")
    async def reset_count(self) -> None:
        self.counter.count = 0
        await self.commit()


class Plugin(ToolPlugin):
    tool_type_key = "example_counter"
    decl = ToolDecl(tool_class=CounterTool)


PLUGIN = Plugin
