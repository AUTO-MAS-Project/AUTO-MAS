"""声明式表单的分组展示顺序由 ui_group_order 决定。"""

import pytest
from pydantic import Field

from app.config import ConfigEntry, ConfigGroup, DeclarativeBlock, HostBlock


class AlphaGroup(ConfigGroup):
    Value: str = Field(default="")


class BetaGroup(ConfigGroup):
    Value: str = Field(default="")


class GammaGroup(ConfigGroup):
    Value: str = Field(default="")


class OrderedConfig(ConfigEntry):
    ui_group_order = ("Gamma", "Alpha")

    Alpha: AlphaGroup = Field(default_factory=AlphaGroup)
    Beta: BetaGroup = Field(default_factory=BetaGroup)
    Gamma: GammaGroup = Field(default_factory=GammaGroup)


def test_declared_groups_lead_and_rest_follow():
    assert list(OrderedConfig()._get_ui_hints()) == ["Gamma", "Alpha", "Beta"]


def test_unknown_or_duplicated_group_is_rejected():
    with pytest.raises(ValueError, match="未声明的分组"):

        class Unknown(ConfigEntry):
            ui_group_order = ("Missing",)

            Alpha: AlphaGroup = Field(default_factory=AlphaGroup)

    with pytest.raises(ValueError, match="分组重复"):

        class Duplicated(ConfigEntry):
            ui_group_order = ("Alpha", "Alpha")

            Alpha: AlphaGroup = Field(default_factory=AlphaGroup)


def test_conflicts_with_ui_blocks():
    with pytest.raises(ValueError, match="不能与 ui_blocks 共用"):

        class Blocked(ConfigEntry):
            ui_group_order = ("Alpha",)
            ui_blocks = (HostBlock("game_binding"), DeclarativeBlock(("Alpha",)))

            Alpha: AlphaGroup = Field(default_factory=AlphaGroup)
