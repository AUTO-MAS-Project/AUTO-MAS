"""auto_mas_core 游戏/模拟器适配再导出。"""

from app.config import (
    ConfigCollection,
    ConfigGroup,
    DualKeyCollection,
    DualKeyEntry,
    Trigger,
    UiVisibility,
    Virtual,
    collection,
    trigger,
    trigger_field,
    ui,
    virtual_field,
)
from app.models.config import (
    EmulatorDeviceEntry,
    EmulatorEntry,
    GameDeviceEntry,
    GameEntry,
)
from app.models.config.game import (
    TRIGGER_TICKET,
    DeviceStatus,
    game_control_created,
    is_deleted_device,
)
from app.plugin.base.emulator import EmulatorControl, EmulatorExpect
from app.plugin.base.game import (
    DeviceHandle,
    DeviceSubscribeError,
    DeviceSubscription,
    GameAdapterPlugin,
    GameControl,
    GameTypeDecl,
)
from app.plugin.base.managed_emulator import ManagedEmulatorControl

__all__ = [
    "TRIGGER_TICKET",
    "ConfigCollection",
    "ConfigGroup",
    "DualKeyCollection",
    "DualKeyEntry",
    "DeviceHandle",
    "DeviceStatus",
    "DeviceSubscribeError",
    "DeviceSubscription",
    "EmulatorControl",
    "ManagedEmulatorControl",
    "EmulatorDeviceEntry",
    "EmulatorEntry",
    "EmulatorExpect",
    "GameAdapterPlugin",
    "GameControl",
    "GameTypeDecl",
    "GameDeviceEntry",
    "GameEntry",
    "game_control_created",
    "Trigger",
    "UiVisibility",
    "Virtual",
    "collection",
    "is_deleted_device",
    "trigger",
    "trigger_field",
    "ui",
    "virtual_field",
]
