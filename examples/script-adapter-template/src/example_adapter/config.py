"""声明托管、账号和计划的纯配置模型。"""

from typing import Annotated, Literal
from uuid import UUID

from auto_mas_core import (
    ConfigCollection,
    ConfigGroup,
    ConfigTableColumn,
    PlanEntry,
    ScriptEntry,
    UserEntry,
    collection,
    select,
    ui,
)
from auto_mas_core.host.config import ref
from auto_mas_core.host.models_config_queue import Webhook
from pydantic import Field

PresetName = Literal["balanced", "thorough"]


class TaskColumn(ConfigTableColumn):
    _table_key = "tasks"
    _table_transpose = True

    Enabled: bool = Field(default=True, description="启用任务")
    Count: int = Field(default=1, ge=0, description="执行次数")


class ExamplePlanConfig(PlanEntry):
    First: TaskColumn = Field(default_factory=TaskColumn, description="任务一")
    Second: TaskColumn = Field(default_factory=TaskColumn, description="任务二")


class ExampleUserConfig(UserEntry):
    class AccountInfo(UserEntry.Info):
        plan_id: Annotated[
            UUID | str,
            select(endpoint="/api/plugin/options/plans"),
            ref("PlanConfig", entry_types=(ExamplePlanConfig,)),
        ] = Field(default="-", description="关联计划")

    info: AccountInfo = Field(default_factory=AccountInfo, description="账号信息")
    # 宿主的 Webhook 管理块沿用这个集合字段名。
    Notify_CustomWebhooks: ConfigCollection[Webhook] = collection(Webhook)


class ExampleScriptConfig(ScriptEntry):
    class RunFields(ConfigGroup):
        Preset: Annotated[
            PresetName, select(option_source="presets"), ui(widget="segmented")
        ] = Field(default="balanced", description="运行预设")

    Run: RunFields = Field(default_factory=RunFields, description="运行设置")
    users: ConfigCollection[ExampleUserConfig] = collection(ExampleUserConfig)
