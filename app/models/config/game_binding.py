"""配置声明游戏选择、显式继承和只读设备期望。"""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, ValidationInfo, field_validator

from app.config import (
    ConfigEntry,
    ConfigGroup,
    NodeState,
    UiVisibility,
    Virtual,
    config_manager,
    ref,
    select,
    ui,
    virtual_field,
)
from app.config.fields.hints import UiHintsMap
from app.config.fields.ref import RefDeleteAction
from app.config.task_fields import _TaskField


async def clear_deleted_target(entry, event):
    await entry.update(
        type(entry).model_validate(
            {"game": {"game_id": "-", "device_id": "-", "unavailable_reason": ""}}
        ),
        check_visibility=False,
    )


class _GameBindingFields(ConfigGroup):
    unavailable_reason: Annotated[str, ui(visibility=UiVisibility.DISABLE)] = Field(
        default="", description="升级时无法解析的目标，需重新选择"
    )
    game_id: Annotated[
        UUID | str,
        ref(
            "games",
            default="-",
            display_field="info.name",
            on_delete=RefDeleteAction.CUSTOM,
            on_delete_callback=clear_deleted_target,
        ),
    ] = Field(default="-", description="游戏目标；- 表示未选择")
    expect: Virtual[object] = Field(default=None, description="当前配置的设备期望")
    device_id: Annotated[
        UUID | Literal["-"],
        select(endpoint="/api/plugin/options/devices"),
        ui(deps=["game.game_id"]),
    ] = Field(default="-", description="所选游戏的设备")

    @field_validator("game_id", mode="before")
    @classmethod
    def validate_game_target(cls, value, info: ValidationInfo):
        entry = (info.context or {}).get("entry")
        if (
            entry is None
            or entry.activation_state != NodeState.ACTIVE
            or value in ("-", "@parent")
        ):
            return value
        game = config_manager.get_collection("games").get(value)
        if game is None:
            raise ValueError("所选游戏目标不存在")
        reference = type(entry)._cfg_ref_specs.get(("game", "game_id"))
        if reference is not None and not reference.accepts(game):
            raise ValueError("所选游戏目标类型不符合配置要求")
        from app.core import Config, GameManager

        if GameManager.game_type_key(game) == "avd":
            script = entry
            if isinstance(entry.game, AccountGameBinding):
                script = entry.parent.parent if entry.parent is not None else None
            if not isinstance(
                script, GameBindingOwner
            ) or not Config.script_supports_mod_avd(script):
                raise ValueError("当前专项不支持 ModAVD")
        return value

    @field_validator("device_id")
    @classmethod
    def validate_device(cls, value, info: ValidationInfo):
        entry = (info.context or {}).get("entry")
        if (
            value == "-"
            or entry is None
            or entry.activation_state == NodeState.INACTIVE
        ):
            return value
        # 盘上已有的绑定加载时放行：目标已删除（ref 回落为「-」）、设备已不存在
        # 或是墓碑（托管配置保存后删掉的实例），都由宿主随后规整；在这里拒绝
        # 会让整条托管读不进来。用户保存时照旧拒绝。
        loading = entry.activation_state == NodeState.INITIALIZING
        game_id = info.data.get("game_id")
        if game_id == "@parent":
            parent = entry.parent.parent if entry.parent is not None else None
            game_id = (
                parent.game.game_id if isinstance(parent, GameBindingOwner) else "-"
            )
        if game_id is None or game_id == "-":
            if loading and game_id == "-":
                return value
            raise ValueError("选择设备前须先选择游戏目标")
        game = config_manager.get_collection("games").get(game_id)
        if game is None or value not in game.devices:
            if loading:
                return value
            raise ValueError("设备不属于所选游戏目标")
        return value


class GameBinding(_GameBindingFields):
    game_id: Annotated[
        UUID | Literal["-"],
        ref(
            "games",
            default="-",
            display_field="info.name",
            on_delete=RefDeleteAction.CUSTOM,
            on_delete_callback=clear_deleted_target,
        ),
    ] = Field(default="-", description="游戏目标；- 表示未选择")


