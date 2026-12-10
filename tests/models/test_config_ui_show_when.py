"""声明式 hint 的分组级 show_when 下发给组内字段，由前端按草稿值实时显隐。"""

from typing import Annotated

import pytest
from pydantic import Field

from app.config import ConfigEntry, ConfigGroup, ui


class InstanceFields(ConfigGroup):
    RunMode: str = Field(default="cli")


class ServerFields(ConfigGroup):
    Url: str = Field(default="http://127.0.0.1:5073")


class ModeConfig(ConfigEntry):
    Instance: InstanceFields = Field(default_factory=InstanceFields)
    Server: Annotated[ServerFields, ui(show_when={"Instance.RunMode": ["server"]})] = (
        Field(default_factory=ServerFields)
    )


def test_group_show_when_lands_on_every_hint():
    hints = ModeConfig()._get_ui_hints()["Server"]
    assert hints
    assert all(hint["show_when"] == {"Instance.RunMode": ["server"]} for hint in hints)


def test_unknown_show_when_path_is_rejected():
    with pytest.raises(ValueError, match="未声明的字段路径"):

        class Broken(ConfigEntry):
            Instance: InstanceFields = Field(default_factory=InstanceFields)
            Server: Annotated[
                ServerFields, ui(show_when={"Instance.Missing": ["server"]})
            ] = Field(default_factory=ServerFields)
