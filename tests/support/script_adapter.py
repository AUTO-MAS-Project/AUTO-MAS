"""宿主契约测试用专项类型。旧分组覆盖跨版本激活，账号使用插件公共字段。"""

from typing import Annotated, Literal

from pydantic import Field

from app.config import (
    ConfigCollection,
    ConfigGroup,
    UiVisibility,
    collection,
    config_manager,
    legacy,
    ui,
)
from app.models.config import AccountGameBinding, GameBinding, ScriptEntry, UserEntry


class SampleUserConfig(UserEntry):
    class Metadata(UserEntry.Info):
        name: Annotated[str, legacy(group="Info", name="Name")] = "账号"
        mode: Annotated[
            Literal["native", "independent", "shared"],
            legacy(group="Info", name="Base"),
        ] = "independent"

    info: Metadata = Field(default_factory=Metadata)
    game: Annotated[
        AccountGameBinding,
        ui(visibility=lambda account: account.parent.parent._game_visibility()),
    ] = Field(default_factory=AccountGameBinding)


class SampleConfig(ScriptEntry):
    class Metadata(ScriptEntry.Info):
        name: Annotated[str, legacy(group="Info", name="Name")] = "测试托管"

    class GameOptions(ConfigGroup):
        Enabled: bool = False
        WaitTime: int = 0

    class RunOptions(ConfigGroup):
        ExecutionSession: Annotated[
            Literal["main", "desktop"], ui(visibility=UiVisibility.HIDE)
        ] = "main"
        Timeout: int = 1

    info: Metadata = Field(default_factory=Metadata)
    Run: RunOptions = Field(default_factory=RunOptions)
    Game: GameOptions = Field(default_factory=GameOptions)
    game: Annotated[
        GameBinding, ui(visibility=lambda script: script._game_visibility())
    ] = Field(default_factory=GameBinding)
    users: Annotated[
        ConfigCollection[SampleUserConfig], legacy(group="", name="UserData")
    ] = collection(SampleUserConfig)

    async def update(self, other, *, check_visibility=True):
        async with config_manager.transaction():
            await super().update(other, check_visibility=check_visibility)

    def _game_visibility(self):
        return UiVisibility.SHOW if self.Game.Enabled else UiVisibility.HIDE
