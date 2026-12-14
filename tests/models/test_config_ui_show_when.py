"""声明式 hint 的分组级 show_when 下发给组内字段，由前端按草稿值实时显隐。"""

from typing import Annotated, Literal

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


class TypedInstanceFields(ConfigGroup):
    Mode: Literal[1, "1"] = Field(default=1)


class TypedModeConfig(ConfigEntry):
    Instance: TypedInstanceFields = Field(default_factory=TypedInstanceFields)
    Server: Annotated[ServerFields, ui(show_when={"Instance.Mode": [1]})] = Field(
        default_factory=ServerFields
    )


def test_group_show_when_lands_on_every_hint():
    hints = ModeConfig()._get_ui_hints()["Server"]
    assert hints
    assert all(hint["show_when"] == {"Instance.RunMode": ["server"]} for hint in hints)


def test_options_keep_original_type():
    """数字与同值文字是两个选项，前端按原类型比较才能区分。"""
    hints = TypedModeConfig()._get_ui_hints()["Instance"]
    options = next(hint for hint in hints if hint["field"] == "Mode")["options"]
    assert options == [{"value": 1}, {"value": "1"}]


def test_unknown_show_when_path_is_rejected():
    with pytest.raises(ValueError, match="未声明的字段路径"):

        class Broken(ConfigEntry):
            Instance: InstanceFields = Field(default_factory=InstanceFields)
            Server: Annotated[
                ServerFields, ui(show_when={"Instance.Missing": ["server"]})
            ] = Field(default_factory=ServerFields)


@pytest.mark.parametrize("span", [0, 25, True, 1.5])
def test_invalid_field_span_is_rejected(span):
    with pytest.raises(ValueError, match="1 到 24"):
        ui(span=span)


def test_field_span_is_preserved_in_hint():
    class Fields(ConfigGroup):
        path: Annotated[str, ui(span=18)] = Field(default="")

    class Entry(ConfigEntry):
        info: Fields = Field(default_factory=Fields)

    assert Entry()._get_ui_hints()["info"][0]["span"] == 18
