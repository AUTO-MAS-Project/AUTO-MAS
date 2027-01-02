"""记录普通 SDK 生命周期、实际执行位置和业务数据。"""

from typing import Any

from auto_mas_core import ConfigGroup, TaskMode, current_execution_session
from auto_mas_core.adapters.script import ScriptAdapterPlugin, ScriptTypeDecl
from pydantic import ConfigDict, Field

from examples.minimal_adapter import DemoExpander, DemoScript, DemoUser, DemoWorker


class Data(ConfigGroup):
    model_config = ConfigDict(serialize_by_alias=True)
    code: int = Field(default=0, serialization_alias="public_code")
    params: dict[str, Any] = Field(default_factory=dict)


class Script(DemoScript):
    data: Data = Field(default_factory=Data)


class Worker(DemoWorker):
    async def check(self):
        self.expander.trace.append("L4.check")

    async def prepare(self):
        self.expander.trace.append("L4.prepare")

    async def main_logic(self):
        self.expander.sessions.append(current_execution_session())
        self.expander.trace.append("L4.main_logic")
        await super().main_logic()

    async def finish(self):
        self.expander.trace.append("L4.finish")


class Expander(DemoExpander):
    async def check(self):
        self.sessions = [current_execution_session()]
        self.trace = ["L3.check"]

    async def prepare(self):
        self.trace.append("L3.prepare")

    def build_worker(self, user, config, *, device):
        self.trace.append("L3.build_worker")
        return Worker(self, user, config, device=device)

    async def finish(self):
        self.trace.append("L3.finish")
        data = self.script_config.data
        data.params = {
            **data.params,
            "trace": self.trace,
            "code": data.code,
            "sessions": [*self.sessions, current_execution_session()],
        }
        await self.script_config.commit()


class PLUGIN(ScriptAdapterPlugin):
    script_type_key = "LifecycleDemo"
    decl = ScriptTypeDecl(
        script_type=Script,
        user_type=DemoUser,
        expander_class=Expander,
        supported_modes=(TaskMode.AUTO_PROXY,),
    )
