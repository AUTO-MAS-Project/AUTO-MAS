"""各模拟器插件复用的安装设置、稳定设备身份及恢复材料。"""

from typing import Annotated

from pydantic import Field

from app.config import (
    ComponentHint,
    ConfigGroup,
    DualKeyCollection,
    UiVisibility,
    collection,
    ui,
    virtual_field,
)
from app.config.fields.hints import UiHintsMap
from app.models.config.game import is_deleted_device
from app.models.config.plugin_emulator import EmulatorDeviceEntry, EmulatorEntry


class ManagedEmulatorDevice(EmulatorDeviceEntry):
    @virtual_field("ui.recovery_pending")
    def _get_recovery_pending(self) -> bool:
        return not is_deleted_device(self) and bool(self.session.backup)

    @virtual_field("ui.hints")
    def _get_ui_hints(self) -> UiHintsMap:
        hints = super()._get_ui_hints()
        game = self._game
        if (
            game is not None
            and game._game_control is not None
            and not is_deleted_device(self)
        ):
            hints.setdefault("action", []).append(
                ComponentHint(
                    field="settings",
                    component="button",
                    editable=not (game.actions_busy or game.is_locked or self.is_locked)
                    and self._control.device_usage(self.uid) is None,
                )
            )
        return hints

    class Info(EmulatorDeviceEntry.Info):
        # [兼容旧配置] 历史槽位不再参与 UUID 分配，保留旧值供配置升级读取。
        slot: Annotated[int, ui(visibility=UiVisibility.DISABLE)] = Field(
            default=0, ge=0, description="历史设备槽位，不再参与设备身份分配"
        )

    class Session(ConfigGroup):
        backup: dict = Field(
            default_factory=dict, description="本轮临时设置修改前的原值"
        )

    info: Info = Field(default_factory=Info)  # pyright: ignore[reportIncompatibleVariableOverride]
    session: Annotated[Session, ui(visibility=UiVisibility.HIDE)] = Field(
        default_factory=Session
    )


class ManagedEmulatorEntry(EmulatorEntry):
    @virtual_field("ui.hints")
    def _get_ui_hints(self) -> UiHintsMap:
        hints = super()._get_ui_hints()
        hints.setdefault("action", []).extend(
            ComponentHint(
                field=name,
                component="button",
                editable=not (self.actions_busy or self.is_locked)
                and visibility != UiVisibility.DISABLE,
            )
            for name, field in (
                ("stable_mode", "stable_mode"),
                ("capture", "config_guard"),
            )
            if (visibility := self._ui_visibility("info", field)) != UiVisibility.HIDE
        )
        return hints

    class Info(EmulatorEntry.Info):
        stable_mode: Annotated[bool, ui(span=8)] = Field(
            default=False, description="启动前确保适合自动化的稳定设置，关闭不还原"
        )
        config_guard: Annotated[bool, ui(span=8)] = Field(
            default=False, description="启动前与关闭后确保已保存的用户设置"
        )
        baselines: Annotated[
            dict[str, dict[str, int]], ui(visibility=UiVisibility.HIDE)
        ] = Field(default_factory=dict, description="各实例由用户明确保存的设置基准")
        force_kill_before_launch: Annotated[bool, ui(span=12)] = Field(
            default=False, description="启动前清理残留进程"
        )
        force_kill_on_close: Annotated[bool, ui(span=12)] = Field(
            default=False, description="关闭时清理残留进程"
        )
        # 仅保留历史配置，当前受控模拟器没有消费这一设置。
        boss_key: Annotated[list[str], ui(visibility=UiVisibility.HIDE)] = Field(
            default_factory=list, description="老板键快捷键"
        )

    info: Info = Field(default_factory=Info)  # pyright: ignore[reportIncompatibleVariableOverride]
    devices: DualKeyCollection[ManagedEmulatorDevice] = collection(  # type: ignore[assignment]
        ManagedEmulatorDevice, collection_type=DualKeyCollection
    )
