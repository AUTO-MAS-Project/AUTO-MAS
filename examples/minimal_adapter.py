"""最小自动代理示例。将账号名写入本轮结果。"""

from auto_mas_core import ConfigCollection, ScriptEntry, TaskMode, UserEntry, collection
from auto_mas_core.adapters.script import (
    AutoProxyWorker,
    ScriptAdapterPlugin,
    ScriptTypeDecl,
    UserExpander,
)


class DemoUser(UserEntry):
    pass


class DemoScript(ScriptEntry):
    users: ConfigCollection[DemoUser] = collection(DemoUser)


class DemoWorker(AutoProxyWorker):
    async def main_logic(self):
        account = self.user_config
        if not isinstance(account, DemoUser):
            raise ValueError("请选择账号")
        account.info.last_result = f"已处理 {account.info.name}"
        await account.commit()
        await self.user_info.set_state(status="完成")


class DemoExpander(UserExpander[DemoScript]):
    def build_worker(self, user, config, *, device):
        return DemoWorker(self, user, config, device=device)


class PLUGIN(ScriptAdapterPlugin):
    script_type_key = "MinimalDemo"
    decl = ScriptTypeDecl(
        script_type=DemoScript,
        user_type=DemoUser,
        expander_class=DemoExpander,
        supported_modes=(TaskMode.AUTO_PROXY,),
    )
