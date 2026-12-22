"""明日方舟 macOS 原生执行器。"""

from typing import Literal

from auto_mas_core import (
    ScriptAdapterPlugin,
    ScriptTypeDecl,
    TaskMode,
    plugin_route,
)
from auto_mas_core.host.models_schema import ComboBoxItem, ComboBoxOut
from fastapi import Request
from maa_mac_common import account_choices

from .config import MaaCliConfig, MaaCliUserConfig
from .worker import MaaCliExpander


class MaaCliPlugin(ScriptAdapterPlugin):
    script_type_key = "MaaCli"
    decl = ScriptTypeDecl(
        script_type=MaaCliConfig,
        user_type=MaaCliUserConfig,
        expander_class=MaaCliExpander,
        supported_modes=(TaskMode.AUTO_PROXY,),
    )

    async def _options(
        self, request: Request, group: Literal["tasks", "profiles"]
    ) -> ComboBoxOut:
        names = await account_choices(
            request, MaaCliConfig, "maa-cli", lambda script: script.choices(group)
        )
        return ComboBoxOut(
            data=[ComboBoxItem(value=name, label=name) for name in names]
        )

    @plugin_route("/options/tasks")
    async def tasks(self, request: Request) -> ComboBoxOut:
        return await self._options(request, "tasks")

    @plugin_route("/options/profiles")
    async def profiles(self, request: Request) -> ComboBoxOut:
        return await self._options(request, "profiles")


PLUGIN_API_VERSION = "6"
PLUGIN = MaaCliPlugin
