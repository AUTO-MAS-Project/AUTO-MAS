"""旧专项经登记绑定的宿主内部配置回调。"""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from app.config import ConfigEntry


class UserConfigDirectoryResolver(Protocol):
    def __call__(
        self,
        script: ConfigEntry,
        user: ConfigEntry,
        *,
        data_path: Path,
    ) -> Path: ...


@dataclass(frozen=True, kw_only=True)
class ScriptConfigHandler:
    """存量配置回调与设备字段映射。"""

    user_config_class: type[ConfigEntry] | None = None
    user_config_directory: UserConfigDirectoryResolver | None = None
    supports_mod_avd: bool = False
    game_kinds: tuple[str, ...] = ("client",)
    expected_game_kind: Callable[[ConfigEntry, dict[str, Any]], str | None] | None = (
        None
    )
    supports_game_binding: Callable[[ConfigEntry, dict[str, Any]], bool] | None = None
    supports_account_game_override: bool = True


def game_management_enabled(script: Any, patch: dict[str, Any]) -> bool:
    """读取存量专项的 MAS 游戏托管开关，编辑时以传入值为准。"""
    return bool(patch.get("Game", {}).get("Enabled", script.Game.Enabled))
