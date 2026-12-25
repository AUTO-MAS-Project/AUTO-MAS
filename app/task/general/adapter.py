"""General 随宿主提供，执行和分身复用同一份专项声明。"""

from app.models.config import GeneralConfig, GeneralUserConfig, UniversalPlanConfig
from app.plugin.base.script import (
    ExecutionSessionCheckContext,
    ScriptAdapterPlugin,
    ScriptTypeDecl,
)

from .manager import GeneralExpander
from .tools.restore_service import RESTORE_POOLS


def check_session(config: GeneralConfig, context: ExecutionSessionCheckContext):
    # 脚本和原生配置需要当前登录用户的文件权限。跨用户会话尚未提供文件交接。
    script = config.Script
    if context.session.kind != "child_session" or not (
        script.ScriptPath and script.ConfigPath and script.LogPath
    ):
        return "unsupported_config"
    # 分身只挂载客户端游戏，不能把缺失的模拟器句柄解释为无需启动游戏。
    if config.Game.Enabled:
        from app.core import Config

        if config.Game.Type != "Client" or config.game.game_id == "-":
            return "unsupported_config"
        # 准入阶段尚无本轮账号清单，显式覆盖也必须能挂载到分身。
        for binding in (config.game, *(user.game for user in config.users.values())):
            if binding.game_id in ("-", "@parent"):
                continue
            target = Config.GameConfig.get(binding.game_id)
            if (
                binding.device_id == "-"
                or target is None
                or target.info.type != "client"
            ):
                return "unsupported_config"
    return None


class GeneralAdapter(ScriptAdapterPlugin):
    script_type_key = "General"
    decl = ScriptTypeDecl(
        script_type=GeneralConfig,
        user_type=GeneralUserConfig,
        plan_type=UniversalPlanConfig,
        expander_class=GeneralExpander,
        restore_pools=tuple(RESTORE_POOLS),
        new_user_defaults=lambda: {"Info": {"Base": "native"}},
        execution_session_check=check_session,
    )
