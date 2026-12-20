"""AUTO-MAS plugin declaration for AzurPilot."""

from auto_mas_core import ScriptAdapterPlugin, ScriptTypeDecl, TaskMode, plugin_route
from auto_mas_core.host.models_schema import ComboBoxItem, ComboBoxOut

from .config import AzurPilotScriptConfig, AzurPilotUserConfig
from .expander import AzurPilotExpander


class AzurPilotAdapterPlugin(ScriptAdapterPlugin):
    script_type_key = "AzurPilot"
    decl = ScriptTypeDecl(
        script_type=AzurPilotScriptConfig,
        user_type=AzurPilotUserConfig,
        plan_type=None,
        expander_class=AzurPilotExpander,
        supported_modes=(TaskMode.AUTO_PROXY, TaskMode.SCRIPT_VIEW),
        new_user_defaults=lambda: {
            "info": {
                "name": "AzurPilot",
                "instance": "ap",
                "task": "alas",
                "enabled": True,
            }
        },
    )

    @plugin_route("/options/tasks")
    def tasks(self) -> ComboBoxOut:
        """Common AP task names; custom names remain valid in the text field."""

        return ComboBoxOut(
            data=[
                ComboBoxItem(value=value, label=value)
                for value in ("alas", "commission", "event", "research")
            ]
        )


__all__ = ["AzurPilotAdapterPlugin"]
