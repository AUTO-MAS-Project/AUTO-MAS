"""提供无需游戏或脚本进程的示例执行器。"""

from auto_mas_core import ScriptViewWorker, TaskUserItem, UserEntry, UserExpander

from .config import ExampleScriptConfig


class ExampleWorker(ScriptViewWorker):
    async def main_logic(self) -> None:
        await self.expander.record_user_state(
            self.user_info, status="跳过", reason="示例执行器未接入脚本"
        )


class ExampleExpander(UserExpander[ExampleScriptConfig]):
    def build_worker(
        self, user: TaskUserItem, config: UserEntry | None, *, device=None
    ) -> ExampleWorker:
        return ExampleWorker(expander=self, user=user, config=config, device=device)