class AccountGameBinding(_GameBindingFields):
    game_id: Annotated[
        UUID | Literal["-", "@parent"],
        ref(
            "games",
            default="-",
            allow_values=("@parent",),
            display_field="info.name",
            on_delete=RefDeleteAction.CUSTOM,
            on_delete_callback=clear_deleted_target,
        ),
    ] = Field(default="-", description="游戏目标；@parent 继承托管，- 不订阅")

    @field_validator("game_id")
    @classmethod
    def validate_parent_binding(cls, value, info: ValidationInfo):
        entry = (info.context or {}).get("entry")
        if (
            value != "@parent"
            or entry is None
            or entry.activation_state == NodeState.INACTIVE
        ):
            return value
        parent = entry.parent.parent if entry.parent is not None else None
        if not isinstance(parent, GameBindingOwner) or parent.game.game_id == "-":
            raise ValueError("托管未选择游戏，账号不能继承")
        return value


class GameBindingOwner(ConfigEntry):
    game: Annotated[GameBinding | AccountGameBinding, _TaskField.BINDING] = Field(
        default_factory=GameBinding, description="游戏与设备"
    )

    @virtual_field("ui.hints")
    def _get_ui_hints(self) -> UiHintsMap:
        hints = super()._get_ui_hints()
        if not isinstance(self.game, AccountGameBinding) or self.parent is None:
            return hints
        script = self.parent.parent
        if (
            not isinstance(script, GameBindingOwner)
            or script._ui_visibility("game", "game_id") == UiVisibility.HIDE
            or script.game.game_id == "-"
            or script.game.device_id == "-"
        ):
            return hints

        games = config_manager.get_collection("games")
        parent = games.get(script.game.game_id)
        if parent is None:
            return hints
        # 客户端由托管独占，模拟器可在允许并发时另选设备。只过滤候选，保留旧绑定。
        excluded = {
            str(game.uid)
            for game in games.values()
            if (game.uid == parent.uid and game.info.type == "client")
            or (
                not parent.info.concurrent_execution
                and not game.info.concurrent_execution
                and not parent.can_switch_serial_game(game)
            )
        }
        for hint in hints.get("game", []):
            if hint["field"] == "game_id":
                hint["options"] = [
                    item
                    for item in hint.get("options") or []
                    if item["value"] not in excluded
                ]
        return hints

    @virtual_field("game.expect")
    def _get_game_expect(self) -> object | None:
        return None

    async def update(self, other: Self, *, check_visibility: bool = True) -> None:  # pyright: ignore[reportIncompatibleMethodOverride]
        if (
            "game" in other.model_fields_set
            and "game_id" in other.game.model_fields_set
            and other.game.game_id == "-"
            and self.game.unavailable_reason
        ):
            # 历史坏引用的目标已是「-」，复位时不会触发目标变化信号。
            async with config_manager.transaction():
                await super().update(other, check_visibility=check_visibility)
                self.game.unavailable_reason = ""
                await self.commit()
            return
        await super().update(other, check_visibility=check_visibility)

    @classmethod
    def __pydantic_init_subclass__(cls, **kwargs):
        super().__pydantic_init_subclass__(**kwargs)
        cls.connect(
            GameBindingOwner.on_target_changed,
            phase="runtime",
            group="game",
            field="game_id",
        )
        cls.connect(
            GameBindingOwner.on_device_changed,
            phase="runtime",
            group="game",
            field="device_id",
        )

    @staticmethod
    async def on_target_changed(sender, event):
        if sender.game.game_id == "-" and not isinstance(
            sender.game, AccountGameBinding
        ):
            from app.models.script_access import script_users

            for user in script_users(sender).values():
                if user.game.game_id == "@parent":
                    user.game.game_id = "-"
                    user.game.device_id = "-"
                    await user.commit()
        if sender.game.game_id != "-" and sender.game.unavailable_reason:
            sender.game.unavailable_reason = ""
            await sender.commit()

    @staticmethod
    async def on_device_changed(sender, event):
        """所绑定设备被删除后保留目标，重新选中设备即视为已处理。"""
        if sender.game.device_id != "-" and sender.game.unavailable_reason:
            sender.game.unavailable_reason = ""
            await sender.commit()
