"""各模拟器插件复用的安装设置、稳定设备身份及恢复材料。"""

from typing import Annotated

from pydantic import Field

from app.config import ConfigGroup, DualKeyCollection, UiVisibility, collection, ui
from app.models.config.plugin_emulator import EmulatorDeviceEntry, EmulatorEntry


class ManagedEmulatorDevice(EmulatorDeviceEntry):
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
    class Info(EmulatorEntry.Info):
        stable_mode: bool = Field(
            default=False, description="启动前确保适合自动化的稳定设置，关闭不还原"
        )
        config_guard: bool = Field(
            default=False, description="启动前与关闭后确保已保存的用户设置"
        )
        baselines: Annotated[
            dict[str, dict[str, int]], ui(visibility=UiVisibility.HIDE)
        ] = Field(default_factory=dict, description="各实例由用户明确保存的设置基准")
        force_kill_before_launch: bool = Field(
            default=False, description="启动前清理残留进程"
        )
        force_kill_on_close: bool = Field(
            default=False, description="关闭时清理残留进程"
        )
        boss_key: list[str] = Field(default_factory=list, description="老板键快捷键")

    info: Info = Field(default_factory=Info)  # pyright: ignore[reportIncompatibleVariableOverride]
    devices: DualKeyCollection[ManagedEmulatorDevice] = collection(  # pyright: ignore[reportIncompatibleVariableOverride]
        ManagedEmulatorDevice, collection_type=DualKeyCollection
    )
