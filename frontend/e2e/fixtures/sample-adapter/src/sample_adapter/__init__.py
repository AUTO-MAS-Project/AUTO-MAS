"""仅用于浏览器测试公共的托管和账号游戏绑定控件。"""

from auto_mas_core import ScriptAdapterPlugin, ScriptTypeDecl, TaskMode, UserExpander

from tests.support.script_adapter import SampleConfig, SampleUserConfig


class SampleExpander(UserExpander[SampleConfig]):
    def build_worker(self, user, config, *, device=None):
        raise NotImplementedError("仅测试编辑器")


class SampleAdapter(ScriptAdapterPlugin):
    script_type_key = "Sample"
    decl = ScriptTypeDecl(
        script_type=SampleConfig,
        user_type=SampleUserConfig,
        expander_class=SampleExpander,
        supported_modes=(TaskMode.SCRIPT_VIEW,),
    )


PLUGIN = SampleAdapter
