"""注册专项类型和预设选项接口。"""

from typing import get_args

from auto_mas_core import ScriptAdapterPlugin, ScriptTypeDecl, TaskMode, plugin_route
from auto_mas_core.host.models_schema import ComboBoxItem, ComboBoxOut

from .config import (
    ExamplePlanConfig,
    ExampleScriptConfig,
    ExampleUserConfig,
    PresetName,
)
from .expander import ExampleExpander


class ExampleAdapterPlugin(ScriptAdapterPlugin):
    script_type_key = "Example"
    decl = ScriptTypeDecl(
        script_type=ExampleScriptConfig,
        user_type=ExampleUserConfig,
        plan_type=ExamplePlanConfig,
        expander_class=ExampleExpander,
        supported_modes=(TaskMode.SCRIPT_VIEW,),
    )

    @plugin_route("/options/presets")
    def presets(self) -> ComboBoxOut:
        return ComboBoxOut(
            data=[
                ComboBoxItem(value=value, label=value) for value in get_args(PresetName)
            ]
        )
